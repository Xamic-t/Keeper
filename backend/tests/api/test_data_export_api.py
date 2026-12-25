"""数据导出 API 测试：单人档案导出 + 全量个人数据备份（含脱敏、公式中和与跨账号 RLS 404）。"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx

from app.models.event import Event
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.relationship import Relationship
from tests.conftest import Account, login, new_client, rls_session


async def _seed_api_person(user: Account) -> int:
    now = datetime.now(UTC)
    async with rls_session(user.id) as session:
        person = Person(
            user_id=user.id,
            nickname="周婉清",
            aliases=["周姐"],
            persona_tags=["公司老板娘"],
            platform_ids={"wechat": "wx_zhouwq_99"},
            contact={"phone": "13800138999", "id_card": "310101199103084567"},
            note="备注含微信: wx_zhouwq_99",
        )
        session.add(person)
        await session.flush()
        assert person.id is not None

        session.add(
            Relationship(
                user_id=user.id,
                person_id=person.id,
                circle="core",
                roles=["ge_jie"],
                stage="familiar",
                taboo=["忌谈年龄"],
                total_in=Decimal("2000.00"),
                total_out=Decimal("300.00"),
                last_interaction_at=now,
            )
        )
        session.add(
            Fact(
                user_id=user.id,
                person_id=person.id,
                content="周婉清常在静安区喝下午茶，电话 13800138999",
                category="preference",
                layer="behavior",
                weight=0.9,
                confidence=0.92,
                source_type="text",
                evidence="周姐说联系 13800138999",
                status="confirmed",
            )
        )
        session.add(
            Fact(
                user_id=user.id,
                person_id=person.id,
                content="=1+2",
                category="situation",
                layer="meta",
                weight=0.6,
                confidence=0.8,
                source_type="manual",
                status="confirmed",
            )
        )
        session.add(
            Ledger(
                user_id=user.id,
                person_id=person.id,
                direction="in",
                kind="order",
                amount=Decimal("2000.00"),
                occurred_at=date(2026, 12, 10),
                note="@周年礼盒",
                status="confirmed",
            )
        )
        session.add(
            Event(
                user_id=user.id,
                person_id=person.id,
                type="custom",
                title="周婉清周年茶会",
                occurs_on=date(2027, 1, 15),
                status="confirmed",
            )
        )
        raw = RawInput(
            user_id=user.id,
            person_id=person.id,
            kind="text",
            raw_text="周婉清身份证 310101199103084567，下周寄礼盒",
            status="done",
        )
        session.add(raw)
        await session.flush()
        assert raw.id is not None
        session.add(
            ChatSegment(
                user_id=user.id,
                raw_input_id=raw.id,
                person_id=person.id,
                speaker="other",
                content="下周麻烦寄到公司前台",
                said_at=now,
                seq=1,
            )
        )
        await session.commit()
        return person.id


async def test_person_export_endpoint_md_json_and_cross_user_404(
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    person_id = await _seed_api_person(user_a)

    async with new_client() as client_a, new_client() as client_b:
        # 未登录一律 401
        unauth = await client_a.get(f"/api/persons/{person_id}/export")
        assert unauth.status_code == 401

        await login(client_a, user_a)
        await login(client_b, user_b)

        # 默认导出 Markdown 附件
        md_resp = await client_a.get(f"/api/persons/{person_id}/export")
        assert md_resp.status_code == 200
        assert md_resp.headers["content-type"].startswith("text/markdown")
        assert "attachment;" in md_resp.headers["content-disposition"]
        assert "周婉清" in md_resp.text
        assert "公司老板娘" in md_resp.text
        assert "忌谈年龄" in md_resp.text
        assert "下周麻烦寄到公司前台" in md_resp.text
        assert "| '=1+2 |" in md_resp.text
        assert "| '@周年礼盒 |" in md_resp.text

        # 指定 format=json 导出 JSON 附件
        js_resp = await client_a.get(
            f"/api/persons/{person_id}/export", params={"format": "json"}
        )
        assert js_resp.status_code == 200
        assert js_resp.headers["content-type"].startswith("application/json")
        assert "attachment;" in js_resp.headers["content-disposition"]
        payload = json.loads(js_resp.text)
        assert payload["person"]["nickname"] == "周婉清"
        assert payload["person"]["persona_tags"] == ["公司老板娘"]
        assert len(payload["recent_communications"]) == 1

        # 非法 format 返回 400 VALIDATION_ERROR
        bad_fmt = await client_a.get(f"/api/persons/{person_id}/export", params={"format": "pdf"})
        assert bad_fmt.status_code == 400
        assert bad_fmt.json()["error"]["code"] == "VALIDATION_ERROR"

        # 跨用户访问必须返回 404（不是 403）
        cross = await client_b.get(f"/api/persons/{person_id}/export")
        assert cross.status_code == 404
        assert cross.json()["error"]["code"] == "NOT_FOUND"


async def test_settings_export_data_endpoint_redact_and_rls(
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    await _seed_api_person(user_a)

    async with new_client() as client_a, new_client() as client_b:
        unauth = await client_a.get("/api/settings/export-data")
        assert unauth.status_code == 401

        await login(client_a, user_a)
        await login(client_b, user_b)

        # 默认 JSON 不脱敏
        raw_resp = await client_a.get("/api/settings/export-data")
        assert raw_resp.status_code == 200
        assert raw_resp.headers["content-type"].startswith("application/json")
        assert "attachment;" in raw_resp.headers["content-disposition"]
        raw_body = json.loads(raw_resp.text)
        assert raw_body["redacted"] is False
        assert raw_body["counts"]["persons"] == 1
        assert "周婉清" in raw_resp.text
        assert "13800138999" in raw_resp.text
        assert "wx_zhouwq_99" in raw_resp.text
        assert "310101199103084567" in raw_resp.text

        # JSON 脱敏导出
        red_js = await client_a.get(
            "/api/settings/export-data", params={"format": "json", "redact": "true"}
        )
        assert red_js.status_code == 200
        assert "attachment;" in red_js.headers["content-disposition"]
        red_body = json.loads(red_js.text)
        assert red_body["redacted"] is True
        for secret in ("周婉清", "周姐", "13800138999", "wx_zhouwq_99", "310101199103084567"):
            assert secret not in red_js.text
        assert "[PHONE]" in red_js.text
        assert "[WECHAT]" in red_js.text
        assert "[ID_NUM]" in red_js.text

        # Markdown 脱敏导出 + 公式中和
        red_md = await client_a.get(
            "/api/settings/export-data", params={"format": "md", "redact": "true"}
        )
        assert red_md.status_code == 200
        assert red_md.headers["content-type"].startswith("text/markdown")
        assert "attachment;" in red_md.headers["content-disposition"]
        assert "已确定性脱敏" in red_md.text
        assert "| '=1+2 |" in red_md.text
        for secret in ("周婉清", "13800138999", "wx_zhouwq_99", "310101199103084567"):
            assert secret not in red_md.text

        # 跨用户隔离：用户 B 只能导出自己的空数据，绝不混入用户 A 的内容
        b_resp = await client_b.get("/api/settings/export-data")
        assert b_resp.status_code == 200
        b_body = json.loads(b_resp.text)
        assert b_body["counts"]["persons"] == 0
        assert "周婉清" not in b_resp.text

        # 非法 format 返回 400
        bad = await client_a.get("/api/settings/export-data", params={"format": "csv"})
        assert bad.status_code == 400
        assert bad.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_settings_export_data_does_not_leak_sensitive_fields(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    await login(client, single_user)
    resp = await client.get("/api/settings/export-data")
    assert resp.status_code == 200
    assert "password_hash" not in resp.text
    assert "token_hash" not in resp.text
