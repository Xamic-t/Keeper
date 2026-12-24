"""v1.1.0 Phase 1 后端核心纯单测（零 DB 依赖，覆盖迁移 0033 / 模块 1 / 模块 2 / 模块 4）。"""

import ast
from datetime import date
from pathlib import Path

from app.models.event import Event
from app.models.fact import Fact
from app.models.ledger import Ledger
from app.models.log import ExtractionLog
from app.models.person import Person
from app.services import assistant_stream, chat_intent, confirm, conversation, extract, harness
from app.services import general_knowledge as kb
from app.services import person as person_service

ROOT = Path(__file__).resolve().parents[2]


# ── 0. 模型与迁移 0033 静态契约校验 ────────────────────────────────


def test_models_include_v110_columns() -> None:
    assert "persona_tags" in Person.model_fields
    assert "extraction_log_id" in Fact.model_fields
    assert "scene_role" in Fact.model_fields
    assert "ends_at" in Fact.model_fields
    assert "extraction_log_id" in Event.model_fields
    assert "extraction_log_id" in Ledger.model_fields


def test_migration_0033_contract() -> None:
    mig_files = list((ROOT / "alembic" / "versions").glob("0033_*.py"))
    assert len(mig_files) == 1
    src = mig_files[0].read_text(encoding="utf-8")
    ast.parse(src)

    assert 'revision: str = "0033"' in src
    assert 'down_revision: str | None = "0032"' in src
    for token in (
        "persona_tags",
        "jsonb_path_ops",
        "extraction_log_id",
        "scene_role",
        "ends_at",
        "revoked",
        "perception_states",
        "ENABLE ROW LEVEL SECURITY",
        "FORCE ROW LEVEL SECURITY",
        "WITH CHECK",
        "keeper_app",
        "def downgrade()",
    ):
        assert token in src, f"0033 migration missing {token}"


# ── 1. 模块 2：人物身份/人群小标签（persona_tags） ──────────────────


def test_persona_tags_presets_and_normalization() -> None:
    for required in ("公司老板娘", "企业老板", "公务员", "医生", "教师", "宝妈", "长辈", "投资人"):
        assert required in person_service.PERSONA_TAG_PRESETS

    cleaned = person_service.normalize_persona_tags(
        ["  公司老板娘 ", "", "   ", "宝妈", "公司老板娘", "超长标签文字" * 5]
    )
    assert cleaned[0] == "公司老板娘"
    assert cleaned[1] == "宝妈"
    assert len(cleaned) == 3
    assert len(cleaned[2]) <= person_service.MAX_PERSONA_TAG_LENGTH

    # 数量上限
    many = [f"身份{i}" for i in range(30)]
    assert len(person_service.normalize_persona_tags(many)) == person_service.MAX_PERSONA_TAGS


def test_persona_tags_merge_tracks_only_newly_added() -> None:
    merged, added = person_service.merge_persona_tags(
        ["宝妈", "企业老板"], ["宝妈", "公司老板娘", "教师", "教师"]
    )
    assert merged == ["宝妈", "企业老板", "公司老板娘", "教师"]
    assert added == ["公司老板娘", "教师"]


# ── 2. 模块 1：v8 抽取字段 + 脱敏 user_edits 审计回写 ───────────────


def test_extract_prompt_uses_v8_and_parses_new_fields() -> None:
    assert extract.PROMPT_VERSION == "v8"
    prompt = extract.build_prompt([{"id": 1, "nickname": "王姐", "aliases": []}], "screenshot")
    assert "persona_tags" in prompt
    assert "scene_role" in prompt
    assert "ends_at" in prompt

    raw = {
        "person_id": 1,
        "is_chat": True,
        "persona_tags": [" 公司老板娘 ", "医生", "医生", "", "标签3", "标签4", "标签5"],
        "segments": [{"speaker": "other", "content": "下周三考完试再聊"}],
        "facts": [
            {
                "content": "王姐孩子下周三高考结束",
                "category": "situation",
                "layer": "behavior",
                "scene_role": "busy_hold",
                "ends_at": "2026-06-09",
                "confidence": 0.9,
                "evidence": "下周三考完试再聊",
            },
            {
                "content": "王姐最近状态不错",
                "category": "mood",
                "scene_role": "invalid_role",
                "ends_at": "not-a-date",
                "confidence": 0.7,
                "evidence": "最近状态不错",
            },
        ],
        "events": [],
        "ledgers": [],
    }
    res = extract.parse_result(raw, [{"id": 1, "nickname": "王姐", "aliases": []}])
    assert res.persona_tags == ["公司老板娘", "医生", "标签3", "标签4"]
    assert len(res.facts) == 2
    assert res.facts[0].scene_role == "busy_hold"
    assert res.facts[0].ends_at == date(2026, 6, 9)
    assert res.facts[1].scene_role is None
    assert res.facts[1].ends_at is None


def test_append_user_edit_event_records_and_redacts_privacy() -> None:
    log_row = ExtractionLog(user_id=1, raw_input_id=10, prompt_version="v8")

    # 1. 行内编辑：应记录 diff，且严禁落 evidence / content / nickname
    confirm.append_user_edit_event(
        log_row,
        "edit",
        entity_type="fact",
        entity_id=101,
        before={
            "status": "confirmed",
            "category": "preference",
            "layer": "attitude",
            "evidence": "王姐原话不许进user_edits",
            "nickname": "王姐",
        },
        after={
            "status": "confirmed",
            "category": "situation",
            "layer": "behavior",
            "changed_fields": ["category", "layer"],
            "content": "隐私内容不许进user_edits",
        },
        category="situation",
    )
    assert log_row.user_action == "edit"
    edits = log_row.user_edits
    assert edits is not None
    assert edits["counts"] == {"edit": 1}
    assert edits["category_diffs"] == [{"from": "preference", "to": "situation"}]
    assert edits["layer_diffs"] == [{"from": "attitude", "to": "behavior"}]
    serialized = str(edits)
    assert "原话不许进" not in serialized
    assert "隐私内容不许进" not in serialized
    assert "王姐" not in serialized

    # 2. 整批撤销
    confirm.append_user_edit_event(
        log_row,
        "revoke",
        entity_type="batch",
        entity_id=55,
        before={"facts_count": 2, "events_count": 1, "ledgers_count": 0},
        after={
            "status": "revoked",
            "facts_count": 2,
            "events_count": 1,
            "ledgers_count": 0,
            "persona_tags_removed": 1,
        },
        count_delta=4,
    )
    assert log_row.user_action == "revoke"
    assert log_row.user_edits["counts"]["revoke"] == 4
    assert len(log_row.user_edits["revoked_batches"]) == 1
    assert len(log_row.user_edits["events"]) == 2


# ── 3. 模块 4：通用知识库 Tool + 自然聊天路由 + Prompt v3/v4 ────────


def test_general_knowledge_offline_search() -> None:
    cats = kb.list_categories()
    assert len(cats) == 5

    tea_res = kb.search_knowledge("白茶怎么泡", category="tea_wine")
    assert tea_res["total"] >= 1
    assert tea_res["items"][0]["code"] == "tea_white_tea"

    gift_res = kb.search_knowledge("中秋给长辈送礼注意什么礼仪")
    assert gift_res["total"] >= 1
    top_codes = {item["code"] for item in gift_res["items"][:3]}
    assert top_codes & {"gift_elders", "festival_mid_autumn"}

    comm_res = kb.search_knowledge("怎么委婉催尾款")
    assert comm_res["items"][0]["code"] == "comm_payment_reminder"

    cat_taboo = kb.search_knowledge("养猫家庭能送香薰吗")
    assert cat_taboo["items"][0]["code"] == "taboo_diet_and_pets"

    empty_res = kb.search_knowledge("", limit=3)
    assert len(empty_res["items"]) == 3


def test_chat_intent_and_natural_prompts() -> None:
    assert chat_intent.classify_chat_intent("你好").intent == "general_chat"
    assert chat_intent.classify_chat_intent("今天好累").intent == "general_chat"
    assert chat_intent.classify_chat_intent("白茶怎么泡").intent == "general_chat"
    assert chat_intent.classify_chat_intent("送礼礼仪有哪些禁忌").intent == "general_chat"
    assert chat_intent.classify_chat_intent("怎么委婉催尾款").intent == "general_chat"

    # 业务主链路意图保持准确
    assert (
        chat_intent.classify_chat_intent("中秋适合给王姐推荐什么产品？").intent
        == "recommend_product"
    )
    assert chat_intent.classify_chat_intent("店里有哪些无糖甜点？").intent == "query"

    assert assistant_stream.PROMPT_VERSION == "v3"
    task = assistant_stream.build_task(
        "白茶怎么泡",
        "",
        intent_hint=assistant_stream._INTENT_HINTS["general_chat"],
    )
    assert "keeper_general_knowledge" in task
    assert "私域客户档案工具" in task
    assert "通用知识库工具" in task

    assert conversation.PROMPT_VERSION == "v4"
    native_prompt = conversation.render_prompt({"通用知识参考": [{"title": "白茶"}]})
    assert "通用知识参考" in native_prompt
    assert "严禁在闲聊或通用咨询时强求用户绑定联系人" in native_prompt

    assert harness.TOOL_LABELS["keeper_general_knowledge"] == "查通用礼仪知识"
    assert harness._summary("keeper_general_knowledge", '{"items":[{},{}]}') == "参考 2 条通用知识"
