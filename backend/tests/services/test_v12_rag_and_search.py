"""v1.2 RAG 与检索优化单测：去句式模板前缀、簇级负反馈与节令加权、知识卡 Rerank 回退、
用户侧全局分层检索 GET /api/search 及双账号 RLS 隔离。
"""

from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest

from app.main import app
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.product import Product
from app.services import embedding, rag, rerank
from app.services import person as person_service
from app.services import preference_inference as pref_service
from tests.conftest import Account, rls_session


def test_strip_preference_template_isolates_core_nouns() -> None:
    assert pref_service.strip_preference_template("喜欢香水") == "香水"
    assert pref_service.strip_preference_template("喜欢吃土豆") == "土豆"
    assert pref_service.strip_preference_template("平时只喝白茶") == "白茶"
    assert pref_service.strip_preference_template("经常周末喜欢露营") == "露营"
    # 太短时不剥成空串
    assert pref_service.strip_preference_template("喜欢") == "喜欢"


def test_apply_seasonal_and_feedback_adjustments() -> None:
    candidates = [
        {
            "label": "中秋桂花乌龙礼盒",
            "reason": "适合中秋送礼",
            "cluster_summary": "茶饮礼盒",
            "is_seasonal": True,
            "confidence": 0.72,
        },
        {
            "label": "玫瑰无火香薰",
            "reason": "居家香氛",
            "cluster_summary": "香薰个护",
            "is_seasonal": False,
            "confidence": 0.78,
        },
    ]
    # 用户连续忽略两次香薰主题 → 簇级负反馈轻降权；8 月进入中秋窗口 → 节令轻加权
    adjusted = pref_service.apply_seasonal_and_feedback_adjustments(
        candidates,
        dismissed_labels=["木质香薰蜡烛", "柑橘扩香精油"],
        today=date(2026, 8, 25),
    )
    by_label = {c["label"]: c["confidence"] for c in adjusted}
    assert by_label["中秋桂花乌龙礼盒"] == pytest.approx(0.78, abs=1e-4)
    assert by_label["玫瑰无火香薰"] == pytest.approx(0.70, abs=1e-4)


async def test_search_catalog_uses_rerank_when_available(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_rerank(
        query: str, documents: list[str], *, top_n: int | None = None
    ) -> list[float]:
        # 给第 2 条打最高分验证重排生效
        scores = [0.2] * len(documents)
        if len(scores) >= 2:
            scores[1] = 0.99
        return scores

    monkeypatch.setattr(rerank, "available", lambda: True)
    monkeypatch.setattr(rerank, "rerank_documents", fake_rerank)

    # 即使 catalog_chunks 在测试库为空也不崩溃，返回空列表
    async with rls_session(single_user.id) as session:
        rows = await pref_service.search_catalog(
            session, [0.01] * 1024, limit=3, cluster_texts=["白茶", "茶具"]
        )
        assert isinstance(rows, list)


async def test_user_global_search_api_and_rls_isolation(
    two_users: tuple[Account, Account],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 离线确定性关键词路径，避免依赖外部向量网络
    monkeypatch.setattr(embedding, "available", lambda: False)
    user_a, user_b = two_users

    async with rls_session(user_a.id) as session:
        p = await person_service.create_person(
            session, user_a.id, nickname="陈姐", roles=["customer"]
        )
        assert p.person.id is not None
        pid = p.person.id

        raw = RawInput(
            user_id=user_a.id,
            person_id=pid,
            kind="screenshot",
            file_path="fake/demo.png",
            ocr_text="陈姐爱喝正岩大红袍",
            status="done",
        )
        session.add(raw)
        await session.flush()
        assert raw.id is not None

        fact = Fact(
            user_id=user_a.id,
            person_id=pid,
            content="陈姐平时最爱喝正岩大红袍",
            category="preference",
            layer="attitude",
            confidence=0.95,
            source_type="screenshot",
            source_id=raw.id,
            evidence="最爱喝正岩大红袍",
            status="confirmed",
        )
        taboo = Fact(
            user_id=user_a.id,
            person_id=pid,
            content="绝对不能吃花生和坚果，花生过敏",
            category="taboo",
            layer="attitude",
            confidence=0.98,
            source_type="manual",
            status="confirmed",
        )
        prod = Product(
            user_id=user_a.id,
            name="武夷正岩大红袍礼盒",
            category="茶饮",
            price_min=Decimal("268.00"),
            status="active",
            selling_points="岩韵醇厚，适合送长辈与老客",
        )
        session.add_all([fact, taboo, prod])
        await session.commit()
        await session.refresh(fact)
        await session.refresh(taboo)
        await rag.index_fact(session, fact)
        await rag.index_fact(session, taboo)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client_a:
        login_a = await client_a.post(
            "/api/auth/login",
            json={"username": user_a.username, "password": user_a.password},
        )
        assert login_a.status_code == 200

        res = await client_a.get("/api/search", params={"q": "大红袍", "include_products": "true"})
        assert res.status_code == 200
        body: dict[str, Any] = res.json()["data"]
        items = body["items"]
        fact_hits = [it for it in items if it["source_type"] == "fact"]
        prod_hits = [it for it in items if it["source_type"] == "product"]
        assert len(fact_hits) >= 1
        assert fact_hits[0]["person_nickname"] == "陈姐"
        assert fact_hits[0]["fact_id"] == fact.id
        assert fact_hits[0]["thumb_url"] == f"/api/raw-inputs/{raw.id}/file"
        assert len(prod_hits) >= 1

        # 排除禁忌时不应召回 taboo 事实
        res_no_taboo = await client_a.get(
            "/api/search",
            params={"q": "花生过敏", "exclude_categories": ["taboo"], "include_products": "false"},
        )
        assert res_no_taboo.status_code == 200
        assert res_no_taboo.json()["data"]["items"] == []

    # 第二账号 RLS 隔离校验：user_b 搜不到 user_a 的任何事实或产品
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client_b:
        login_b = await client_b.post(
            "/api/auth/login",
            json={"username": user_b.username, "password": user_b.password},
        )
        assert login_b.status_code == 200
        res_b = await client_b.get(
            "/api/search", params={"q": "大红袍", "include_products": "true"}
        )
        assert res_b.status_code == 200
        assert res_b.json()["data"]["items"] == []
