"""v1.2.1 迭代单测：冲突旧事实一键原子替换（含旧向量清理与 RLS 保护）+ 安全自检回归。"""

import httpx
from sqlalchemy import select

from app.main import app
from app.models.fact import Fact, Tag
from app.models.vector import VectorChunk
from app.services import confirm as confirm_service
from app.services import person as person_service
from app.services import rag
from scripts.security_audit import run_audit
from tests.conftest import Account, rls_session


async def test_confirm_fact_replace_conflict_clears_old_fact_and_vector(
    single_user: Account,
) -> None:
    async with rls_session(single_user.id) as session:
        p = await person_service.create_person(
            session, single_user.id, nickname="周姐", roles=["customer"]
        )
        assert p.person.id is not None
        pid = p.person.id

        old_fact = Fact(
            user_id=single_user.id,
            person_id=pid,
            content="女儿正在上高二",
            category="structure",
            layer="meta",
            confidence=0.95,
            source_type="manual",
            status="confirmed",
        )
        session.add(old_fact)
        await session.commit()
        await session.refresh(old_fact)
        assert old_fact.id is not None
        await rag.index_fact(session, old_fact)

        new_fact = Fact(
            user_id=single_user.id,
            person_id=pid,
            content="女儿正在上高三",
            category="structure",
            layer="meta",
            tag_hint="女儿高三",
            confidence=0.92,
            source_type="text",
            evidence="今年女儿升高三了",
            status="pending",
            conflicts_with_fact_id=old_fact.id,
        )
        session.add(new_fact)
        await session.commit()
        await session.refresh(new_fact)
        assert new_fact.id is not None

        res = await confirm_service.confirm_fact(
            session, new_fact.id, single_user.id, replace_conflict=True
        )
        assert res.status == "confirmed"
        assert res.cascaded["replaced_fact_id"] == old_fact.id

        await session.refresh(old_fact)
        await session.refresh(new_fact)
        assert old_fact.status == "rejected"
        assert new_fact.status == "confirmed"

        # 旧事实的向量切片必须已清理
        old_chunks = (
            await session.execute(
                select(VectorChunk).where(
                    VectorChunk.source_type == "fact",
                    VectorChunk.source_id == old_fact.id,
                )
            )
        ).scalars().all()
        assert old_chunks == []

        # 派生标签已重算为新标签
        tags = (
            await session.execute(select(Tag).where(Tag.person_id == pid))
        ).scalars().all()
        assert any(t.value == "女儿高三" for t in tags)


async def test_confirm_replace_conflict_api_and_security_audit(
    single_user: Account,
) -> None:
    async with rls_session(single_user.id) as session:
        p = await person_service.create_person(
            session, single_user.id, nickname="赵总", roles=["customer"]
        )
        assert p.person.id is not None
        pid = p.person.id

        old_f = Fact(
            user_id=single_user.id,
            person_id=pid,
            content="中秋礼盒预算500元",
            category="situation",
            confidence=0.9,
            source_type="manual",
            status="confirmed",
        )
        session.add(old_f)
        await session.commit()
        await session.refresh(old_f)

        new_f = Fact(
            user_id=single_user.id,
            person_id=pid,
            content="中秋礼盒预算800元",
            category="situation",
            confidence=0.92,
            source_type="text",
            evidence="今年预算涨到800",
            status="pending",
            conflicts_with_fact_id=old_f.id,
        )
        session.add(new_f)
        await session.commit()
        await session.refresh(new_f)
        assert new_f.id is not None

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        login = await client.post(
            "/api/auth/login",
            json={"username": single_user.username, "password": single_user.password},
        )
        assert login.status_code == 200
        csrf = client.cookies.get("csrf", "")
        r = await client.post(
            f"/api/confirmations/{new_f.id}/confirm",
            json={"replace_conflict": True},
            headers={"X-CSRF-Token": csrf},
        )
        assert r.status_code == 200
        assert r.json()["data"]["cascaded"]["replaced_fact_id"] == old_f.id

    audit_rows = await run_audit()
    assert all(passed for _, passed, _ in audit_rows), audit_rows
