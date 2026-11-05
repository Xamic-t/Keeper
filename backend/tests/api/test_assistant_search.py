"""`/api/assistant/search`：Harness 的检索工具接口。

三条要守住：
  ① 没有用户级令牌不给查（和别的助理接口同一套认证）
  ② 只返回令牌对应那个人的切片
  ③ `semantic` 字段如实反映"这次是语义还是关键词"——模型据此决定
     能不能断言"你没提过"

**2026-11-06 迁移（docs/40 H1）**：不再改 `settings.assistant_token` /
`assistant_username`，用 `assistant_token.issue(user.id)` 现场签用户级令牌。
"""

from collections.abc import Iterator

import httpx
import pytest

from app.config import settings
from app.models.person import Person
from app.services import assistant_token, rag
from tests.conftest import Account, rls_session


@pytest.fixture
def assistant_as(single_user: Account) -> Iterator[Account]:
    yield single_user


@pytest.fixture(autouse=True)
def _no_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "dashscope_api_key", None)


def _headers(user_id: int) -> dict[str, str]:
    return {"X-Assistant-Token": assistant_token.issue(user_id)}


async def _seed(
    user: Account, content: str, nickname: str = "王姐", source_id: int = 1
) -> None:
    async with rls_session(user.id) as session:
        person = Person(user_id=user.id, nickname=nickname)
        session.add(person)
        await session.flush()
        await rag.index_source(
            session,
            user_id=user.id,
            source_type="raw_input",
            source_id=source_id,
            content=content,
            person_id=person.id,
            scope="knowledge",
        )


async def test_search_requires_token(client: httpx.AsyncClient, assistant_as: Account) -> None:
    response = await client.get("/api/assistant/search", params={"q": "预算"})
    assert response.status_code == 401


async def test_search_returns_hits(client: httpx.AsyncClient, assistant_as: Account) -> None:
    await _seed(assistant_as, "王姐说这个月预算紧，先不要推新品。")

    response = await client.get(
        "/api/assistant/search", params={"q": "预算"}, headers=_headers(assistant_as.id)
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["query"] == "预算"
    assert data["semantic"] is False, "没配向量模型，要如实说这次是关键词匹配"
    assert len(data["items"]) == 1
    assert "预算" in data["items"][0]["content"]
    assert data["items"][0]["source_type"] == "raw_input"


async def test_search_matches_any_term(client: httpx.AsyncClient, assistant_as: Account) -> None:
    """多词查询是 OR：契约写「任意一个词命中」，不是 AND（docs/40 M1）。

    两条切片各含一个词，AND 会一条都召回不了，所以这条断言能证伪。
    """
    # 两份来源必须给不同 source_id：index_source 会先删同一来源的旧切片
    await _seed(assistant_as, "王姐说这个月预算紧", "甲", source_id=1)
    await _seed(assistant_as, "她女儿下个月过生日", "乙", source_id=2)

    response = await client.get(
        "/api/assistant/search",
        params={"q": "预算 生日"},
        headers=_headers(assistant_as.id),
    )

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    contents = " ".join(item["content"] for item in items)
    assert "预算" in contents and "生日" in contents, f"OR 检索应召回两个词：{items!r}"


async def test_search_respects_rls(
    client: httpx.AsyncClient, two_users: tuple[Account, Account]
) -> None:
    """别人的材料查不到——即使关键词一模一样。"""
    owner, other = two_users
    await _seed(other, "另一个人的预算也很紧")

    response = await client.get(
        "/api/assistant/search", params={"q": "预算"}, headers=_headers(owner.id)
    )

    assert response.status_code == 200
    assert response.json()["data"]["items"] == []


async def test_search_rejects_empty_query(client: httpx.AsyncClient, assistant_as: Account) -> None:
    response = await client.get(
        "/api/assistant/search", params={"q": ""}, headers=_headers(assistant_as.id)
    )
    assert response.status_code == 400
