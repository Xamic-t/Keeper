"""Batch 1：对话意图路由、对话内产品表格/清单暂存待审核、批次查询与双账号 RLS 隔离测试。"""

import io
import json

import httpx
import pytest
from openpyxl import Workbook
from sqlalchemy import select

from app.models.product import Product
from app.services import chat_intent
from app.services import product_import as import_service
from app.services.vision import ModelReply, vision
from tests.conftest import Account, csrf_headers, login, new_client, rls_session


def _sample_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["产品名称", "商品分类", "价格", "售卖状态", "核心卖点", "成分与禁忌"])
    ws.append(["低糖核桃欧包", "日常烘焙", "38", "在售", "0蔗糖天然酵种", "含坚果,含麸质"])
    ws.append(["樱花草莓慕斯礼盒", "季节限定", "168", "季节限定", "鲜果现做伴手礼", "含乳制品"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _unrecognised_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["ColA", "ColB"])
    ws.append(["foo", "bar"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── 1. 显式意图路由纯单测 ─────────────────────────────────


def test_classify_chat_intent_covers_all_categories() -> None:
    assert (
        chat_intent.classify_chat_intent("", filename="新品.xlsx").intent
        == "ingest_product_file"
    )
    assert (
        chat_intent.classify_chat_intent("帮我导一下", filename="menu.csv").intent
        == "ingest_product_file"
    )
    assert (
        chat_intent.classify_chat_intent("", filename="chat.png").intent
        == "ingest_chat_material"
    )
    assert chat_intent.classify_chat_intent("好的。").intent == "ack"
    assert chat_intent.classify_chat_intent("嗯嗯").intent == "ack"

    # 商品清单文本
    assert (
        chat_intent.classify_chat_intent(
            "新品清单：\n低糖核桃欧包 38元，0蔗糖\n桂花乌龙茶礼盒 ¥168 季节限定"
        ).intent
        == "ingest_product_text"
    )
    assert (
        chat_intent.classify_chat_intent("帮我导入这些新品：无糖抹茶司康 28元").intent
        == "ingest_product_text"
    )

    # 绝不误杀客户偏好/往来记账/商品查询
    assert (
        chat_intent.classify_chat_intent("王姐喜欢吃核桃欧包").intent != "ingest_product_text"
    )
    assert (
        chat_intent.classify_chat_intent("王姐今天买欧包转了 38 元").intent == "write_action"
    )
    assert (
        chat_intent.classify_chat_intent("店里有哪些无糖甜点？").intent == "query"
    )
    assert (
        chat_intent.classify_chat_intent("中秋适合给王姐推荐什么产品？").intent
        == "recommend_product"
    )
    assert (
        chat_intent.classify_chat_intent("明天提醒我给王姐寄样品").intent == "write_action"
    )

    # 显式聊天记录归档
    assert (
        chat_intent.classify_chat_intent(
            "王姐 14:20：最近在控糖，甜的少吃\n我 14:21：明白，下次给你留无糖的"
        ).intent
        == "ingest_chat_material"
    )
    assert (
        chat_intent.classify_chat_intent("帮我归档这段聊天记录：王姐说下周去杭州").intent
        == "ingest_chat_material"
    )


# ── 2. 对话上传 .xlsx / .csv 严格落 pending + 批次查询 + RLS 隔离 ──


async def test_chat_upload_xlsx_stages_pending_and_batch_review_rls(
    client: httpx.AsyncClient,
    two_users: tuple[Account, Account],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, user_b = two_users

    async def _no_enrich(*args: object, **kwargs: object) -> ModelReply:
        raise RuntimeError("offline")

    monkeypatch.setattr(vision, "extract", _no_enrich)

    csrf = await login(client, user_a)
    resp = await client.post(
        "/api/conversation/messages",
        data={"text": "这是本周新品表"},
        files={
            "file": (
                "products.xlsx",
                _sample_xlsx_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=csrf_headers(csrf),
    )
    assert resp.status_code == 200
    body = resp.json()["data"]
    assert body["intent"] == "ingest_product_file"
    assert len(body["actions"]) == 1
    action = body["actions"][0]
    assert action["type"] == "product_import"
    assert action["ok"] is True
    batch_id = action["meta"]["batch_id"]
    assert action["meta"]["staged_count"] == 2
    assert action["meta"]["ai_degraded"] is True

    # 红线校验：严禁跳过人工审核直接上架，数据库必须全是 pending，在售数为 0
    async with rls_session(user_a.id) as session:
        rows = list((await session.execute(select(Product))).scalars().all())
        assert len(rows) == 2
        assert all(r.status == "pending" for r in rows)
        assert all(r.import_batch_id == batch_id for r in rows)

    list_resp = await client.get("/api/products")
    assert list_resp.status_code == 200
    assert list_resp.json()["meta"]["active_count"] == 0
    assert list_resp.json()["data"] == []

    # 本人可通过 GET /api/products/import/{batch_id} 回查待审核批次
    batch_resp = await client.get(f"/api/products/import/{batch_id}")
    assert batch_resp.status_code == 200
    batch_data = batch_resp.json()["data"]
    assert batch_data["batch_id"] == batch_id
    assert len(batch_data["items"]) == 2
    assert batch_data["items"][0]["name"] == "低糖核桃欧包"

    # 双账号 RLS 交叉验证：第二账号查同一 batch_id 必须 404
    async with new_client() as client_b:
        await login(client_b, user_b)
        other_resp = await client_b.get(f"/api/products/import/{batch_id}")
        assert other_resp.status_code == 404


async def test_chat_upload_unrecognised_headers_returns_400(
    client: httpx.AsyncClient,
    single_user: Account,
) -> None:
    csrf = await login(client, single_user)
    resp = await client.post(
        "/api/conversation/messages",
        files={
            "file": (
                "weird.xlsx",
                _unrecognised_xlsx_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=csrf_headers(csrf),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


# ── 3. 对话发送商品清单文本（LLM 正常 + 降级兜底）与 SSE 路由 ──


async def test_chat_product_text_stages_pending_with_fallback(
    client: httpx.AsyncClient,
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fail_extract(*args: object, **kwargs: object) -> ModelReply:
        raise RuntimeError("no key")

    monkeypatch.setattr(vision, "extract", _fail_extract)

    csrf = await login(client, single_user)
    text = (
        "新品清单：\n"
        "1. 低糖海盐碱水结 22元，控糖早餐，含麸质\n"
        "2. 桂花龙井茶礼盒 ¥198，季节限定，伴手礼"
    )
    resp = await client.post(
        "/api/conversation/messages",
        data={"text": text},
        headers=csrf_headers(csrf),
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["intent"] == "ingest_product_text"
    assert data["actions"][0]["type"] == "product_import"
    assert data["actions"][0]["meta"]["staged_count"] == 2
    assert data["actions"][0]["meta"]["ai_degraded"] is True

    async with rls_session(single_user.id) as session:
        rows = list((await session.execute(select(Product))).scalars().all())
        assert len(rows) == 2
        assert all(r.status == "pending" for r in rows)


async def test_chat_stream_routes_product_text_to_pending_card(
    client: httpx.AsyncClient,
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "items": [
            {
                "name": "明前白茶伴手礼",
                "category": "茶饮礼盒",
                "price_min": 268,
                "price_max": 268,
                "status": "seasonal",
                "selling_points": "清甜回甘，适合送长辈",
                "scene_tags": ["伴手礼", "长辈送礼"],
                "target_audience": "爱喝淡茶的客户",
                "avoid_taboos": ["含咖啡因"],
            }
        ]
    }

    async def _fake_extract(*args: object, **kwargs: object) -> ModelReply:
        return ModelReply(
            parsed=payload,
            raw=json.dumps(payload, ensure_ascii=False),
            provider="fake",
            model="fake",
        )

    monkeypatch.setattr(vision, "extract", _fake_extract)

    csrf = await login(client, single_user)
    resp = await client.post(
        "/api/conversation/turn/stream",
        json={"text": "帮我上架一款新品：明前白茶伴手礼 268元，清甜回甘"},
        headers=csrf_headers(csrf),
    )
    assert resp.status_code == 200
    events = [
        json.loads(line.removeprefix("data:").strip())
        for line in resp.text.splitlines()
        if line.startswith("data:")
    ]
    final_events = [e for e in events if e.get("type") == "final"]
    assert len(final_events) == 1
    assert final_events[0]["intent"] == "ingest_product_text"
    assert final_events[0]["actions"][0]["type"] == "product_import"
    batch_id = final_events[0]["actions"][0]["meta"]["batch_id"]

    # 验证可查待审批次且人工确认后才转正
    async with rls_session(single_user.id) as session:
        staged = await import_service.get_staged_import_batch(session, batch_id)
        assert len(staged.items) == 1
        assert staged.items[0].name == "明前白茶伴手礼"
        assert "含咖啡因" in staged.items[0].avoid_taboos
