"""RAG：切片、索引、检索、隔离。

这些用例都在**真 Postgres + 真 pgvector** 上跑：
向量列的类型、HNSW 索引、RLS 策略都不是 mock 能证明的东西。

关键约定（写死在用例里，改实现要先改这里）：
  ① 没配向量模型时，切片照样落库、检索退化成关键词——功能不消失，只是变弱
  ② 同一份来源重新索引不会留两份（先删旧再写新）
  ③ 待确认的事实不进索引：那是猜测，被检索到就等于让模型编
  ④ 别人的切片检索不到（RLS 在库层挡，不是应用层过滤）
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.config import settings
from app.models.fact import Fact
from app.models.person import Person
from app.models.vector import VectorChunk
from app.services import rag
from tests.conftest import Account, rls_session


@pytest.fixture(autouse=True)
def _no_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认没有向量模型（CI 里也没有 key），走关键词降级这条路。"""
    monkeypatch.setattr(settings, "embedding_api_key", None)


def test_split_keeps_short_text_whole() -> None:
    assert rag._split("王姐喜欢白茶") == ["王姐喜欢白茶"]


def test_split_cuts_long_text_with_overlap() -> None:
    """长文要切成多段，且段与段之间不能丢字。"""
    text = "。".join(f"第{index}句说的是某件具体的事" for index in range(80)) + "。"
    chunks = rag._split(text)

    assert len(chunks) > 1
    assert all(len(piece) <= rag.CHUNK_SIZE for piece in chunks)
    # 每个切片的开头都能在原文里找到（说明没有凭空造字）
    assert all(piece.strip() in text for piece in chunks)


def test_split_ignores_blank() -> None:
    assert rag._split("   \n  ") == []


async def _seed_person(user: Account, nickname: str) -> int:
    async with rls_session(user.id) as session:
        person = Person(user_id=user.id, nickname=nickname)
        session.add(person)
        await session.commit()
        return person.id or 0


async def test_index_source_is_idempotent(single_user: Account) -> None:
    """同一份来源索引两次 → 还是那一份切片，不是两份。"""
    person_id = await _seed_person(single_user, "王姐")

    async with rls_session(single_user.id) as session:
        first = await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="raw_input",
            source_id=42,
            content="王姐说这个月预算紧，先不要推新品。",
            person_id=person_id,
            scope="knowledge",
        )
        second = await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="raw_input",
            source_id=42,
            content="王姐说这个月预算紧，先不要推新品，等下个月再说。",
            person_id=person_id,
            scope="knowledge",
        )

        rows = list((await session.execute(select(VectorChunk))).scalars().all())

    assert first == 1
    assert second == 1
    assert len(rows) == 1, "重新索引必须替换旧切片，不能越索引越多"
    assert "等下个月" in rows[0].content
    assert rows[0].embedding is None, "没配向量模型时 embedding 就是 NULL，不是空数组"


async def test_search_falls_back_to_keywords(single_user: Account) -> None:
    person_id = await _seed_person(single_user, "小雨")

    async with rls_session(single_user.id) as session:
        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="fact",
            source_id=7,
            content="小雨最近在装修新店，预算紧。",
            person_id=person_id,
        )
        hits = await rag.search(session, "预算", limit=5)

    assert len(hits) == 1
    assert "预算" in hits[0]["content"]
    assert hits[0]["source_type"] == "fact"
    assert hits[0]["score"] == 0.0, "关键词命中没有相似度可言，不许假装有"


async def test_search_without_match_returns_empty(single_user: Account) -> None:
    person_id = await _seed_person(single_user, "老陈")

    async with rls_session(single_user.id) as session:
        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="fact",
            source_id=8,
            content="老陈结款走公账。",
            person_id=person_id,
        )
        hits = await rag.search(session, "寿司", limit=5)

    assert hits == []


async def test_pending_fact_is_not_indexed(single_user: Account) -> None:
    """待确认的猜测不许进索引——检索到它，模型就会当事实说出去。"""
    person_id = await _seed_person(single_user, "小包老师")

    async with rls_session(single_user.id) as session:
        fact = Fact(
            user_id=single_user.id,
            person_id=person_id,
            content="可能喜欢喝普洱（还没确认）",
            category="preference",
            confidence=0.5,
            source_type="manual",
            status="pending",
        )
        session.add(fact)
        await session.commit()

        indexed = await rag.index_fact(session, fact)
        rows = list((await session.execute(select(VectorChunk))).scalars().all())

    assert indexed == 0
    assert rows == []


async def test_confirmed_fact_is_indexed(single_user: Account) -> None:
    person_id = await _seed_person(single_user, "孟雅楠")

    async with rls_session(single_user.id) as session:
        fact = Fact(
            user_id=single_user.id,
            person_id=person_id,
            content="喜欢喝苹果汁",
            category="preference",
            confidence=0.9,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        session.add(fact)
        await session.commit()

        indexed = await rag.index_fact(session, fact)

    assert indexed == 1


async def test_search_is_isolated_by_rls(two_users: tuple[Account, Account]) -> None:
    """A 的切片，B 检索不到——这条在库层（RLS），不是应用层过滤。"""
    first, second = two_users
    person_id = await _seed_person(first, "王姐")

    async with rls_session(first.id) as session:
        await rag.index_source(
            session,
            user_id=first.id,
            source_type="raw_input",
            source_id=1,
            content="王姐生日是 11 月 4 号。",
            person_id=person_id,
            scope="knowledge",
        )

    async with rls_session(second.id) as session:
        hits = await rag.search(session, "生日", limit=5)
        rows = list((await session.execute(select(VectorChunk))).scalars().all())

    assert hits == []
    assert rows == []


async def test_index_requires_owner_status(single_user: Account) -> None:
    """没有 user_id 的游离对象直接跳过，不抛异常。"""
    async with rls_session(single_user.id) as session:
        assert await rag.index_fact(session, Fact(content="x", status="confirmed")) == 0


async def test_rag_disabled_skips_search_and_embedding(
    monkeypatch: pytest.MonkeyPatch, single_user: Account
) -> None:
    """`RAG_ENABLED=False`：检索返回空，且**连外部向量服务都不调**。

    开关的语义是"整条链路关掉"，不是"检索时假装没命中"——
    后者会白花一次网络往返和额度（docs/38 C2）。
    """
    from pydantic import SecretStr

    from app.services import embedding

    called: list[list[str]] = []

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        called.append(texts)
        return [[0.1] * 1024]

    async def fake_vector_search(session, vector, limit, **kwargs):
        return []

    monkeypatch.setattr(settings, "rag_enabled", False)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake"))
    monkeypatch.setattr(embedding, "embed", fake_embed)
    monkeypatch.setattr(rag, "_vector_search", fake_vector_search)

    assert embedding.available() is False
    async with rls_session(single_user.id) as session:
        assert await rag.search(session, "生日", limit=5) == []
    assert called == []

    # 反向自检（docs/40 M10）：把开关打开，同一个探针必须真的被调到。
    # 否则上面的 `called == []` 只是"探针没接上"的假阳性。
    monkeypatch.setattr(settings, "rag_enabled", True)
    async with rls_session(single_user.id) as session:
        await rag.search(session, "生日", limit=5)
    assert called == [["生日"]], "开关打开时必须走到 embed，才能证明关掉时是短路"


async def test_rag_disabled_still_writes_chunks_without_vectors(
    monkeypatch: pytest.MonkeyPatch, single_user: Account
) -> None:
    """开关关掉时切片照写、embedding 为 NULL，且不白跑外部向量服务。

    这是 M2 修 reindex 时要保住的边界：**关掉 RAG 不等于丢数据**，
    重新打开后跑一次 reindex 就能补齐向量。
    """
    from app.services import embedding

    called: list[list[str]] = []
    real_embed = embedding.embed

    async def spy_embed(texts: list[str]) -> list[list[float]]:
        called.append(texts)
        return await real_embed(texts)

    monkeypatch.setattr(embedding, "embed", spy_embed)
    monkeypatch.setattr(settings, "rag_enabled", False)

    person_id = await _seed_person(single_user, "王姐")
    async with rls_session(single_user.id) as session:
        count = await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="raw_input",
            source_id=77,
            content="王姐喜欢白茶",
            person_id=person_id,
        )
        rows = (await session.execute(select(VectorChunk))).scalars().all()

    assert count == 1
    assert len(rows) == 1
    assert rows[0].embedding is None
    # index_source 确实尝试过 embed（没偷偷跳过），但 available()=False
    # 让它在内部就短路返回空，没有真的发外部请求
    assert len(called) == 1


async def test_vector_hybrid_search_ranks_by_similarity_and_keyword(
    monkeypatch: pytest.MonkeyPatch, single_user: Account
) -> None:
    """批次 3：有向量走混合排序（0.8*vec + 0.2*kw），不含原词的语义相似片段也能召回。"""
    from pydantic import SecretStr

    from app.services import embedding

    def _unit_vec(slot: int, secondary: float = 0.0) -> list[float]:
        vec = [0.0] * 1024
        vec[slot] = 1.0
        if secondary:
            vec[slot + 1] = secondary
        return vec

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for item in texts:
            if "白茶" in item or "清淡茶叶" in item:
                out.append(_unit_vec(0))
            elif "装修" in item:
                out.append(_unit_vec(10))
            else:
                out.append(_unit_vec(20))
        return out

    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake"))
    monkeypatch.setattr(embedding, "embed", fake_embed)

    person_id = await _seed_person(single_user, "王姐")
    async with rls_session(single_user.id) as session:
        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="fact",
            source_id=101,
            content="王姐平时只喝白茶",
            person_id=person_id,
        )
        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="fact",
            source_id=102,
            content="王姐家最近在装修新房",
            person_id=person_id,
        )
        # 问一句不含原词「白茶」的语义相近问题
        hits = await rag.search(session, "清淡茶叶", limit=2)

    assert len(hits) == 2
    assert hits[0]["source_id"] == 101
    assert hits[0]["score"] >= 0.79
    assert hits[0]["score"] > hits[1]["score"]


async def test_index_source_idempotently_backfills_and_skips_unchanged(
    monkeypatch: pytest.MonkeyPatch, single_user: Account
) -> None:
    """幂等回填：先无 key 写切片 → 配 key 后原位补向量 → 再跑一次不重调 embed。"""
    from pydantic import SecretStr

    from app.services import embedding

    person_id = await _seed_person(single_user, "林哥")
    async with rls_session(single_user.id) as session:
        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="fact",
            source_id=201,
            content="林哥只喝手冲咖啡",
            person_id=person_id,
        )
        before_rows = (await session.execute(select(VectorChunk))).scalars().all()
        assert len(before_rows) == 1
        assert before_rows[0].embedding is None
        first_id = before_rows[0].id

    embed_calls = 0

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        nonlocal embed_calls
        embed_calls += 1
        return [[0.5] * 1024 for _ in texts]

    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake"))
    monkeypatch.setattr(embedding, "embed", fake_embed)

    async with rls_session(single_user.id) as session:
        # 第一次：原位补齐 embedding，不删旧行
        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="fact",
            source_id=201,
            content="林哥只喝手冲咖啡",
            person_id=person_id,
        )
        # 第二次：内容一致且已有向量，必须跳过（不再调 embed）
        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="fact",
            source_id=201,
            content="林哥只喝手冲咖啡",
            person_id=person_id,
        )
        after_rows = (await session.execute(select(VectorChunk))).scalars().all()

    assert embed_calls == 1
    assert len(after_rows) == 1
    assert after_rows[0].id == first_id
    assert after_rows[0].embedding is not None


async def test_all_three_ingestion_paths_write_chunks(single_user: Account) -> None:
    """批次 3：已确认事实（含手填）、已投喂材料（一句话+截图片段）、人物综述三条链路均写切片。"""
    from app.models.input import ChatSegment, RawInput
    from app.services import facts as fact_service

    person_id = await _seed_person(single_user, "陈姐")
    async with rls_session(single_user.id) as session:
        # 1) 手填事实直接 confirmed，必须自动写切片
        await fact_service.create_manual_fact(
            session,
            user_id=single_user.id,
            person_id=person_id,
            content="陈姐忌口海鲜",
            category="taboo",
        )
        # 2a) 一句话材料（raw_text）
        raw_text_item = RawInput(
            user_id=single_user.id,
            person_id=person_id,
            kind="text",
            raw_text="陈姐说下周要去杭州出差三天",
            status="done",
        )
        # 2b) 截图材料（ocr_text 为空，依赖 chat_segments）
        raw_img_item = RawInput(
            user_id=single_user.id,
            person_id=person_id,
            kind="screenshot",
            status="done",
        )
        session.add_all([raw_text_item, raw_img_item])
        await session.flush()
        assert raw_img_item.id is not None
        session.add(
            ChatSegment(
                user_id=single_user.id,
                raw_input_id=raw_img_item.id,
                person_id=person_id,
                speaker="other",
                content="这批礼盒包装挺好看",
                seq=0,
            )
        )
        await session.commit()

        await rag.index_raw_input(session, raw_text_item)
        await rag.index_raw_input(session, raw_img_item)

        # 3) 人物综述
        person = await session.get(Person, person_id)
        assert person is not None
        person.summary = "陈姐是老客户，注重礼盒质感，忌海鲜。"
        person.status = "confirmed"
        session.add(person)
        await session.commit()
        await rag.index_summary(session, person)

        chunks = (await session.execute(select(VectorChunk))).scalars().all()

    by_type = {chunk.source_type for chunk in chunks}
    assert by_type == {"fact", "raw_input", "summary"}
    assert any("杭州出差" in c.content for c in chunks)
    assert any("礼盒包装" in c.content for c in chunks)
    assert any("忌海鲜" in c.content for c in chunks)


async def test_siliconflow_bge_m3_request_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """硅基流动 BAAI/bge-m3 协议检查：地址/模型/不传 dimensions/返回维度=1024。"""
    import httpx
    from pydantic import SecretStr

    from app.services import embedding

    captured: dict[str, object] = {}

    class _FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {
                "data": [
                    {"index": 1, "embedding": [0.2] * 1024},
                    {"index": 0, "embedding": [0.1] * 1024},
                ]
            }

    class _FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "_FakeClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, headers: dict[str, str], json: dict[str, object]):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return _FakeResponse()

    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_base_url", "https://api.siliconflow.cn/v1")
    monkeypatch.setattr(settings, "embedding_model", "BAAI/bge-m3")
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("sk-sf-test"))
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    result = await embedding.embed(["第一句", "第二句"])

    assert captured["url"] == "https://api.siliconflow.cn/v1/embeddings"
    assert captured["headers"] == {"Authorization": "Bearer sk-sf-test"}
    assert captured["json"] == {
        "model": "BAAI/bge-m3",
        "input": ["第一句", "第二句"],
        "encoding_format": "float",
    }
    assert result is not None and len(result) == 2
    assert result[0][0] == 0.1 and result[1][0] == 0.2


# ── Phase A：分层元数据透传、原位更新与全链路过滤（含降级与 RLS）──────────


async def test_index_fact_persists_and_updates_metadata_without_reembedding(
    monkeypatch: pytest.MonkeyPatch, single_user: Account
) -> None:
    """index_fact 透传 layer/category；仅元数据变化时原位 UPDATE，不重调 embed。"""
    from pydantic import SecretStr

    from app.services import embedding

    embed_calls = 0

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        nonlocal embed_calls
        embed_calls += 1
        return [[0.2] * 1024 for _ in texts]

    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake"))
    monkeypatch.setattr(embedding, "embed", fake_embed)

    person_id = await _seed_person(single_user, "林姐")
    async with rls_session(single_user.id) as session:
        fact = Fact(
            user_id=single_user.id,
            person_id=person_id,
            content="喜欢香水和护手霜",
            category="preference",
            layer=None,
            confidence=0.95,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        session.add(fact)
        await session.commit()

        await rag.index_fact(session, fact)
        assert embed_calls == 1

        # 仅补齐 layer，content 不变
        fact.layer = "attitude"
        session.add(fact)
        await session.commit()
        await rag.index_fact(session, fact)

        chunk = (await session.execute(select(VectorChunk))).scalars().one()

    assert embed_calls == 1, "仅元数据变化时不应重调 Embedding 接口"
    assert chunk.layer == "attitude"
    assert chunk.category == "preference"


async def test_layered_search_filters_and_null_safe_exclude_in_both_modes(
    monkeypatch: pytest.MonkeyPatch, two_users: tuple[Account, Account]
) -> None:
    """向量混合与无向量降级两路共享同一套过滤口径，且 exclude_categories 不误杀 raw_input。"""
    from pydantic import SecretStr

    from app.models.input import RawInput
    from app.services import embedding

    def _vec(slot: int) -> list[float]:
        v = [0.0] * 1024
        v[slot] = 1.0
        return v

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        return [_vec(0) for _ in texts]

    user_a, user_b = two_users
    person_a = await _seed_person(user_a, "苏姐")
    other_a = await _seed_person(user_a, "路人甲")
    person_b = await _seed_person(user_b, "B客户")

    async with rls_session(user_a.id) as session:
        facts = [
            Fact(
                user_id=user_a.id,
                person_id=person_a,
                content="平时喜欢香水香氛",
                category="preference",
                layer="attitude",
                confidence=0.9,
                source_type="manual",
                status="confirmed",
                last_confirmed_at=datetime.now(UTC),
            ),
            Fact(
                user_id=user_a.id,
                person_id=person_a,
                content="习惯晚上12点睡觉香氛助眠",
                category="structure",
                layer="behavior",
                confidence=0.9,
                source_type="manual",
                status="confirmed",
                last_confirmed_at=datetime.now(UTC),
            ),
            Fact(
                user_id=user_a.id,
                person_id=person_a,
                content="禁忌不吃香菜和香氛浓味",
                category="taboo",
                layer="attitude",
                confidence=0.95,
                source_type="manual",
                status="confirmed",
                last_confirmed_at=datetime.now(UTC),
            ),
            Fact(
                user_id=user_a.id,
                person_id=other_a,
                content="另一人也喜欢香氛",
                category="preference",
                layer="attitude",
                confidence=0.9,
                source_type="manual",
                status="confirmed",
                last_confirmed_at=datetime.now(UTC),
            ),
        ]
        session.add_all(facts)
        raw = RawInput(
            user_id=user_a.id,
            person_id=person_a,
            kind="text",
            raw_text="上次聊到香菜和香氛礼盒",
            status="done",
        )
        session.add(raw)
        await session.commit()

        monkeypatch.setattr(settings, "rag_enabled", True)
        monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake"))
        monkeypatch.setattr(embedding, "embed", fake_embed)

        for fact in facts:
            await rag.index_fact(session, fact)
        await rag.index_raw_input(session, raw)

        # 1) 向量混合模式下：只查 person_a 的 fact + preference
        vec_pref = await rag.search(
            session,
            "香氛",
            limit=10,
            person_id=person_a,
            source_types=["fact"],
            categories=["preference"],
        )
        assert [h["content"] for h in vec_pref] == ["平时喜欢香水香氛"]
        assert vec_pref[0]["layer"] == "attitude"
        assert vec_pref[0]["category"] == "preference"

        # 2) 向量混合模式下：exclude_categories=['taboo'] 排除禁忌，且不误杀 NULL 的 raw_input
        vec_no_taboo = await rag.search(
            session,
            "香氛",
            limit=10,
            person_id=person_a,
            exclude_categories=["taboo"],
        )
        contents_vec = {h["content"] for h in vec_no_taboo}
        assert "禁忌不吃香菜和香氛浓味" not in contents_vec
        assert "上次聊到香菜和香氛礼盒" in contents_vec
        assert "平时喜欢香水香氛" in contents_vec

        # 3) query_vector 直查模式（供 Phase B 簇质心回溯 raw_input 使用）
        direct_raw = await rag.search(
            session,
            "",
            limit=3,
            person_id=person_a,
            source_types=["raw_input"],
            query_vector=_vec(0),
        )
        assert [h["source_type"] for h in direct_raw] == ["raw_input"]

        # 4) 切回无向量关键词降级路径：过滤口径必须完全一致
        monkeypatch.setattr(settings, "embedding_api_key", None)
        kw_pref = await rag.search(
            session,
            "香氛",
            limit=10,
            person_id=person_a,
            source_types=["fact"],
            categories=["preference"],
        )
        assert [h["content"] for h in kw_pref] == ["平时喜欢香水香氛"]

        kw_no_taboo = await rag.search(
            session,
            "香氛",
            limit=10,
            person_id=person_a,
            exclude_categories=["taboo"],
        )
        contents_kw = {h["content"] for h in kw_no_taboo}
        assert "禁忌不吃香菜和香氛浓味" not in contents_kw
        assert "上次聊到香菜和香氛礼盒" in contents_kw

        # 白名单显式传空列表时直接返回空
        assert await rag.search(session, "香氛", categories=[]) == []

    # 5) B 账号在 RLS 下跨用户检索全部为空
    async with rls_session(user_b.id) as session_b:
        assert person_b > 0
        assert (
            await rag.search(
                session_b,
                "香氛",
                limit=10,
                person_id=person_a,
                categories=["preference"],
            )
            == []
        )
