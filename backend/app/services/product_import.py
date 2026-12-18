"""Batch M3：Excel/CSV 产品表批量导入与人工审核确认闸门（specs/13-products.md）。

流程严格遵守「人工确认闸门」：
  ① preview：校验 5MB & 500 行，读取表头 + 前 5 行样本，自动猜测列映射
  ② parse：按确认列映射落 `products(status='pending', import_batch_id=...)`，
     识别重名冲突，勾选 AI 补全时按批调 `v1_product_enrich.md` 补齐场景/人群/禁忌标签
     （模型超时或未配 Key 绝不阻断导入，标记 `ai_degraded=True` 照常进入审核页）
  ③ confirm：用户逐条微调、选择重名「覆盖更新」或「跳过」后正式转正并批量向量化
"""

import csv
import io
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.sanitize import strip_formula_prefix, validate_xlsx_archive
from app.models.product import Product
from app.services import product as product_service
from app.services.vision import vision

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v1"
TEXT_PARSE_PROMPT_VERSION = "v1"
PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 500
AI_ENRICH_BATCH_SIZE = 15

_HEADER_HINTS: dict[str, tuple[str, ...]] = {
    "name": (
        "名称",
        "商品名",
        "产品名",
        "品名",
        "商品",
        "产品",
        "name",
        "product",
        "sku",
        "标题",
    ),
    "category": ("分类", "品类", "类别", "系列", "category", "type"),
    "price": ("价格", "售价", "单价", "价位", "price", "金额"),
    "selling_points": (
        "卖点",
        "简介",
        "描述",
        "原料",
        "口感",
        "规格",
        "备注",
        "description",
        "selling",
    ),
    "status": ("状态", "上下架", "售卖状态", "status"),
    "avoid_taboos": ("禁忌", "过敏", "过敏原", "注意", "taboo", "allergen"),
}

_STATUS_MAP: dict[str, str] = {
    "在售": "active",
    "上架": "active",
    "正常": "active",
    "active": "active",
    "限定": "seasonal",
    "季节限定": "seasonal",
    "seasonal": "seasonal",
    "下架": "archived",
    "已下架": "archived",
    "停售": "archived",
    "archived": "archived",
}

_NUMBER_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d{1,2})?")


@dataclass(slots=True)
class ImportPreview:
    headers: list[str]
    sample_rows: list[list[str]]
    total_rows: int
    suggested_mapping: dict[str, str | None]


@dataclass(slots=True)
class StagedProductItem:
    id: int
    name: str
    category: str
    price_min: Decimal | None
    price_max: Decimal | None
    status: str
    selling_points: str | None
    scene_tags: list[str]
    target_audience: str | None
    avoid_taboos: list[str]
    conflict_product_id: int | None = None
    conflict_name: str | None = None


@dataclass(slots=True)
class ImportStageResult:
    batch_id: str
    ai_degraded: bool
    items: list[StagedProductItem] = field(default_factory=list)


@dataclass(slots=True)
class ImportConfirmResult:
    created: int = 0
    updated: int = 0
    skipped: int = 0


def build_template_xlsx() -> bytes:
    """生成 3 行示例的标准 `.xlsx` 导入模板。"""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "产品列表"
    ws.append(["产品名称", "商品分类", "价格", "售卖状态", "核心卖点", "成分与禁忌标签"])
    ws.append(
        [
            "低糖核桃全麦欧包",
            "日常烘焙",
            "38",
            "在售",
            "0蔗糖、天然酵种、适合控糖早餐",
            "含坚果,含麸质",
        ]
    )
    ws.append(
        [
            "企业20人定制茶歇套盒",
            "企业茶歇",
            "1500-2800",
            "在售",
            "含咸甜拼盘与冷萃咖啡，支持定制Logo腰封",
            "含乳制品,含咖啡因",
        ]
    )
    ws.append(
        [
            "春季樱花草莓慕斯礼盒",
            "季节限定",
            "168",
            "季节限定",
            "当季鲜果现做，适合闺蜜聚会与伴手礼",
            "含乳制品,短保需冷藏",
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def parse_price_range(raw: str | None) -> tuple[Decimal | None, Decimal | None]:
    """解析单一售价或价格区间，如 `68`、`¥1,500–3,000元`。"""
    text = (raw or "").strip()
    if not text:
        return None, None
    matches = _NUMBER_RE.findall(text)
    nums: list[Decimal] = []
    for m in matches[:2]:
        try:
            val = Decimal(m.replace(",", ""))
        except InvalidOperation:
            continue
        if val >= 0:
            nums.append(val)
    if not nums:
        return None, None
    if len(nums) == 1:
        return nums[0], nums[0]
    lo, hi = min(nums[0], nums[1]), max(nums[0], nums[1])
    return lo, hi


def _split_tag_cell(raw: str | None) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"[,，、;；/\s]+", raw.strip())
    out: list[str] = []
    for p in parts:
        cleaned = p.strip()[:40]
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out[:20]


def parse_spreadsheet(filename: str | None, content: bytes) -> tuple[list[str], list[list[str]]]:
    """解析 `.xlsx`（openpyxl read_only=True）或 `.csv`（标准库 csv），校验 5MB & 500 行。"""
    if not content:
        raise AppError(ErrorCode.VALIDATION_ERROR, "上传的文件是空的", status_code=400)
    if len(content) > MAX_IMPORT_BYTES:
        raise AppError(
            ErrorCode.FILE_TOO_LARGE,
            "文件超过 5MB 上限，请精简后再导入",
            status_code=413,
            detail={"max_mb": 5},
        )

    suffix = Path(filename or "").suffix.lower()
    if suffix not in {".xlsx", ".csv"}:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "只支持 .xlsx 或 .csv 表格文件",
            status_code=400,
        )

    rows: list[list[str]] = []
    if suffix == ".csv":
        decoded: str | None = None
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                decoded = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if decoded is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "CSV 文件编码无法识别，请另存为 UTF-8",
                status_code=400,
            )
        reader = csv.reader(io.StringIO(decoded))
        for raw_row in reader:
            cleaned_row = [strip_formula_prefix(str(cell or "")) for cell in raw_row]
            if any(cleaned_row):
                rows.append(cleaned_row)
    else:
        validate_xlsx_archive(content)
        try:
            wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Excel 文件无法解析，请确认是有效的 .xlsx 文件",
                status_code=400,
            ) from exc
        try:
            ws = wb.active
            if ws is not None:
                for raw_row in ws.iter_rows(values_only=True):
                    cleaned_row = [
                        "" if cell is None else strip_formula_prefix(str(cell)) for cell in raw_row
                    ]
                    if any(cleaned_row):
                        rows.append(cleaned_row)
                    if len(rows) > MAX_IMPORT_ROWS + 2:
                        break
        finally:
            wb.close()

    if len(rows) < 2:
        raise AppError(
            ErrorCode.VALIDATION_ERROR, "表格里至少要有表头和 1 行商品数据", status_code=400
        )

    headers = [h or f"列{idx + 1}" for idx, h in enumerate(rows[0])]
    data_rows = rows[1:]
    if len(data_rows) > MAX_IMPORT_ROWS:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"单次最多导入 {MAX_IMPORT_ROWS} 行商品，请分批上传",
            status_code=400,
            detail={"max_rows": MAX_IMPORT_ROWS},
        )
    return headers, data_rows


def guess_mapping(headers: list[str]) -> dict[str, str | None]:
    """按常见中英文表头猜测列映射。"""
    mapping: dict[str, str | None] = {key: None for key in _HEADER_HINTS}
    used: set[str] = set()
    for field_name, hints in _HEADER_HINTS.items():
        for header in headers:
            if header in used:
                continue
            lower = header.lower()
            if any(hint in lower for hint in hints):
                mapping[field_name] = header
                used.add(header)
                break
    if mapping["name"] is None and headers:
        mapping["name"] = headers[0]
    return mapping


def preview_import(filename: str | None, content: bytes) -> ImportPreview:
    headers, data_rows = parse_spreadsheet(filename, content)
    return ImportPreview(
        headers=headers,
        sample_rows=data_rows[:5],
        total_rows=len(data_rows),
        suggested_mapping=guess_mapping(headers),
    )


async def _enrich_batch(items: list[dict[str, Any]]) -> tuple[dict[int, dict[str, Any]], bool]:
    """调 v1_product_enrich.md 补全标签；失败返回 ({}, True) 绝不阻断导入。"""
    template_path = PROMPTS_DIR / f"{PROMPT_VERSION}_product_enrich.md"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError:
        return {}, True

    enriched: dict[int, dict[str, Any]] = {}
    degraded = False
    for start in range(0, len(items), AI_ENRICH_BATCH_SIZE):
        chunk = items[start : start + AI_ENRICH_BATCH_SIZE]
        prompt = template.replace("{items}", json.dumps(chunk, ensure_ascii=False))
        try:
            reply = await vision.extract(prompt=prompt, schema={"type": "object"})
            parsed = reply.parsed if isinstance(reply.parsed, dict) else {}
            raw_list = parsed.get("items")
            if not isinstance(raw_list, list):
                degraded = True
                continue
            for entry in raw_list:
                if not isinstance(entry, dict) or "index" not in entry:
                    continue
                try:
                    idx = int(entry["index"])
                except (TypeError, ValueError):
                    continue
                enriched[idx] = {
                    "scene_tags": product_service._clean_tags(
                        entry.get("scene_tags") if isinstance(entry.get("scene_tags"), list) else []
                    ),
                    "target_audience": (
                        str(entry.get("target_audience") or "").strip()[:300]
                    )
                    or None,
                    "avoid_taboos": product_service._clean_tags(
                        entry.get("avoid_taboos")
                        if isinstance(entry.get("avoid_taboos"), list)
                        else []
                    ),
                }
        except Exception as exc:  # noqa: BLE001 — AI 失败绝不阻断 Excel 导入
            logger.warning("product enrich degraded error=%s", type(exc).__name__)
            degraded = True
    return enriched, degraded


async def parse_and_stage_import(
    session: AsyncSession,
    user_id: int,
    *,
    filename: str | None,
    content: bytes,
    mapping: dict[str, str | None],
    ai_enrich: bool = True,
) -> ImportStageResult:
    """解析全表 + 标注重名冲突 + 可选 AI 补全，全部暂存为 pending 等人工审核。"""
    headers, data_rows = parse_spreadsheet(filename, content)
    header_idx = {h: i for i, h in enumerate(headers)}

    name_col = mapping.get("name")
    if not name_col or name_col not in header_idx:
        raise AppError(ErrorCode.VALIDATION_ERROR, "请先指定「产品名称」对应的列", status_code=400)

    def _cell(row: list[str], field_key: str) -> str:
        col_name = mapping.get(field_key)
        if not col_name or col_name not in header_idx:
            return ""
        idx = header_idx[col_name]
        return row[idx].strip() if idx < len(row) else ""

    parsed_rows: list[dict[str, Any]] = []
    for row in data_rows:
        name = _cell(row, "name")[:100]
        if not name:
            continue
        category = _cell(row, "category")[:50] or "未分类"
        price_min, price_max = parse_price_range(_cell(row, "price"))
        raw_status = _cell(row, "status").lower()
        target_status = _STATUS_MAP.get(raw_status, "active")
        selling_points = _cell(row, "selling_points") or None
        avoid_taboos = _split_tag_cell(_cell(row, "avoid_taboos"))
        parsed_rows.append(
            {
                "index": len(parsed_rows),
                "name": name,
                "category": category,
                "price_min": price_min,
                "price_max": price_max,
                "target_status": target_status,
                "selling_points": selling_points,
                "avoid_taboos": avoid_taboos,
            }
        )

    if not parsed_rows:
        raise AppError(ErrorCode.VALIDATION_ERROR, "没有解析到任何有效商品名称", status_code=400)

    return await _stage_parsed_rows(session, user_id, parsed_rows, ai_enrich=ai_enrich)


async def _stage_parsed_rows(
    session: AsyncSession,
    user_id: int,
    parsed_rows: list[dict[str, Any]],
    *,
    ai_enrich: bool = True,
    initial_ai_degraded: bool = False,
) -> ImportStageResult:
    """将标准化商品行统一落为 `products(status='pending')` 并标注重名冲突。"""
    ai_degraded = initial_ai_degraded
    ai_data: dict[int, dict[str, Any]] = {}
    if ai_enrich:
        need_enrich = [
            {
                "index": r["index"],
                "name": r["name"],
                "category": r["category"],
                "selling_points": r.get("selling_points") or "",
            }
            for r in parsed_rows
            if not r.get("scene_tags") or not r.get("target_audience")
        ]
        if need_enrich:
            ai_data, enrich_degraded = await _enrich_batch(need_enrich)
            ai_degraded = ai_degraded or enrich_degraded

    # 查库里已有非 pending 同名商品（RLS 自动隔离）
    existing_rows = (
        await session.execute(
            select(Product.id, Product.name).where(Product.status != "pending")
        )
    ).all()
    existing_by_lower = {
        name.lower(): (pid, name) for pid, name in existing_rows if pid is not None
    }

    batch_id = uuid.uuid4().hex[:16]
    staged_models: list[tuple[Product, dict[str, Any]]] = []
    for row in parsed_rows:
        ai_entry = ai_data.get(row["index"], {})
        merged_scenes = product_service._clean_tags(
            list(row.get("scene_tags") or []) + list(ai_entry.get("scene_tags") or [])
        )
        merged_taboos = product_service._clean_tags(
            list(row.get("avoid_taboos") or []) + list(ai_entry.get("avoid_taboos") or [])
        )
        audience = row.get("target_audience") or ai_entry.get("target_audience")
        model = Product(
            user_id=user_id,
            name=row["name"],
            category=row["category"],
            price_min=row["price_min"],
            price_max=row["price_max"],
            status="pending",
            selling_points=row.get("selling_points"),
            scene_tags=merged_scenes,
            target_audience=audience,
            avoid_taboos=merged_taboos,
            import_batch_id=batch_id,
        )
        session.add(model)
        staged_models.append((model, row))

    await session.commit()

    items: list[StagedProductItem] = []
    for model, row in staged_models:
        await session.refresh(model)
        conflict = existing_by_lower.get(model.name.lower())
        items.append(
            StagedProductItem(
                id=model.id or 0,
                name=model.name,
                category=model.category,
                price_min=model.price_min,
                price_max=model.price_max,
                status=row["target_status"],
                selling_points=model.selling_points,
                scene_tags=list(model.scene_tags or []),
                target_audience=model.target_audience,
                avoid_taboos=list(model.avoid_taboos or []),
                conflict_product_id=conflict[0] if conflict else None,
                conflict_name=conflict[1] if conflict else None,
            )
        )

    return ImportStageResult(batch_id=batch_id, ai_degraded=ai_degraded, items=items)


def _header_recognised(headers: list[str]) -> bool:
    for header in headers:
        lower = header.lower()
        for hints in _HEADER_HINTS.values():
            if any(hint in lower for hint in hints):
                return True
    return False


async def auto_stage_spreadsheet(
    session: AsyncSession,
    user_id: int,
    *,
    filename: str | None,
    content: bytes,
    ai_enrich: bool = True,
) -> tuple[ImportPreview, ImportStageResult]:
    """对话内自动识别产品表格：校验表头 → 自动映射 → 落 pending 暂存。"""
    preview = preview_import(filename, content)
    if not _header_recognised(preview.headers):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "表头里没认出常见的产品字段（如「产品名称」「价格」「分类」），"
            "请前往「产品」页手动指定列映射后导入",
            status_code=400,
        )
    staged = await parse_and_stage_import(
        session,
        user_id,
        filename=filename,
        content=content,
        mapping=preview.suggested_mapping,
        ai_enrich=ai_enrich,
    )
    return preview, staged


def _fallback_parse_product_text(raw_text: str) -> list[dict[str, Any]]:
    """无模型/超时时的确定性商品清单行解析兜底。"""
    rows: list[dict[str, Any]] = []
    header_prefix = re.compile(
        r"^(?:帮我|请)?(?:导入|录入|上架|新增|添加|入库|更新)?(?:以下|这些)?(?:产品|商品|新品|SKU|货品|菜单|价目表|清单)?[：:\s]*$",
        re.IGNORECASE,
    )
    line_num_prefix = re.compile(r"^\s*(?:\d+[.、)）]|[-•*·])\s*")
    price_token_re = re.compile(
        r"(?:¥\s*\d+(?:,\d{3})*(?:\.\d{1,2})?(?:\s*[-~–—]\s*¥?\s*\d+(?:,\d{3})*(?:\.\d{1,2})?)?"
        r"|\d+(?:,\d{3})*(?:\.\d{1,2})?(?:\s*[-~–—]\s*\d+(?:,\d{3})*(?:\.\d{1,2})?)?\s*(?:元|块)(?:/[\u4e00-\u9fffA-Za-z]+)?)"
    )

    for raw_line in raw_text.splitlines():
        line = line_num_prefix.sub("", raw_line.strip()).strip()
        if not line or header_prefix.match(line):
            continue
        # 去掉前缀引导词，例如「新品清单：低糖核桃欧包 38元」
        for lead in (
            "新品清单：",
            "新品清单:",
            "商品清单：",
            "商品清单:",
            "产品清单：",
            "产品清单:",
            "上架新品：",
            "上架新品:",
        ):
            if line.startswith(lead):
                line = line[len(lead) :].strip()
                break
        if not line:
            continue

        price_min, price_max = parse_price_range(line)
        target_status = "seasonal" if ("限定" in line or "季节" in line) else "active"
        if "下架" in line or "停售" in line:
            target_status = "archived"

        without_price = price_token_re.sub(" ", line).strip()
        segments = [
            seg.strip()
            for seg in re.split(r"[，,、;；|/]+|\s{2,}|\s[-—–]\s", without_price)
            if seg.strip()
        ]
        if not segments:
            continue
        name = segments[0][:100]
        # 仅保留看起来像商品名称的条目（避免把纯寒暄句当作商品）
        if len(name) < 2 or name in {"导入产品", "上架产品", "新增产品", "产品清单", "商品清单"}:
            continue

        selling_parts: list[str] = []
        avoid_taboos: list[str] = []
        for seg in segments[1:]:
            if seg in ("在售", "上架", "季节限定", "限定", "已下架", "下架"):
                continue
            if any(
                k in seg
                for k in (
                    "含坚果",
                    "含花生",
                    "含乳",
                    "含奶",
                    "含麸质",
                    "含酒精",
                    "含咖啡因",
                    "高糖",
                    "偏辣",
                    "过敏",
                    "忌",
                )
            ):
                if not re.match(r"^(?:无|不含|零|0|低)", seg):
                    avoid_taboos.extend(_split_tag_cell(seg))
                    continue
            selling_parts.append(seg)

        rows.append(
            {
                "index": len(rows),
                "name": name,
                "category": "未分类",
                "price_min": price_min,
                "price_max": price_max,
                "target_status": target_status,
                "selling_points": "，".join(selling_parts)[:500] or None,
                "scene_tags": [],
                "target_audience": None,
                "avoid_taboos": product_service._clean_tags(avoid_taboos),
            }
        )
        if len(rows) >= MAX_IMPORT_ROWS:
            break
    return rows


async def _parse_product_text_with_llm(raw_text: str) -> tuple[list[dict[str, Any]] | None, bool]:
    """调 `v1_product_text_parse.md` 解析商品清单文本；失败返回 (None, True) 交由兜底。"""
    template_path = PROMPTS_DIR / f"{TEXT_PARSE_PROMPT_VERSION}_product_text_parse.md"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError:
        return None, True

    prompt = template.replace("{text}", raw_text[:4000])
    try:
        reply = await vision.extract(prompt=prompt, schema={"type": "object"})
    except Exception as exc:  # noqa: BLE001 — 模型失败走确定性行解析兜底
        logger.warning("product text parse degraded error=%s", type(exc).__name__)
        return None, True

    parsed = reply.parsed if isinstance(reply.parsed, dict) else {}
    raw_items = parsed.get("items")
    if not isinstance(raw_items, list):
        return None, True

    rows: list[dict[str, Any]] = []
    for entry in raw_items[:MAX_IMPORT_ROWS]:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()[:100]
        if not name:
            continue
        category = str(entry.get("category") or "").strip()[:50] or "未分类"
        p_min_raw = entry.get("price_min")
        p_max_raw = entry.get("price_max")
        price_min: Decimal | None = None
        price_max: Decimal | None = None
        if p_min_raw is not None:
            try:
                val = Decimal(str(p_min_raw))
                if val >= 0:
                    price_min = val
            except InvalidOperation:
                pass
        if p_max_raw is not None:
            try:
                val = Decimal(str(p_max_raw))
                if val >= 0:
                    price_max = val
            except InvalidOperation:
                pass
        if price_min is not None and price_max is not None and price_min > price_max:
            price_min, price_max = price_max, price_min
        if price_min is not None and price_max is None:
            price_max = price_min
        raw_status = str(entry.get("status") or "active").strip().lower()
        target_status = _STATUS_MAP.get(raw_status, "active")
        selling_points = str(entry.get("selling_points") or "").strip()[:2000] or None
        scene_tags = product_service._clean_tags(
            entry.get("scene_tags") if isinstance(entry.get("scene_tags"), list) else []
        )
        target_audience = str(entry.get("target_audience") or "").strip()[:300] or None
        avoid_taboos = product_service._clean_tags(
            entry.get("avoid_taboos") if isinstance(entry.get("avoid_taboos"), list) else []
        )
        rows.append(
            {
                "index": len(rows),
                "name": name,
                "category": category,
                "price_min": price_min,
                "price_max": price_max,
                "target_status": target_status,
                "selling_points": selling_points,
                "scene_tags": scene_tags,
                "target_audience": target_audience,
                "avoid_taboos": avoid_taboos,
            }
        )
    return (rows if rows else None), False


async def stage_products_from_text(
    session: AsyncSession,
    user_id: int,
    raw_text: str,
    *,
    ai_enrich: bool = True,
) -> ImportStageResult:
    """解析对话内商品清单文本并统一暂存为 `products(status='pending')`。"""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        raise AppError(ErrorCode.VALIDATION_ERROR, "商品清单文本不能为空", status_code=400)

    llm_rows, llm_degraded = await _parse_product_text_with_llm(cleaned)
    parsed_rows = llm_rows if llm_rows is not None else _fallback_parse_product_text(cleaned)
    if not parsed_rows:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "没有识别出具体的商品条目，请按「品名 价格 卖点」分行发送，或直接上传 .xlsx/.csv 表格",
            status_code=400,
        )

    return await _stage_parsed_rows(
        session,
        user_id,
        parsed_rows,
        ai_enrich=ai_enrich and not llm_degraded,
        initial_ai_degraded=llm_degraded,
    )


async def get_staged_import_batch(session: AsyncSession, batch_id: str) -> ImportStageResult:
    """按 `batch_id` 查询当前用户仍待审核的暂存商品，并实时重算重名冲突。"""
    cleaned_batch = (batch_id or "").strip()
    if not cleaned_batch:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个待确认导入批次", status_code=404)

    staged_rows = list(
        (
            await session.execute(
                select(Product)
                .where(
                    Product.import_batch_id == cleaned_batch,
                    Product.status == "pending",
                )
                .order_by(Product.id.asc())
            )
        )
        .scalars()
        .all()
    )
    if not staged_rows:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个待确认导入批次", status_code=404)

    existing_rows = (
        await session.execute(
            select(Product.id, Product.name).where(Product.status != "pending")
        )
    ).all()
    existing_by_lower = {
        name.lower(): (pid, name) for pid, name in existing_rows if pid is not None
    }

    items: list[StagedProductItem] = []
    for model in staged_rows:
        conflict = existing_by_lower.get(model.name.lower())
        items.append(
            StagedProductItem(
                id=model.id or 0,
                name=model.name,
                category=model.category,
                price_min=model.price_min,
                price_max=model.price_max,
                status="active",
                selling_points=model.selling_points,
                scene_tags=list(model.scene_tags or []),
                target_audience=model.target_audience,
                avoid_taboos=list(model.avoid_taboos or []),
                conflict_product_id=conflict[0] if conflict else None,
                conflict_name=conflict[1] if conflict else None,
            )
        )
    return ImportStageResult(batch_id=cleaned_batch, ai_degraded=False, items=items)


async def confirm_import_batch(
    session: AsyncSession,
    user_id: int,
    batch_id: str,
    decisions: list[dict[str, Any]],
) -> ImportConfirmResult:
    """人工审核确认导入批次：支持微调字段、重名覆盖或跳过、转正并批量向量化。"""
    staged_rows = list(
        (
            await session.execute(
                select(Product).where(
                    Product.import_batch_id == batch_id,
                    Product.status == "pending",
                )
            )
        )
        .scalars()
        .all()
    )
    if not staged_rows:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个待确认导入批次", status_code=404)

    staged_by_id = {row.id: row for row in staged_rows if row.id is not None}
    existing_rows = list(
        (await session.execute(select(Product).where(Product.status != "pending"))).scalars().all()
    )
    existing_by_lower = {row.name.lower(): row for row in existing_rows}

    result = ImportConfirmResult()
    to_embed: list[Product] = []
    handled_ids: set[int] = set()

    for dec in decisions:
        pid = int(dec["pending_id"])
        staged = staged_by_id.get(pid)
        if staged is None:
            continue
        handled_ids.add(pid)
        action = str(dec.get("action") or "confirm")
        if action == "skip":
            await session.delete(staged)
            result.skipped += 1
            continue

        final_name = (str(dec.get("name") or staged.name).strip()[:100]) or staged.name
        final_category = (str(dec.get("category") or staged.category).strip()[:50]) or "未分类"
        final_min = dec["price_min"] if "price_min" in dec else staged.price_min
        final_max = dec["price_max"] if "price_max" in dec else staged.price_max
        product_service._validate_prices(final_min, final_max)
        target_status = str(dec.get("status") or "active")
        if target_status not in ("active", "seasonal", "archived"):
            target_status = "active"
        final_points = (
            (str(dec["selling_points"] or "").strip() or None)
            if "selling_points" in dec
            else staged.selling_points
        )
        final_scenes = (
            product_service._clean_tags(dec["scene_tags"])
            if "scene_tags" in dec
            else list(staged.scene_tags or [])
        )
        final_audience = (
            (str(dec["target_audience"] or "").strip()[:300] or None)
            if "target_audience" in dec
            else staged.target_audience
        )
        final_taboos = (
            product_service._clean_tags(dec["avoid_taboos"])
            if "avoid_taboos" in dec
            else list(staged.avoid_taboos or [])
        )

        conflict = existing_by_lower.get(final_name.lower())
        if conflict is not None:
            if action == "overwrite":
                conflict.category = final_category
                conflict.price_min = final_min
                conflict.price_max = final_max
                conflict.status = target_status
                conflict.selling_points = final_points
                conflict.scene_tags = final_scenes
                conflict.target_audience = final_audience
                conflict.avoid_taboos = final_taboos
                conflict.updated_at = datetime.now(UTC)
                session.add(conflict)
                await session.delete(staged)
                to_embed.append(conflict)
                result.updated += 1
            else:
                await session.delete(staged)
                result.skipped += 1
            continue

        staged.name = final_name
        staged.category = final_category
        staged.price_min = final_min
        staged.price_max = final_max
        staged.status = target_status
        staged.selling_points = final_points
        staged.scene_tags = final_scenes
        staged.target_audience = final_audience
        staged.avoid_taboos = final_taboos
        staged.updated_at = datetime.now(UTC)
        session.add(staged)
        existing_by_lower[final_name.lower()] = staged
        to_embed.append(staged)
        result.created += 1

    # 未勾选的同批次残余 pending 行统一清掉，不留脏数据
    unhandled = [row.id for row in staged_rows if row.id is not None and row.id not in handled_ids]
    if unhandled:
        await session.execute(delete(Product).where(Product.id.in_(unhandled)))
        result.skipped += len(unhandled)

    if to_embed:
        vectors = await product_service.compute_product_embeddings(to_embed)
        for prod, vec in zip(to_embed, vectors, strict=True):
            if vec is not None:
                prod.embedding = vec
                session.add(prod)

    await session.commit()
    logger.info(
        "product import confirmed user_id=%s created=%s updated=%s skipped=%s",
        user_id,
        result.created,
        result.updated,
        result.skipped,
    )
    return result
