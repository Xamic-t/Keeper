"""Harness 适配层：可用性判断、工具结果翻译、失败语义。

不起真的 dsh 进程（那是 e2e/人工的事），这里钉的是**我们这层**：
  · 没装/没开时 available() 要老实返回 False，让上层降级而不是报错
  · 工具返回的 JSON 要翻成人话（别把内部字段漏到界面上）
  · 不可用时抛 HarnessError，上层据此回退内置对话
"""

import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from tempfile import mkdtemp

import pytest

from app.config import settings
from app.services import harness


@pytest.fixture
def workspace() -> Iterator[Path]:
    """自己的临时目录。`tmp_path` 在这台机器上会撞沙箱 shim（EEXIST）。"""
    root = Path(mkdtemp(prefix="keeper-harness-"))
    yield root
    shutil.rmtree(root, ignore_errors=True)


def test_available_false_when_dir_missing(monkeypatch: pytest.MonkeyPatch, workspace: Path) -> None:
    monkeypatch.setattr(settings, "harness_dir", str(workspace / "nope"))
    assert harness.available() is False


def test_available_false_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "harness_enabled", False)
    assert harness.available() is False


def test_available_true_when_binary_and_patch_exist(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    (workspace / "node_modules" / ".bin").mkdir(parents=True)
    binary = workspace / "node_modules" / ".bin" / "dsh"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    (workspace / "cordis.patch.yml").write_text("- insert: []\n", encoding="utf-8")
    monkeypatch.setattr(settings, "harness_dir", str(workspace))
    monkeypatch.setattr(settings, "harness_enabled", True)
    assert harness.available() is True


def test_summary_translates_find_person() -> None:
    raw = json.dumps({"total": 2, "items": [{"nickname": "王姐"}, {"nickname": "小雨"}]})
    assert harness._summary("keeper_find_person", raw) == "找到 2 人：王姐、小雨"


def test_summary_translates_facts() -> None:
    raw = json.dumps({"nickname": "王姐", "items": [{"content": "a"}, {"content": "b"}]})
    assert harness._summary("keeper_facts", raw) == "王姐 的 2 条事实"


def test_summary_translates_today() -> None:
    raw = json.dumps({"tasks": [{}, {}, {}]})
    assert harness._summary("keeper_today", raw) == "今天 3 件事"


def test_summary_falls_back_to_truncated_text() -> None:
    """未知工具或非 JSON：截断原文，但绝不整段塞进气泡。"""
    text = harness._summary("keeper_unknown", "x" * 200)
    assert len(text) <= 81
    assert text.endswith("…")


def test_summary_handles_none() -> None:
    assert harness._summary("keeper_facts", None) == "None"


async def test_stream_turn_raises_when_unavailable(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    monkeypatch.setattr(settings, "harness_dir", str(workspace))
    monkeypatch.setattr(settings, "harness_enabled", True)

    with pytest.raises(harness.HarnessError):
        async for _ in harness.stream_turn(1, "在吗"):
            pass


def test_tool_labels_cover_every_tool_we_ship() -> None:
    """工具名到中文的映射必须覆盖 keeper-tools 里注册的全部工具。"""
    expected = {
        "keeper_today",
        "keeper_find_person",
        "keeper_person",
        "keeper_facts",
        "keeper_ledger",
    }
    assert expected <= set(harness.TOOL_LABELS)


def test_child_env_drops_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """子进程拿不到库口令 / SECRET_KEY / 推送 webhook（2026-12-07 加固，R2-07）。

    dsh 是第三方 agent 运行时，它的工具能读自己的环境变量；这些键一旦进去，
    库口令能直连数据库绕过 RLS，SECRET_KEY 能伪造登录 cookie。
    """
    monkeypatch.setenv("SECRET_KEY", "super-secret")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://keeper_app:pw@localhost/keeper")
    monkeypatch.setenv("APP_DB_PASSWORD", "pw")
    monkeypatch.setenv("DB_PASSWORD", "pw")
    monkeypatch.setenv("WECOM_WEBHOOK", "https://example.invalid/hook")
    monkeypatch.setenv("PUSHPUS_TOKEN", "token")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dashscope")
    monkeypatch.setenv("EMBEDDING_API_KEY", "siliconflow")
    monkeypatch.setenv("SOME_FUTURE_TOKEN", "oops")
    monkeypatch.setenv("KEEPER_ASSISTANT_TOKEN", "keep-me")
    monkeypatch.setenv("PATH", "/usr/bin")

    env = harness._child_env()

    for leaked in (
        "SECRET_KEY",
        "DATABASE_URL",
        "APP_DB_PASSWORD",
        "DB_PASSWORD",
        "WECOM_WEBHOOK",
        "PUSHPUS_TOKEN",
        "DASHSCOPE_API_KEY",
        "EMBEDDING_API_KEY",
        "SOME_FUTURE_TOKEN",
    ):
        assert leaked not in env, f"{leaked} 不该进子进程"
    # 我们自己签给子进程的用户级令牌必须留着，否则侧车起不来
    assert env["KEEPER_ASSISTANT_TOKEN"] == "keep-me"
    assert env["PATH"] == "/usr/bin"


def test_env_issues_user_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_env` 仍然显式设三个键：API 地址、用户级令牌、模型 key，并注入 NODE_COMPILE_CACHE。"""
    monkeypatch.setattr(settings, "deepseek_api_key", None)
    monkeypatch.delenv("NODE_COMPILE_CACHE", raising=False)
    env = harness._env(user_id=4242)

    assert env["KEEPER_API"]
    assert env["KEEPER_ASSISTANT_TOKEN"]
    assert env.get("NODE_COMPILE_CACHE")
    assert "SECRET_KEY" not in env


def test_harness_uses_sdk_minimal_profile() -> None:
    """ADR-015：必须使用 sdk-minimal 轻量化 profile，避免加载 dsh-base 90 个重型插件。"""
    assert harness._HARNESS_PROFILE == "sdk-minimal"


def test_cordis_patch_uses_valid_schema_and_disables_host_tools() -> None:
    """ADR-015：防止旧版 `- disable:` 无效语法回退，确保危险本机工具与静态模型目录配置到位。"""
    patch_path = Path(__file__).resolve().parents[3] / "harness" / "cordis.patch.yml"
    raw = patch_path.read_text(encoding="utf-8")

    # 绝不能再出现会导致 Cordis 报 `id is required for non-insert patches` 的旧语法
    assert "\n- disable:" not in raw
    assert not raw.startswith("- disable:")

    # 关键本机/沙箱插件必须显式禁用
    for plugin_id in ("persistent-bash", "tool-fs", "sandbox", "subprocess", "pty"):
        assert f"- id: {plugin_id}\n  disabled: true" in raw, f"{plugin_id} 未禁用"

    # 必须配置静态模型目录（消除 initialize 阶段 /models 网络阻塞）并挂载 keeper-tools
    assert "- id: llm-deepseek" in raw
    assert "deepseek-flash" in raw
    assert "id: keeper-tools" in raw


def test_accumulate_usage_sums_multi_step_tokens_and_never_fabricates_zero() -> None:
    """多步 Harness 推理必须累加每步真实 token；adapter 没回传时保持 None 不造假。"""
    acc: dict[str, int] = {}
    assert harness._accumulate_usage(acc, None) == {}
    empty_t = harness._build_telemetry(
        acc,
        warm=True,
        startup_ms=0,
        llm_steps=1,
        tool_count=0,
        first_step_ms=420,
        total_ms=980,
        stop_reason="completed",
        answer_chars=32,
    )
    assert empty_t["prompt_tokens"] is None
    assert empty_t["completion_tokens"] is None
    assert empty_t["total_tokens"] is None

    harness._accumulate_usage(
        acc,
        {
            "inputTokens": 1200,
            "outputTokens": 150,
            "cacheReadTokens": 800,
            "reasoningTokens": 40,
        },
    )
    harness._accumulate_usage(
        acc,
        {
            "inputTokens": 1600,
            "outputTokens": 250,
            "cacheReadTokens": 1100,
        },
    )
    t = harness._build_telemetry(
        acc,
        warm=False,
        startup_ms=235,
        llm_steps=2,
        tool_count=2,
        first_step_ms=610,
        total_ms=2150,
        stop_reason=harness._extract_stop_reason({"reason": {"kind": "completed"}}),
        answer_chars=128,
    )
    assert t["prompt_tokens"] == 2800
    assert t["completion_tokens"] == 400
    assert t["total_tokens"] == 3200
    assert t["cache_read_tokens"] == 1900
    assert t["reasoning_tokens"] == 40
    assert t["stop_reason"] == "completed"


def test_turn_tracker_observes_fine_grained_telemetry_and_tool_metadata() -> None:
    """TurnTracker 应记录真实 token 与 step/arg_keys/result_chars 明细。"""
    from app.services.agent_runs import TurnTracker

    tracker = TurnTracker(user_id=1, user_text="王姐喜欢什么", prompt_version="v1")
    tracker.observe(
        {
            "type": "tool_result",
            "tool": "keeper_find_person",
            "label": "找人",
            "ok": True,
            "business_ok": None,
            "summary": "找到 1 人：王姐",
            "reason": None,
            "ms": 18,
            "step": 1,
            "arg_keys": ["keyword"],
            "result_chars": 240,
        }
    )
    tracker.observe(
        {
            "type": "telemetry",
            "prompt_tokens": 1500,
            "completion_tokens": 220,
            "total_tokens": 1720,
        }
    )
    tracker.observe({"type": "final", "text": "王姐平时喜欢白茶。"})

    assert tracker.prompt_tokens == 1500
    assert tracker.completion_tokens == 220
    assert tracker.total_tokens == 1720
    assert tracker.tool_calls[0]["step"] == 1
    assert tracker.tool_calls[0]["arg_keys"] == ["keyword"]
    assert tracker.tool_calls[0]["result_chars"] == 240
