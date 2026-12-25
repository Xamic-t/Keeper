"""合法聊天记录导出解析器与导入编排服务（v1.1.1）。

对应文档：specs/03-ingest.md

合规与架构红线：
  ① 仅解析开放标准格式（.txt / .json / .csv / .html）与系统原生复制文本（微信多选复制等），
     绝不触碰任何客户端数据库或内存钩子。
  ② 绝不 import fastapi（保证可脱离 HTTP 独立单测）。
  ③ 绝不写 `where user_id`（多用户隔离由 PostgreSQL RLS 强制）。
  ④ 日志严禁出现人名、聊天原文或原始文件名，仅允许记录 ID 与计数。
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import BUSINESS_TZ, local_today
from app.core.errors import AppError, ErrorCode
from app.models.event import Event
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.services import extract as extract_service
from app.services import person as person_service
from app.services import quota as quota_service

logger = logging.getLogger(__name__)

MAX_EXPORT_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_EXPORT_CHARS = 100_000
DEFAULT_CHUNK_CHARS = 3500
DEFAULT_CHUNK_MESSAGES = 50
MAX_SINGLE_CHUNK_CHARS = 7800
MAX_SELF_NAMES = 50

SUPPORTED_FORMATS = frozenset({"auto", "wechat_text", "txt", "json", "csv", "html"})
DEFAULT_SELF_MARKERS = frozenset({"我", "me", "self", "本人", "自己"})

# ── 正则模式（微信多选复制 & 通用聊天记录文本） ────────────────────────────

_DATE_DIVIDER_RE = re.compile(
    r"^\s*[-—=*]{0,10}\s*"
    r"(?P<y>\d{4})[-/年](?P<m>\d{1,2})[-/月](?P<d>\d{1,2})日?"
    r"\s*[-—=*]{0,10}\s*$"
)

# 形式 1: `昵称 2026-04-12 14:30:05` / `昵称 2026/4/12 14:30` / `昵称 14:30` / `昵称 昨天 14:30`
_WECHAT_HEADER_RE = re.compile(
    r"^(?P<speaker>[^\n]{1,40}?)\s+"
    r"(?P<ts>(?:\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?\s+|今天\s+|昨天\s+)?"
    r"\d{1,2}:\d{2}(?::\d{2})?)\s*$"
)

# 形式 2: `2026-04-12 14:30:05 昵称`（部分导出工具时间戳在前）
_TS_FIRST_HEADER_RE = re.compile(
    r"^(?P<ts>\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?\s+\d{1,2}:\d{2}(?::\d{2})?)\s+"
    r"(?P<speaker>[^\n:：]{1,40})\s*$"
)

# 形式 3: `[2026-04-12 14:30:05] 昵称: 内容` 或 `[14:30] 昵称: 内容`
_BRACKET_INLINE_RE = re.compile(
    r"^\[(?P<ts>(?:\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?\s+)?\d{1,2}:\d{2}(?::\d{2})?)\]\s*"
    r"(?P<speaker>[^:：\n]{1,32})\s*[:：]\s*(?P<content>.+)$"
)

# 形式 4: `昵称: 内容` / `昵称：内容`（无时间戳对话行）
_COLON_INLINE_RE = re.compile(r"^(?P<speaker>[^:：\n\s][^:：\n]{0,24})\s*[:：]\s*(?P<content>.+)$")

_SPEAKER_FORBIDDEN_PUNCT = re.compile(r"[。！？!?，,;；]")
_URL_PREFIXES = ("http", "https", "ftp", "mailto", "tel")

_TS_FULL_RE = re.compile(
    r"^(?P<y>\d{4})[-/年](?P<m>\d{1,2})[-/月](?P<d>\d{1,2})日?"
    r"[T\s]+(?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?$"
)
_TS_REL_RE = re.compile(r"^(?P<rel>今天|昨天)\s+(?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?$")
_TS_TIME_ONLY_RE = re.compile(r"^(?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?$")

# JSON / CSV 字段别名
_SPEAKER_KEYS = (
    "speaker",
    "sender",
    "from",
    "author",
    "nickname",
    "name",
    "talker",
    "role",
    "发送人",
    "发言人",
    "昵称",
    "发送者",
)
_CONTENT_KEYS = (
    "content",
    "text",
    "message",
    "msg",
    "body",
    "内容",
    "消息",
    "消息内容",
    "正文",
)
_TIME_KEYS = (
    "said_at",
    "timestamp",
    "time",
    "datetime",
    "created_at",
    "create_time",
    "date",
    "时间",
    "发送时间",
    "日期",
)
_SELF_KEYS = ("is_self", "is_sender", "is_me", "self", "是否自己")
_JSON_LIST_KEYS = ("messages", "chats", "records", "items", "data", "list")


@dataclass(slots=True)
class ParsedMessage:
    """解析出的单条聊天消息。"""

    speaker: str
    role: str  # "me" | "other"
    content: str
    said_at: datetime | None = None


@dataclass(slots=True)
class ParsedChatExport:
    """整份聊天记录的解析结果。"""

    source_format: str
    messages: list[ParsedMessage]
    speakers: list[str]


@dataclass(slots=True)
class ChatChunk:
    """切块后的单批待抽取对话文本。"""

    index: int
    text: str
    messages: list[ParsedMessage]
    latest_said_at: datetime | None = None


@dataclass(slots=True)
class ChatExportIngestResult:
    """聊天记录导入全链路汇总结果。"""

    raw_input_ids: list[int]
    chunk_count: int
    message_count: int
    speakers: list[str]
    extraction_ids: list[int]
    auto_written: int
    pending_confirmations: int
    status: str


def parse_self_names(raw: str | Sequence[str] | None) -> list[str]:
    """将 JSON 数组、逗号/换行分隔字符串或序列规整为去重后的本人昵称列表。"""
    if raw is None:
        return []
    candidates: list[str] = []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError:
                loaded = None
            if isinstance(loaded, list):
                candidates = [str(item) for item in loaded if item is not None]
            else:
                candidates = [text]
        else:
            candidates = re.split(r"[,，\n;；]+", text)
    else:
        for item in raw:
            if isinstance(item, str) and item.strip().startswith("["):
                candidates.extend(parse_self_names(item))
            elif item is not None:
                candidates.extend(re.split(r"[,，\n;；]+", str(item)))

    seen: set[str] = set()
    cleaned: list[str] = []
    for name in candidates:
        stripped = name.strip()
        key = stripped.lower()
        if not stripped or key in seen:
            continue
        seen.add(key)
        cleaned.append(stripped)
        if len(cleaned) >= MAX_SELF_NAMES:
            break
    return cleaned


def decode_export_content(content: str | bytes) -> str:
    """校验体积（≤5MB / ≤100,000 字）与非空，拒绝二进制并解码为 UTF-8 字符串。"""
    if isinstance(content, bytes):
        if len(content) > MAX_EXPORT_BYTES:
            raise AppError(
                ErrorCode.FILE_TOO_LARGE,
                "聊天记录文件不能超过 5MB",
                status_code=413,
                detail={"max_mb": 5},
            )
        if b"\x00" in content:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "不支持二进制文件，请上传 .txt / .json / .csv / .html 文本导出",
                status_code=400,
            )
        text: str | None = None
        for encoding in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                text = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "文件编码无法识别，请使用 UTF-8 文本格式导出",
                status_code=400,
            )
    else:
        if len(content.encode("utf-8")) > MAX_EXPORT_BYTES:
            raise AppError(
                ErrorCode.FILE_TOO_LARGE,
                "聊天记录内容不能超过 5MB",
                status_code=413,
                detail={"max_mb": 5},
            )
        text = content.lstrip("\ufeff")

    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise AppError(ErrorCode.VALIDATION_ERROR, "导入内容不能为空", status_code=400)
    if len(normalized) > MAX_EXPORT_CHARS:
        raise AppError(
            ErrorCode.FILE_TOO_LARGE,
            f"单次导入不能超过 {MAX_EXPORT_CHARS} 字，请分段导入",
            status_code=413,
            detail={"max_chars": MAX_EXPORT_CHARS},
        )
    return normalized


def _parse_timestamp(value: Any, *, current_date: date | None = None) -> datetime | None:
    """将常见时间戳（ISO、微信日期时间、相对时间、仅时分、Unix 时间戳）转为 UTC datetime。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=BUSINESS_TZ)
        return dt.astimezone(UTC)
    if isinstance(value, int | float) and not isinstance(value, bool):
        ts = float(value)
        if ts <= 0:
            return None
        if ts >= 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None

    raw = str(value).strip()
    if not raw:
        return None

    # 纯数字字符串（Unix 秒/毫秒）
    if raw.isdigit() and len(raw) in (10, 13):
        return _parse_timestamp(int(raw), current_date=current_date)

    # ISO-8601（带 Z 或时区偏移）
    try:
        iso = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        dt = iso if iso.tzinfo is not None else iso.replace(tzinfo=BUSINESS_TZ)
        return dt.astimezone(UTC)
    except ValueError:
        pass

    full = _TS_FULL_RE.match(raw)
    if full:
        try:
            local_dt = datetime(
                int(full.group("y")),
                int(full.group("m")),
                int(full.group("d")),
                int(full.group("H")),
                int(full.group("M")),
                int(full.group("S") or 0),
                tzinfo=BUSINESS_TZ,
            )
            return local_dt.astimezone(UTC)
        except ValueError:
            return None

    rel = _TS_REL_RE.match(raw)
    if rel:
        base_day = local_today() - timedelta(days=1 if rel.group("rel") == "昨天" else 0)
        try:
            local_dt = datetime(
                base_day.year,
                base_day.month,
                base_day.day,
                int(rel.group("H")),
                int(rel.group("M")),
                int(rel.group("S") or 0),
                tzinfo=BUSINESS_TZ,
            )
            return local_dt.astimezone(UTC)
        except ValueError:
            return None

    only_time = _TS_TIME_ONLY_RE.match(raw)
    if only_time:
        base_day = current_date or local_today()
        try:
            local_dt = datetime(
                base_day.year,
                base_day.month,
                base_day.day,
                int(only_time.group("H")),
                int(only_time.group("M")),
                int(only_time.group("S") or 0),
                tzinfo=BUSINESS_TZ,
            )
            return local_dt.astimezone(UTC)
        except ValueError:
            return None

    return None


def _is_truthy_self(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, int | float):
        return val == 1
    if isinstance(val, str):
        return val.strip().lower() in {"1", "true", "yes", "me", "self", "是"}
    return False


def _classify_role(
    speaker: str,
    self_set: frozenset[str],
    *,
    explicit_self: bool = False,
) -> str:
    if explicit_self:
        return "me"
    if speaker.strip().lower() in self_set:
        return "me"
    return "other"


def _build_self_set(self_names: Sequence[str] | None) -> frozenset[str]:
    parsed = parse_self_names(self_names)
    return frozenset(DEFAULT_SELF_MARKERS | {name.lower() for name in parsed})


def _collect_speakers(messages: Sequence[ParsedMessage]) -> list[str]:
    seen: set[str] = set()
    speakers: list[str] = []
    for msg in messages:
        name = msg.speaker.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        speakers.append(name)
    return speakers


def _match_wechat_header(line: str) -> tuple[str, str] | None:
    """匹配 `昵称 时间` 或 `时间 昵称` 格式的消息头，返回 (speaker, raw_ts)。"""
    stripped = line.strip()
    if not stripped:
        return None
    m_ts_first = _TS_FIRST_HEADER_RE.match(stripped)
    if m_ts_first:
        speaker = m_ts_first.group("speaker").strip()
        if speaker and not _SPEAKER_FORBIDDEN_PUNCT.search(speaker):
            return speaker, m_ts_first.group("ts").strip()

    m_wx = _WECHAT_HEADER_RE.match(stripped)
    if m_wx:
        speaker = m_wx.group("speaker").strip()
        raw_ts = m_wx.group("ts").strip()
        if speaker and not _SPEAKER_FORBIDDEN_PUNCT.search(speaker):
            # 确认时间合法（避免把 "比例 99:88" 误判成时间）
            if _parse_timestamp(raw_ts) is not None:
                return speaker, raw_ts
    return None


def _parse_text_or_wechat(
    text: str, self_set: frozenset[str], *, force_wechat: bool = False
) -> tuple[str, list[ParsedMessage]]:
    """解析微信多选复制文本、带时间戳文本、`昵称: 内容` 或纯文本回退。"""
    lines = text.split("\n")
    messages: list[ParsedMessage] = []
    current_date: date | None = None
    cur_speaker: str | None = None
    cur_ts: datetime | None = None
    cur_lines: list[str] = []
    matched_wechat_headers = 0

    def _flush() -> None:
        nonlocal cur_speaker, cur_ts, cur_lines
        if cur_speaker is not None:
            body = "\n".join(cur_lines).strip()
            if body:
                messages.append(
                    ParsedMessage(
                        speaker=cur_speaker,
                        role=_classify_role(cur_speaker, self_set),
                        content=body,
                        said_at=cur_ts,
                    )
                )
        cur_speaker = None
        cur_ts = None
        cur_lines = []

    for line in lines:
        stripped = line.strip()
        divider = _DATE_DIVIDER_RE.match(stripped)
        if divider:
            _flush()
            try:
                current_date = date(
                    int(divider.group("y")), int(divider.group("m")), int(divider.group("d"))
                )
            except ValueError:
                pass
            continue

        header = _match_wechat_header(stripped)
        if header is not None:
            _flush()
            matched_wechat_headers += 1
            speaker, raw_ts = header
            parsed_ts = _parse_timestamp(raw_ts, current_date=current_date)
            if parsed_ts is not None:
                current_date = parsed_ts.astimezone(BUSINESS_TZ).date()
            cur_speaker = speaker
            cur_ts = parsed_ts
            continue

        bracket = _BRACKET_INLINE_RE.match(stripped)
        if bracket:
            _flush()
            matched_wechat_headers += 1
            speaker = bracket.group("speaker").strip()
            raw_ts = bracket.group("ts").strip()
            parsed_ts = _parse_timestamp(raw_ts, current_date=current_date)
            if parsed_ts is not None:
                current_date = parsed_ts.astimezone(BUSINESS_TZ).date()
            content = bracket.group("content").strip()
            if content:
                messages.append(
                    ParsedMessage(
                        speaker=speaker,
                        role=_classify_role(speaker, self_set),
                        content=content,
                        said_at=parsed_ts,
                    )
                )
            continue

        if cur_speaker is not None:
            if stripped or cur_lines:
                cur_lines.append(line.rstrip())
            continue

    _flush()
    if matched_wechat_headers > 0 and messages:
        return "wechat_text", messages

    # 尝试 `昵称: 内容` 行级解析
    colon_msgs: list[ParsedMessage] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        m_colon = _COLON_INLINE_RE.match(stripped)
        if m_colon:
            sp = m_colon.group("speaker").strip()
            body = m_colon.group("content").strip()
            if (
                sp
                and body
                and sp.lower() not in _URL_PREFIXES
                and not _SPEAKER_FORBIDDEN_PUNCT.search(sp)
                and not sp.isdigit()
            ):
                colon_msgs.append(
                    ParsedMessage(
                        speaker=sp,
                        role=_classify_role(sp, self_set),
                        content=body,
                        said_at=None,
                    )
                )
                continue
        if colon_msgs:
            colon_msgs[-1].content = f"{colon_msgs[-1].content}\n{stripped}"

    if len(colon_msgs) >= 1 and (len(colon_msgs) >= 2 or not force_wechat):
        return ("wechat_text" if force_wechat else "txt"), colon_msgs

    # 纯文本兜底：按非空段落作为消息
    if force_wechat and not text.strip():
        raise AppError(ErrorCode.UNPROCESSABLE, "未解析出有效微信聊天记录", status_code=422)

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    fallback = [
        ParsedMessage(speaker="对方", role="other", content=para, said_at=None)
        for para in paragraphs
    ]
    return ("wechat_text" if force_wechat else "txt"), fallback


def _pick_field(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    lower_map = {str(k).strip().lower(): v for k, v in mapping.items() if k is not None}
    for key in keys:
        val = lower_map.get(key.lower())
        if val is not None and str(val).strip() != "":
            return val
    return None


def _parse_json_export(text: str, self_set: frozenset[str]) -> list[ParsedMessage]:
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AppError(
            ErrorCode.UNPROCESSABLE,
            "JSON 聊天记录格式损坏，无法解析",
            status_code=422,
        ) from exc

    items: list[Any] | None = None
    if isinstance(loaded, list):
        items = loaded
    elif isinstance(loaded, dict):
        for key in _JSON_LIST_KEYS:
            if isinstance(loaded.get(key), list):
                items = loaded[key]
                break

    if items is None:
        raise AppError(
            ErrorCode.UNPROCESSABLE,
            "JSON 顶层应为消息数组或包含 messages 数组字段",
            status_code=422,
        )

    messages: list[ParsedMessage] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        raw_content = _pick_field(entry, _CONTENT_KEYS)
        if raw_content is None:
            continue
        content = str(raw_content).strip()
        if not content:
            continue
        raw_speaker = _pick_field(entry, _SPEAKER_KEYS)
        explicit_self = _is_truthy_self(_pick_field(entry, _SELF_KEYS))
        speaker = (
            str(raw_speaker).strip()
            if raw_speaker is not None
            else ("我" if explicit_self else "对方")
        )
        said_at = _parse_timestamp(_pick_field(entry, _TIME_KEYS))
        messages.append(
            ParsedMessage(
                speaker=speaker,
                role=_classify_role(speaker, self_set, explicit_self=explicit_self),
                content=content,
                said_at=said_at,
            )
        )
    return messages


def _parse_csv_export(text: str, self_set: frozenset[str]) -> list[ParsedMessage]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise AppError(ErrorCode.UNPROCESSABLE, "CSV 缺少表头行", status_code=422)

    norm_headers = {str(h).strip().lstrip("\ufeff").lower() for h in reader.fieldnames if h}
    if not any(key.lower() in norm_headers for key in _CONTENT_KEYS):
        raise AppError(
            ErrorCode.UNPROCESSABLE,
            "CSV 缺少消息内容列（需包含 content / text / message / 内容 等表头）",
            status_code=422,
        )

    messages: list[ParsedMessage] = []
    try:
        for row in reader:
            if not row:
                continue
            cleaned_row = {
                str(k).strip().lstrip("\ufeff"): v for k, v in row.items() if k is not None
            }
            raw_content = _pick_field(cleaned_row, _CONTENT_KEYS)
            if raw_content is None:
                continue
            content = str(raw_content).strip()
            if not content:
                continue
            raw_speaker = _pick_field(cleaned_row, _SPEAKER_KEYS)
            explicit_self = _is_truthy_self(_pick_field(cleaned_row, _SELF_KEYS))
            speaker = (
                str(raw_speaker).strip()
                if raw_speaker is not None
                else ("我" if explicit_self else "对方")
            )
            said_at = _parse_timestamp(_pick_field(cleaned_row, _TIME_KEYS))
            messages.append(
                ParsedMessage(
                    speaker=speaker,
                    role=_classify_role(speaker, self_set, explicit_self=explicit_self),
                    content=content,
                    said_at=said_at,
                )
            )
    except csv.Error as exc:
        raise AppError(ErrorCode.UNPROCESSABLE, "CSV 格式损坏，无法解析", status_code=422) from exc
    return messages


class _ChatHtmlExtractor(HTMLParser):
    """安全提取 HTML 中的表格行与可见文本块（自动忽略 script/style/head）。"""

    _SKIP_TAGS = frozenset({"script", "style", "head", "noscript", "template"})
    _BLOCK_TAGS = frozenset(
        {
            "p",
            "div",
            "br",
            "li",
            "tr",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "section",
            "article",
            "pre",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_tr = False
        self._in_cell = False
        self._cell_is_header = False
        self._cur_cell: list[str] = []
        self._cur_row: list[str] = []
        self._cur_row_is_header = False
        self.table_rows: list[tuple[bool, list[str]]] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if tag == "tr":
            self._in_tr = True
            self._cur_row = []
            self._cur_row_is_header = False
        elif tag in ("td", "th") and self._in_tr:
            self._in_cell = True
            self._cell_is_header = tag == "th"
            if self._cell_is_header:
                self._cur_row_is_header = True
            self._cur_cell = []
        elif tag == "br":
            if self._in_cell:
                self._cur_cell.append("\n")
            self.text_parts.append("\n")
        elif tag in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if tag in ("td", "th") and self._in_cell:
            self._in_cell = False
            self._cur_row.append("".join(self._cur_cell).strip())
            self._cur_cell = []
        elif tag == "tr" and self._in_tr:
            self._in_tr = False
            if any(cell for cell in self._cur_row):
                self.table_rows.append((self._cur_row_is_header, self._cur_row))
            self._cur_row = []
        elif tag in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_cell:
            self._cur_cell.append(data)
        self.text_parts.append(data)


def _parse_html_table(
    rows: list[tuple[bool, list[str]]], self_set: frozenset[str]
) -> list[ParsedMessage]:
    if not rows:
        return []
    messages: list[ParsedMessage] = []
    # 检测表头映射
    first_is_header, first_cells = rows[0]
    col_speaker: int | None = None
    col_content: int | None = None
    col_time: int | None = None
    start_idx = 0

    lower_first = [c.strip().lower() for c in first_cells]
    if first_is_header or any(c in {k.lower() for k in _CONTENT_KEYS} for c in lower_first):
        for idx, h in enumerate(lower_first):
            if col_speaker is None and h in {k.lower() for k in _SPEAKER_KEYS}:
                col_speaker = idx
            elif col_content is None and h in {k.lower() for k in _CONTENT_KEYS}:
                col_content = idx
            elif col_time is None and h in {k.lower() for k in _TIME_KEYS}:
                col_time = idx
        if col_content is not None:
            start_idx = 1

    for is_header, cells in rows[start_idx:]:
        if is_header:
            continue
        if col_content is not None:
            content = cells[col_content].strip() if col_content < len(cells) else ""
            speaker = (
                cells[col_speaker].strip()
                if (
                    col_speaker is not None
                    and col_speaker < len(cells)
                    and cells[col_speaker].strip()
                )
                else "对方"
            )
            said_at = (
                _parse_timestamp(cells[col_time])
                if col_time is not None and col_time < len(cells)
                else None
            )
        elif len(cells) >= 3 and _parse_timestamp(cells[0]) is not None:
            said_at = _parse_timestamp(cells[0])
            speaker = cells[1].strip() or "对方"
            content = cells[2].strip()
        elif len(cells) == 2:
            said_at = None
            speaker = cells[0].strip() or "对方"
            content = cells[1].strip()
        else:
            continue

        if content:
            messages.append(
                ParsedMessage(
                    speaker=speaker,
                    role=_classify_role(speaker, self_set),
                    content=content,
                    said_at=said_at,
                )
            )
    return messages


def _parse_html_export(text: str, self_set: frozenset[str]) -> list[ParsedMessage]:
    extractor = _ChatHtmlExtractor()
    extractor.feed(text)
    extractor.close()

    table_msgs = _parse_html_table(extractor.table_rows, self_set)
    if table_msgs:
        return table_msgs

    visible_text = "\n".join(
        line.strip() for line in "".join(extractor.text_parts).splitlines() if line.strip()
    ).strip()
    if not visible_text:
        return []
    _, msgs = _parse_text_or_wechat(visible_text, self_set)
    return msgs


def _detect_format(text: str, *, filename: str | None, source_format: str | None) -> str:
    fmt = (source_format or "auto").strip().lower()
    if fmt not in SUPPORTED_FORMATS:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "不支持的导入格式，仅支持 auto / wechat_text / txt / json / csv / html",
            status_code=400,
        )
    if fmt != "auto":
        return fmt

    ext = Path(filename or "").suffix.lower().lstrip(".")
    if ext == "json":
        return "json"
    if ext == "csv":
        return "csv"
    if ext in ("html", "htm"):
        return "html"

    head = text.lstrip()
    if head.startswith("{") or head.startswith("["):
        try:
            json.loads(text)
            return "json"
        except json.JSONDecodeError:
            pass

    head_lower = head[:512].lower()
    if (
        head_lower.startswith("<!doctype html")
        or head_lower.startswith("<html")
        or ("<div" in head_lower and "</div>" in text.lower())
        or ("<table" in head_lower and "</table>" in text.lower())
    ):
        return "html"

    first_line = text.split("\n", 1)[0]
    if "," in first_line:
        cols = {c.strip().strip('"').strip("'").lower() for c in first_line.split(",")}
        if any(k.lower() in cols for k in _CONTENT_KEYS) and len(cols) >= 2:
            return "csv"

    return "txt"


def parse_chat_export(
    text: str,
    *,
    filename: str | None = None,
    source_format: str | None = None,
    self_names: Sequence[str] | None = None,
) -> ParsedChatExport:
    """自动或按指定格式解析聊天记录导出文本，识别发言人角色（me/other）与时间（said_at）。"""
    normalized = decode_export_content(text)
    self_set = _build_self_set(self_names)
    fmt = _detect_format(normalized, filename=filename, source_format=source_format)

    if fmt == "json":
        messages = _parse_json_export(normalized, self_set)
        resolved_fmt = "json"
    elif fmt == "csv":
        messages = _parse_csv_export(normalized, self_set)
        resolved_fmt = "csv"
    elif fmt == "html":
        messages = _parse_html_export(normalized, self_set)
        resolved_fmt = "html"
    else:
        resolved_fmt, messages = _parse_text_or_wechat(
            normalized, self_set, force_wechat=(fmt == "wechat_text")
        )

    if not messages:
        raise AppError(
            ErrorCode.UNPROCESSABLE,
            "未解析出有效聊天消息，请检查文件内容或格式",
            status_code=422,
        )

    return ParsedChatExport(
        source_format=resolved_fmt,
        messages=messages,
        speakers=_collect_speakers(messages),
    )


def _format_message_line(msg: ParsedMessage) -> str:
    label = "我" if msg.role == "me" else (msg.speaker.strip() or "对方")
    if msg.said_at is not None:
        local_dt = msg.said_at.astimezone(BUSINESS_TZ)
        prefix = f"[{local_dt.strftime('%Y-%m-%d %H:%M')}] "
    else:
        prefix = ""
    return f"{prefix}{label}: {msg.content.strip()}"


def chunk_messages(
    messages: Sequence[ParsedMessage],
    *,
    max_chars: int = DEFAULT_CHUNK_CHARS,
    max_messages: int = DEFAULT_CHUNK_MESSAGES,
) -> list[ChatChunk]:
    """按字符与条数上限将消息切块并渲染为标准对话文本。"""
    if not messages:
        raise AppError(ErrorCode.UNPROCESSABLE, "没有可切块的聊天消息", status_code=422)

    char_cap = max(200, min(max_chars, MAX_SINGLE_CHUNK_CHARS))
    msg_cap = max(1, max_messages)

    chunks: list[ChatChunk] = []
    buf_lines: list[str] = []
    buf_msgs: list[ParsedMessage] = []
    buf_chars = 0
    latest_ts: datetime | None = None

    def _emit() -> None:
        nonlocal buf_lines, buf_msgs, buf_chars, latest_ts
        if not buf_lines:
            return
        chunks.append(
            ChatChunk(
                index=len(chunks),
                text="\n".join(buf_lines)[:MAX_SINGLE_CHUNK_CHARS],
                messages=list(buf_msgs),
                latest_said_at=latest_ts,
            )
        )
        buf_lines = []
        buf_msgs = []
        buf_chars = 0
        latest_ts = None

    for msg in messages:
        line = _format_message_line(msg)
        # 单条超长消息按上限分段，不丢失内容
        if len(line) > char_cap:
            _emit()
            for start in range(0, len(line), char_cap):
                part = line[start : start + char_cap]
                chunks.append(
                    ChatChunk(
                        index=len(chunks),
                        text=part,
                        messages=[msg],
                        latest_said_at=msg.said_at,
                    )
                )
            continue

        added = len(line) + (1 if buf_lines else 0)
        if buf_lines and (buf_chars + added > char_cap or len(buf_msgs) >= msg_cap):
            _emit()

        buf_lines.append(line)
        buf_msgs.append(msg)
        buf_chars += added
        if msg.said_at is not None and (latest_ts is None or msg.said_at > latest_ts):
            latest_ts = msg.said_at

    _emit()
    return chunks


async def ingest_chat_export(
    session: AsyncSession,
    user_id: int,
    *,
    content: str | bytes,
    filename: str | None = None,
    source_format: str | None = None,
    person_id: int | None = None,
    self_names: Sequence[str] | None = None,
    source_channel: str = "web",
) -> ChatExportIngestResult:
    """聊天记录导入编排：校验、解析分块落库并串联走降噪+抽取+自动落库管道。"""
    if person_id is not None and await session.get(Person, person_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    text = decode_export_content(content)
    parsed = parse_chat_export(
        text,
        filename=filename,
        source_format=source_format,
        self_names=self_names,
    )
    chunks = chunk_messages(parsed.messages)

    await quota_service.check_and_consume(
        session, user_id=user_id, kind="extract", amount=len(chunks)
    )

    base_name = (filename or f"chat-export.{parsed.source_format}").strip()[:220]
    raw_rows: list[RawInput] = []
    overall_latest_ts: datetime | None = None
    for idx, chunk in enumerate(chunks, start=1):
        display_name = (
            f"{base_name} ({idx}/{len(chunks)})"[:255] if len(chunks) > 1 else base_name[:255]
        )
        row = RawInput(
            user_id=user_id,
            person_id=person_id,
            kind="text",
            source_channel=source_channel,
            original_filename=display_name or None,
            raw_text=chunk.text,
            status="pending",
        )
        session.add(row)
        raw_rows.append(row)
        if chunk.latest_said_at is not None and (
            overall_latest_ts is None or chunk.latest_said_at > overall_latest_ts
        ):
            overall_latest_ts = chunk.latest_said_at

    await session.flush()
    raw_input_ids = [int(row.id) for row in raw_rows if row.id is not None]
    if person_id is not None and overall_latest_ts is not None:
        await person_service.advance_last_interaction(session, person_id, overall_latest_ts)
    await session.commit()

    # 串联调用既有降噪 + 抽取 + 自动落库（confirmed）管道
    extraction_ids: list[int] = []
    auto_written = 0
    prior: extract_service.PriorContext | None = None
    for raw_id in raw_input_ids:
        res = await extract_service.extract_from_raw_input(
            raw_id,
            user_id,
            forced_person_id=person_id,
            prior_context=prior,
        )
        if res.extraction_log_id is not None:
            extraction_ids.append(res.extraction_log_id)
        auto_written += int(res.auto_applied_count or 0)
        if res.is_chat and (res.person_id is not None or res.detected_name or res.segments):
            prior = extract_service.PriorContext(
                person_id=res.person_id
                if res.person_id is not None
                else (prior.person_id if prior else None),
                detected_name=res.detected_name or (prior.detected_name if prior else None),
                last_segments=[
                    {"speaker": seg.speaker, "content": seg.content}
                    for seg in res.segments[-3:]
                ],
            )

    # 汇总最新状态与待确认条数（直查标量列，避免 expire_on_commit=False 命中旧缓存）
    status_rows = (
        await session.execute(
            select(RawInput.status, RawInput.denoise_status).where(RawInput.id.in_(raw_input_ids))
        )
    ).all()
    failed_count = sum(1 for st, _ in status_rows if st == "failed")
    denoised_count = sum(1 for _, ds in status_rows if ds == "skipped_noise")
    if failed_count == len(raw_input_ids):
        overall_status = "failed"
    elif failed_count > 0:
        overall_status = "partial"
    elif denoised_count == len(raw_input_ids):
        overall_status = "denoised"
    else:
        overall_status = "done"

    pending_confirmations = 0
    for model in (Fact, Event, Ledger):
        pending_confirmations += int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(model)
                    .where(
                        model.source_type == "text",
                        model.source_id.in_(raw_input_ids),
                        model.status == "pending",
                    )
                )
            ).scalar_one()
        )

    logger.info(
        "chat export ingested user_id=%s person_id=%s chunks=%d messages=%d auto=%d status=%s",
        user_id,
        person_id,
        len(chunks),
        len(parsed.messages),
        auto_written,
        overall_status,
    )
    return ChatExportIngestResult(
        raw_input_ids=raw_input_ids,
        chunk_count=len(chunks),
        message_count=len(parsed.messages),
        speakers=parsed.speakers,
        extraction_ids=extraction_ids,
        auto_written=auto_written,
        pending_confirmations=pending_confirmations,
        status=overall_status,
    )
