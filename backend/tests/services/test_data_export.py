"""合法个人档案导出与全量备份 service 层测试（脱离 HTTP，覆盖真库 RLS、脱敏与公式中和）。"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from app.core.errors import AppError, ErrorCode
from app.models.event import Event
from app.models.fact import Fact, Tag
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.person_tag import PersonTag
from app.models.product import Product
from app.models.profile_field import ProfileField
from app.models.relationship import Relationship
from app.models.todo import Todo
from app.models.todo_template import TodoTemplate
from app.services import data_export
from tests.conftest import Account, rls_session


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("=SUM(A1:A2)", "'=SUM(A1:A2)"),
        ("+1+1", "'+1+1"),
        ("-cmd|' /C calc'!A0", "'-cmd|' /C calc'!A0"),
        ("@SUM(1,2)", "'@SUM(1,2)"),
        ("\t=1+1", "'\t=1+1"),
        ("\r=1+1", "'\r=1+1"),
        ("   =HYPERLINK(\"http://x\")", "'   =HYPERLINK(\"http://x\")"),
        ("普通文本", "普通文本"),
        (None, ""),
    ],
)
def test_neutralize_csv_cell_blocks_formula_prefixes(raw: str | None, expected: str) -> None:
    assert data_export.neutralize_csv_cell(raw) == expected


def test_render_csv_table_neutralizes_headers_and_cells() -> None:
    csv_text = data_export.render_csv_table(
        headers=["name", "=bad_col"],
        rows=[
            ["=cmd", "+13800138000"],
            ["@alice", "\t-danger"],
            ["正常值", None],
        ],
    )
    lines = csv_text.strip().splitlines()
    assert lines[0] == "name,'=bad_col"
    assert lines[1] == "'=cmd,'+13800138000"
    assert lines[2] == "'@alice,'\t-danger"
    assert lines[3] == "正常值,"


def test_build_content_disposition_is_latin1_safe() -> None:
    header = data_export.build_content_disposition(
        "keeper-person-7.md",
        "keeper-王姐/导出-7.md",
    )
    header.encode("latin-1")
    assert header.startswith('attachment; filename="keeper-person-7.md"')
    assert "filename*=UTF-8''" in header


async def _seed_rich_person(user: Account) -> int:
    now = datetime.now(UTC)
    async with rls_session(user.id) as session:
        person = Person(
            user_id=user.id,
            nickname="林明远",
            aliases=["林总", "老林"],
            persona_tags=["企业老板", "茶友"],
            platform_ids={"wechat": "wx_linmingyuan_88"},
            contact={"phone": "13912345678", "id_card": "11010119880520123X"},
            note="喜欢武夷岩茶，联系微信: wx_linmingyuan_88",
            summary="林明远偏爱大红袍，忌讳迟到。",
        )
        session.add(person)
        await session.flush()
        assert person.id is not None

        rel = Relationship(
            user_id=user.id,
            person_id=person.id,
            circle="core",
            roles=["customer", "decision_maker"],
            stage="core",
            stage_source="manual",
            birthday_type="solar",
            birthday_solar=date(1988, 5, 20),
            gift_budget_min=Decimal("500.00"),
            gift_budget_max=Decimal("1200.00"),
            taboo=["不吃海鲜"],
            total_in=Decimal("8800.00"),
            total_out=Decimal("600.00"),
            last_interaction_at=now,
        )
        session.add(rel)

        session.add_all(
            [
                PersonTag(
                    user_id=user.id,
                    person_id=person.id,
                    label="科技公司创始人",
                    category="career",
                    is_pinned=True,
                ),
                Tag(
                    user_id=user.id,
                    person_id=person.id,
                    key="preference",
                    value="武夷岩茶",
                ),
                Fact(
                    user_id=user.id,
                    person_id=person.id,
                    content="林明远在杭州滨江创业",
                    category="structure",
                    layer="meta",
                    weight=0.95,
                    confidence=0.95,
                    source_type="manual",
                    evidence="名片写着杭州滨江",
                    status="confirmed",
                ),
                Fact(
                    user_id=user.id,
                    person_id=person.id,
                    content="每周五下午约茶，手机号 13912345678",
                    category="preference",
                    layer="behavior",
                    weight=0.9,
                    confidence=0.9,
                    source_type="text",
                    evidence="老林说周五联系 13912345678",
                    status="confirmed",
                ),
                Fact(
                    user_id=user.id,
                    person_id=person.id,
                    content="非常看重准时守信",
                    category="permanent",
                    layer="attitude",
                    weight=0.88,
                    confidence=0.9,
                    source_type="text",
                    evidence="谈合作最烦放鸽子",
                    status="confirmed",
                ),
                Fact(
                    user_id=user.id,
                    person_id=person.id,
                    content="千万别送酒",
                    category="taboo",
                    layer="attitude",
                    weight=1.0,
                    confidence=0.98,
                    source_type="text",
                    evidence="林总酒精过敏",
                    status="confirmed",
                ),
                Fact(
                    user_id=user.id,
                    person_id=person.id,
                    content="=HYPERLINK(\"http://evil.example\")",
                    category="situation",
                    layer=None,
                    weight=0.5,
                    confidence=0.8,
                    source_type="manual",
                    status="confirmed",
                ),
                Fact(
                    user_id=user.id,
                    person_id=person.id,
                    content="已撤销的错误记忆",
                    category="mood",
                    layer="attitude",
                    weight=0.5,
                    confidence=0.5,
                    source_type="manual",
                    status="revoked",
                ),
            ]
        )

        session.add(
            Ledger(
                user_id=user.id,
                person_id=person.id,
                direction="in",
                kind="order",
                amount=Decimal("8800.00"),
                occurred_at=date(2026, 12, 1),
                note="+中秋定制茶礼",
                status="confirmed",
            )
        )
        session.add(
            Event(
                user_id=user.id,
                person_id=person.id,
                type="birthday",
                title="林明远生日",
                occurs_on=date(2027, 5, 20),
                rrule="FREQ=YEARLY",
                status="confirmed",
            )
        )
        session.add(
            Todo(
                user_id=user.id,
                person_id=person.id,
                title="下周给林总寄新茶样",
                detail="不要放酒类赠品",
                source="manual",
                due_date=date(2026, 12, 30),
                status="open",
            )
        )
        raw = RawInput(
            user_id=user.id,
            person_id=person.id,
            kind="text",
            file_path="/var/secret/uploads/never-leak.png",
            raw_text="林明远：周五下午老地方喝茶，身份证 11010119880520123X",
            status="done",
            source_channel="web",
        )
        session.add(raw)
        await session.flush()
        assert raw.id is not None

        session.add_all(
            [
                ChatSegment(
                    user_id=user.id,
                    raw_input_id=raw.id,
                    person_id=person.id,
                    speaker="other",
                    content="周五下午三点老地方见，微信号: wx_linmingyuan_88",
                    said_at=now,
                    seq=1,
                ),
                ChatSegment(
                    user_id=user.id,
                    raw_input_id=raw.id,
                    person_id=person.id,
                    speaker="me",
                    content="好的林总，我带两泡大红袍",
                    said_at=now,
                    seq=2,
                ),
            ]
        )

        session.add(
            TodoTemplate(
                user_id=user.id,
                title="每日复盘核心客户",
                detail="检查林明远等核心联系人跟进",
                position=1,
            )
        )
        session.add(
            Product(
                user_id=user.id,
                name="老枞水仙礼盒",
                category="乌龙茶",
                price_min=Decimal("480.00"),
                price_max=Decimal("680.00"),
                selling_points="适合企业老板送礼",
                status="active",
            )
        )
        session.add(
            ProfileField(
                user_id=user.id,
                key="tea_flavor",
                label="茶饮口味",
                type="text",
                layer="attitude",
            )
        )
        await session.commit()
        return person.id


async def test_export_person_dossier_json_and_md(single_user: Account) -> None:
    person_id = await _seed_rich_person(single_user)

    async with rls_session(single_user.id) as session:
        js_bundle = await data_export.export_person_dossier(session, person_id, fmt="json")
        md_bundle = await data_export.export_person_dossier(session, person_id, fmt="md")

    assert js_bundle.media_type.startswith("application/json")
    assert "attachment;" in js_bundle.content_disposition
    data = json.loads(js_bundle.content)
    assert data["person"]["nickname"] == "林明远"
    assert data["person"]["persona_tags"] == ["企业老板", "茶友"]
    assert len(data["layered_facts"]["meta"]) == 1
    assert len(data["layered_facts"]["behavior"]) == 1
    assert len(data["layered_facts"]["attitude"]) == 2
    assert len(data["layered_facts"]["unclassified"]) == 1
    assert all(f["content"] != "已撤销的错误记忆" for f in data["facts"])
    taboo_texts = [item["content"] for item in data["taboos"]]
    assert "不吃海鲜" in taboo_texts
    assert "千万别送酒" in taboo_texts
    assert data["ledger"]["summary"]["count"] == 1
    assert data["ledger"]["items"][0]["amount"] == "8800.00"
    assert len(data["events"]) == 1
    assert len(data["recent_communications"]) == 1
    assert "大红袍" in data["recent_communications"][0]["summary"]
    assert "/var/secret/uploads" not in js_bundle.content

    assert md_bundle.media_type.startswith("text/markdown")
    assert "# 林明远 · 私域记忆档案" in md_bundle.content
    assert "企业老板、茶友" in md_bundle.content
    assert "## 禁忌与红线" in md_bundle.content
    assert "不吃海鲜" in md_bundle.content
    assert "千万别送酒" in md_bundle.content
    assert "## 分层活跃事实" in md_bundle.content
    assert "### 元数据层 (meta)" in md_bundle.content
    assert "### 行为层 (behavior)" in md_bundle.content
    assert "### 态度层 (attitude)" in md_bundle.content
    assert "## 近期沟通摘要" in md_bundle.content
    # Markdown 表格中公式注入字符已被前缀单引号中和
    assert "| '=HYPERLINK(\"http://evil.example\") |" in md_bundle.content
    assert "| '+中秋定制茶礼 |" in md_bundle.content


async def test_export_person_dossier_missing_and_cross_user_rls(
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    person_id = await _seed_rich_person(user_a)

    async with rls_session(user_b.id) as session_b:
        with pytest.raises(AppError) as exc:
            await data_export.export_person_dossier(session_b, person_id, fmt="md")
        assert exc.value.code == ErrorCode.NOT_FOUND
        assert exc.value.status_code == 404

    async with rls_session(user_a.id) as session_a:
        with pytest.raises(AppError) as bad_fmt:
            await data_export.export_person_dossier(session_a, person_id, fmt="xml")
        assert bad_fmt.value.code == ErrorCode.VALIDATION_ERROR
        assert bad_fmt.value.status_code == 400


async def test_export_user_backup_redact_and_rls_isolation(
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    await _seed_rich_person(user_a)

    async with rls_session(user_a.id) as session_a:
        raw_json = await data_export.export_user_backup(session_a, fmt="json", redact=False)
        red_json = await data_export.export_user_backup(session_a, fmt="json", redact=True)
        red_md = await data_export.export_user_backup(session_a, fmt="md", redact=True)

    raw_data = json.loads(raw_json.content)
    assert raw_data["redacted"] is False
    assert raw_data["counts"]["persons"] == 1
    assert raw_data["counts"]["products"] == 1
    assert raw_data["counts"]["todo_templates"] == 1
    assert raw_data["counts"]["profile_fields"] == 1
    assert "林明远" in raw_json.content
    assert "13912345678" in raw_json.content
    assert "wx_linmingyuan_88" in raw_json.content
    assert "11010119880520123X" in raw_json.content
    assert "/var/secret/uploads" not in raw_json.content

    red_data = json.loads(red_json.content)
    assert red_data["redacted"] is True
    assert red_data["redaction_summary"].get("person", 0) >= 1
    assert red_data["redaction_summary"].get("phone", 0) >= 1
    assert red_data["redaction_summary"].get("wechat", 0) >= 1
    assert red_data["redaction_summary"].get("id_num", 0) >= 1

    forbidden_tokens = (
        "林明远",
        "林总",
        "老林",
        "13912345678",
        "wx_linmingyuan_88",
        "11010119880520123X",
    )
    for forbidden in forbidden_tokens:
        assert forbidden not in red_json.content
        assert forbidden not in red_md.content

    assert "[PERSON_1]" in red_json.content
    assert "[PHONE]" in red_json.content
    assert "[WECHAT]" in red_json.content
    assert "[ID_NUM]" in red_json.content
    assert "已确定性脱敏" in red_md.content

    # 用户 B 备份绝不含用户 A 的任何记录
    async with rls_session(user_b.id) as session_b:
        b_backup = await data_export.export_user_backup(session_b, fmt="json", redact=False)
    b_data = json.loads(b_backup.content)
    assert b_data["counts"]["persons"] == 0
    assert b_data["persons"] == []
    assert "林明远" not in b_backup.content


def test_backup_redaction_masks_sensitive_lists_nested_dicts_and_tags() -> None:
    """P1-2 回归：redact=True 脱敏敏感列表/嵌套字典与 persona_tags/product.name/pref.label。"""
    sample_backup = {
        "persons": [
            {
                "id": 1,
                "nickname": "林明远",
                "aliases": ["林总"],
                "persona_tags": ["林明远核心圈", "老茶客"],
                "platform_ids": {"wechat": ["wx_alice_01", "wx_alice_02"]},
                "contact": {
                    "phone": ["13800138000", "13900139000"],
                    "extras": [
                        {
                            "wechat": "wx_nested_secret",
                            "email": ["alice@example.com"],
                            "address": "上海市静安区南京西路88号",
                            "note": "联系林总本人",
                        }
                    ],
                },
                "profile": {
                    "id_card": ["11010119880520123X"],
                    "nested_list": [[{"wechat": ["wx_deep_01"]}]],
                },
                "note": "",
                "summary": "",
                "relationship": {"taboo": []},
                "person_tags": [],
                "derived_tags": [],
            }
        ],
        "facts": [],
        "ledger": [],
        "events": [],
        "todos": [],
        "todo_templates": [],
        "products": [
            {
                "id": 1,
                "name": "林明远定制大红袍",
                "selling_points": "送林总专用",
                "target_audience": "高端客户",
            }
        ],
        "inferred_preferences": [
            {
                "id": 1,
                "label": "林明远偏爱老白茶",
                "reason": "林总常提",
                "cluster_summary": "白茶",
            }
        ],
        "raw_inputs": [],
        "chat_segments": [],
    }

    redacted = data_export._apply_backup_redaction(sample_backup)
    serialized = json.dumps(redacted, ensure_ascii=False)

    for leaked in (
        "wx_alice_01",
        "wx_alice_02",
        "13800138000",
        "13900139000",
        "wx_nested_secret",
        "alice@example.com",
        "上海市静安区南京西路88号",
        "11010119880520123X",
        "wx_deep_01",
        "林明远",
        "林总",
    ):
        assert leaked not in serialized, f"PII leaked in redacted backup: {leaked}"

    p0 = redacted["persons"][0]
    assert p0["platform_ids"]["wechat"] == ["[WECHAT]", "[WECHAT]"]
    assert p0["contact"]["phone"] == ["[PHONE]", "[PHONE]"]
    assert p0["contact"]["extras"][0]["wechat"] == "[WECHAT]"
    assert p0["contact"]["extras"][0]["email"] == ["[EMAIL]"]
    assert p0["contact"]["extras"][0]["address"] == "[ADDRESS]"
    assert p0["profile"]["id_card"] == ["[ID_NUM]"]
    assert p0["profile"]["nested_list"][0][0]["wechat"] == ["[WECHAT]"]
    assert "[PERSON_1]" in p0["persona_tags"][0]
    assert "[PERSON_1]" in redacted["products"][0]["name"]
    assert "[PERSON_1]" in redacted["inferred_preferences"][0]["label"]
