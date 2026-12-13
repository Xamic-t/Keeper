"""Batch M3：轻量产品库 CRUD、50 SKU Excel 导入审核、AI 降级兜底与双账号 RLS 验收测试。"""

import io
import json
from decimal import Decimal

import pytest
from openpyxl import Workbook
from pydantic import SecretStr
from sqlalchemy import select

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.models.product import Product
from app.services import product as product_service
from app.services import product_import as import_service
from app.services.vision import ModelReply, vision
from tests.conftest import Account, csrf_headers, login, new_client, rls_session


def _build_bakery_xlsx(rows: list[list[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["产品名称", "分类", "售价", "状态", "核心卖点", "禁忌"])
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def test_product_crud_empty_catalog_count_and_duplicate_conflict(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """手动建品直接生效、重名 409、全部下架后 active_count 归零触发空库自隐。"""
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))

    async with rls_session(single_user.id) as session:
        assert await product_service.count_active_products(session) == 0

        p = await product_service.create_product(
            session,
            single_user.id,
            name="低糖核桃全麦欧包",
            category="日常烘焙",
            price_min=Decimal("38"),
            selling_points="0蔗糖天然酵种",
            scene_tags=["控糖早餐"],
            avoid_taboos=["含坚果"],
        )
        assert p.id is not None and p.status == "active"
        assert await product_service.count_active_products(session) == 1

        # 忽略大小写重名必须 409
        with pytest.raises(AppError) as err:
            await product_service.create_product(
                session, single_user.id, name="低糖核桃全麦欧包", category="日常烘焙"
            )
        assert err.value.code == ErrorCode.CONFLICT

        # 一键下架 -> active_count 立即归 0（空库自隐）
        await product_service.update_product(session, p.id, {"status": "archived"})
        assert await product_service.count_active_products(session) == 0

        await product_service.delete_product(session, p.id)
        assert await product_service.list_products(session) == []


async def test_50_sku_excel_import_human_gate_overwrite_and_ai_degrade(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PRD §7：50 条烘焙 Excel 映射 + AI 补全进 pending；重传改价覆盖；断网降级。"""
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))

    rows_50 = [
        [f"烘焙单品-{i:02d}", "日常烘焙", str(28 + i), "在售", "天然酵种低糖", "含麸质"]
        for i in range(50)
    ]
    xlsx_50 = _build_bakery_xlsx(rows_50)

    preview = import_service.preview_import("bakery.xlsx", xlsx_50)
    assert preview.total_rows == 50
    assert len(preview.sample_rows) == 5
    assert preview.suggested_mapping["name"] == "产品名称"

    async def fake_enrich(*, prompt: str, **kwargs: object) -> ModelReply:
        # 解析传入的 items 返回带禁忌与场景的补全结果
        block = prompt.split("```json\n", 1)[1].split("\n```", 1)[0]
        items = json.loads(block)
        return ModelReply(
            parsed={
                "items": [
                    {
                        "index": it["index"],
                        "scene_tags": ["控糖早餐", "下午茶"],
                        "target_audience": "注重健康的轻食客群",
                        "avoid_taboos": ["含乳制品"],
                    }
                    for it in items
                ]
            },
            raw="{}",
            provider="fake",
            model="fake",
        )

    monkeypatch.setattr(vision, "extract", fake_enrich)

    async with rls_session(single_user.id) as session:
        staged = await import_service.parse_and_stage_import(
            session,
            single_user.id,
            filename="bakery.xlsx",
            content=xlsx_50,
            mapping=preview.suggested_mapping,
            ai_enrich=True,
        )
        assert staged.ai_degraded is False
        assert len(staged.items) == 50
        # 确认前正式产品库仍为空（人工确认闸门）
        assert await product_service.count_active_products(session) == 0

        # 人工修改前 2 条的禁忌标签并确认全部 50 条入库
        decisions = []
        for idx, item in enumerate(staged.items):
            taboos = ["含坚果", "含乳制品"] if idx < 2 else item.avoid_taboos
            decisions.append(
                {
                    "pending_id": item.id,
                    "action": "confirm",
                    "avoid_taboos": taboos,
                }
            )
        confirmed = await import_service.confirm_import_batch(
            session, single_user.id, staged.batch_id, decisions
        )
        assert (confirmed.created, confirmed.updated, confirmed.skipped) == (50, 0, 0)
        assert await product_service.count_active_products(session) == 50

        # 重传改了 3 条价格的表格 → 识别重名冲突，2 条覆盖、1 条跳过
        reupload_rows = [
            ["烘焙单品-00", "日常烘焙", "99", "在售", "升级配方", "含坚果"],
            ["烘焙单品-01", "日常烘焙", "109", "季节限定", "升级配方", "含坚果"],
            ["烘焙单品-02", "日常烘焙", "119", "在售", "跳过这条", ""],
        ]
        reupload_xlsx = _build_bakery_xlsx(reupload_rows)
        staged2 = await import_service.parse_and_stage_import(
            session,
            single_user.id,
            filename="reupload.xlsx",
            content=reupload_xlsx,
            mapping=preview.suggested_mapping,
            ai_enrich=False,
        )
        assert all(item.conflict_product_id is not None for item in staged2.items)
        res2 = await import_service.confirm_import_batch(
            session,
            single_user.id,
            staged2.batch_id,
            [
                {
                    "pending_id": staged2.items[0].id,
                    "action": "overwrite",
                    "price_min": Decimal("99"),
                    "price_max": Decimal("99"),
                },
                {
                    "pending_id": staged2.items[1].id,
                    "action": "overwrite",
                    "status": "seasonal",
                    "price_min": Decimal("109"),
                    "price_max": Decimal("109"),
                },
                {"pending_id": staged2.items[2].id, "action": "skip"},
            ],
        )
        assert (res2.created, res2.updated, res2.skipped) == (0, 2, 1)

        p0 = (
            await session.execute(select(Product).where(Product.name == "烘焙单品-00"))
        ).scalar_one()
        p2 = (
            await session.execute(select(Product).where(Product.name == "烘焙单品-02"))
        ).scalar_one()
        assert p0.price_min == Decimal("99.00")
        assert p2.price_min == Decimal("30.00")

        # 模拟模型断网：AI 失败绝不阻断导入，照常进待确认预览页且标 ai_degraded=True
        async def fail_enrich(**kwargs: object) -> ModelReply:
            raise AppError(ErrorCode.AI_UPSTREAM_ERROR, "timeout", status_code=502)

        monkeypatch.setattr(vision, "extract", fail_enrich)
        degraded_xlsx = _build_bakery_xlsx(
            [["新品拿铁吐司", "新品", "42", "在售", "低糖", "含咖啡因"]]
        )
        staged3 = await import_service.parse_and_stage_import(
            session,
            single_user.id,
            filename="degraded.xlsx",
            content=degraded_xlsx,
            mapping=preview.suggested_mapping,
            ai_enrich=True,
        )
        assert staged3.ai_degraded is True
        assert len(staged3.items) == 1
        assert staged3.items[0].name == "新品拿铁吐司"


async def test_product_endpoints_limits_and_two_account_rls(
    two_users: tuple[Account, Account], monkeypatch: pytest.MonkeyPatch
) -> None:
    """产品库 API 契约、超限校验、模板下载与双账号 RLS 隔离（越权全 404）。"""
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))
    user_a, user_b = two_users

    async with new_client() as ca, new_client() as cb:
        csrf_a = await login(ca, user_a)
        csrf_b = await login(cb, user_b)

        # 下载模板
        tpl = await ca.get("/api/products/import/template")
        assert tpl.status_code == 200
        assert "spreadsheetml" in tpl.headers["content-type"]

        # 新建商品
        created = await ca.post(
            "/api/products",
            json={
                "name": "招牌低糖抹茶卷",
                "category": "伴手礼盒",
                "price_min": "88",
                "selling_points": "宇治抹茶+控糖",
                "avoid_taboos": ["含乳制品", "含咖啡因"],
            },
            headers=csrf_headers(csrf_a),
        )
        assert created.status_code == 201
        pid = created.json()["data"]["id"]

        # 列表返回 active_count=1；账号 B 列表为空且 active_count=0
        la = await ca.get("/api/products")
        lb = await cb.get("/api/products")
        assert la.status_code == 200 and la.json()["meta"]["active_count"] == 1
        assert lb.status_code == 200
        assert lb.json()["data"] == []
        assert lb.json()["meta"]["active_count"] == 0

        # 账号 B 越权 PATCH / DELETE 必须 404
        assert (
            await cb.patch(
                f"/api/products/{pid}",
                json={"status": "archived"},
                headers=csrf_headers(csrf_b),
            )
        ).status_code == 404
        assert (
            await cb.delete(f"/api/products/{pid}", headers=csrf_headers(csrf_b))
        ).status_code == 404

        # 501 行超限校验返回 400
        csv_501 = "产品名称,售价\n" + "\n".join(f"商品{i},10" for i in range(501))
        over = await ca.post(
            "/api/products/import/preview",
            files={"file": ("big.csv", csv_501.encode("utf-8"), "text/csv")},
            headers=csrf_headers(csrf_a),
        )
        assert over.status_code == 400
