"""2026-12-07 代码评审（docs/45）里今晚直接修掉的那几条，用测试把行为钉住。

对应关系（编号来自 docs/45）：
  · R1-44  改事实内容后不重新索引、综述也不标 stale → 改完必须重算
  · R1-45  删事实不删检索切片 → 已删的事实仍会被 RAG 当依据
  · R1-16  批量确认某条失败后不 rollback → 半成品被下一条 commit 顺带提交
  · R1-48  storage.read_file 吞掉所有 OSError → 读不出的截图被静默标成 done
  · R1-29  综述 prompt 链式 replace → 昵称里含 {taboo} 会被二次替换
"""

import shutil
from pathlib import Path
from tempfile import mkdtemp
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models.fact import Fact
from app.models.person import Person
from app.models.vector import VectorChunk
from app.services import confirm as confirm_service
from app.services import facts as facts_service
from app.services import profile as profile_service
from app.services import rag, storage
from app.services.person import create_person
from tests.conftest import Account, rls_session


async def _confirmed_fact(user: Account, content: str) -> tuple[int, int]:
    """建一个人 + 一条已确认的事实，返回 (person_id, fact_id)。"""
    async with rls_session(user.id) as session:
        summary = await create_person(session, user.id, nickname="王姐", roles=["ge_jie"])
        person_id = summary.person.id or 0
        fact = Fact(
            user_id=user.id,
            person_id=person_id,
            category="preference",
            content=content,
            confidence=0.9,
            status="confirmed",
            source_type="manual",
            weight=0.8,
        )
        session.add(fact)
        await session.commit()
        await rag.index_fact(session, fact)
        return person_id, fact.id or 0


async def test_delete_fact_also_drops_its_chunks(single_user: Account) -> None:
    """删事实必须连检索切片一起删：切片是按 (source_type, source_id) 多态引用的，
    没有外键，不同步删的话已删的事实仍会被 RAG 检索出来当依据（R1-45）。"""
    _person_id, fact_id = await _confirmed_fact(single_user, "王姐喜欢白茶")

    async with rls_session(single_user.id) as session:
        before = list((await session.execute(select(VectorChunk))).scalars().all())
        assert len(before) == 1

        await facts_service.delete_fact(session, fact_id)

        after = list((await session.execute(select(VectorChunk))).scalars().all())

    assert after == [], "事实删了，检索切片不该留着"


async def test_update_fact_content_reindexes_and_marks_stale(single_user: Account) -> None:
    """改内容后要重新索引并把综述标 stale，否则 RAG 继续拿旧内容当依据（R1-44）。"""
    person_id, fact_id = await _confirmed_fact(single_user, "王姐喜欢白茶")

    async with rls_session(single_user.id) as session:
        person = await session.get(Person, person_id)
        assert person is not None
        person.summary_stale = False
        session.add(person)
        await session.commit()

        await facts_service.update_fact(
            session, fact_id, content="王姐改喝岩茶了", category=None, weight=None
        )

        chunks = list((await session.execute(select(VectorChunk))).scalars().all())
        refreshed = await session.get(Person, person_id)

    assert len(chunks) == 1, "重新索引是替换旧切片，不是越索引越多"
    assert "岩茶" in chunks[0].content
    assert refreshed is not None
    assert refreshed.summary_stale is True, "内容变了，综述必须标 stale 等重算"


async def test_batch_confirm_rolls_back_the_failed_one(single_user: Account) -> None:
    """批量确认里某条失败后必须 rollback：否则 session 里已 add 的「已确认」半成品
    会被下一条的 commit 顺带提交（R1-16）。"""
    _person_id, good_id = await _confirmed_fact(single_user, "王姐喜欢白茶")

    async with rls_session(single_user.id) as session:
        # 把这条改成 pending，让它可以被确认
        fact = await session.get(Fact, good_id)
        assert fact is not None
        fact.status = "pending"
        session.add(fact)
        await session.commit()

        # 第二条 id 不存在 → confirm_fact 抛 NOT_FOUND
        result = await confirm_service.batch_confirm(session, [good_id, 999_999], single_user.id)

        rows = list((await session.execute(select(Fact))).scalars().all())

    assert result.confirmed == 1
    assert result.skipped == 1
    assert result.skipped_ids == [999_999]
    assert [row.status for row in rows] == ["confirmed"]


def test_read_file_only_swallows_missing_file() -> None:
    """只有「文件不存在」才返回 None；目录、权限问题要往上抛（R1-48）。

    吞掉的话上层会当成"没有图"，模型对着空材料返回空结果，材料被静默标成 done。
    """
    # 不用 tmp_path：这台机器的沙箱 shim 会让 pytest 的临时目录撞 FileExistsError
    root = Path(mkdtemp(prefix="keeper-storage-"))
    try:
        assert storage.read_file(str(root / "nope.png")) is None

        a_directory = root / "folder"
        a_directory.mkdir()
        with pytest.raises(OSError):
            storage.read_file(str(a_directory))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_render_prompt_does_not_re_replace_placeholders() -> None:
    """昵称是用户可控内容：里面含 {taboo} 时不能被当成占位符再替换一次（R1-29）。"""
    # _render_prompt 只读这几个属性，用 SimpleNamespace 造对象，不碰数据库
    person = SimpleNamespace(nickname="{taboo}", aliases=[])
    relationship = SimpleNamespace(
        stage="new", roles=["ge_jie"], birthday_solar=None, taboo=["别提她前任"]
    )

    rendered = profile_service._render_prompt(person, relationship, [])

    assert "{taboo}" in rendered, "昵称里的字面 {taboo} 必须原样保留"
    assert "别提她前任" in rendered, "真正的 {taboo} 占位符仍然要填上"


async def test_update_relationship_explicit_null_clears_birthday(single_user: Account) -> None:
    """显式传 null 必须真的清空：原来 `value is not None` 会把 null 静默丢掉，
    前端清空生日后点保存是假成功（R4-01）。"""
    from datetime import date

    from app.services.person import update_relationship

    async with rls_session(single_user.id) as session:
        summary = await create_person(session, single_user.id, nickname="王姐", roles=["ge_jie"])
        person_id = summary.person.id or 0

        filled = await update_relationship(
            session,
            person_id,
            {"birthday_type": "solar", "birthday_solar": date(1990, 3, 5)},
        )
        assert filled.birthday_solar == date(1990, 3, 5)

        cleared = await update_relationship(
            session,
            person_id,
            {"birthday_type": None, "birthday_solar": None, "birthday_lunar": None},
        )

    assert cleared.birthday_solar is None
    assert cleared.birthday_type is None
