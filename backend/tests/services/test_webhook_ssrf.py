"""D-19：自建推送通道的 webhook 必须过 SSRF 校验。

对应 `docs/29` D-19（用户 2026-12-08 拍板 A）、`ARCHITECTURE` v3.6 §23.2。

**为什么**：不校验时，服务端会用**自己的身份**向任意 URL 发 POST——
可以打 `http://127.0.0.1:8000/api/...`、容器元数据、内网服务。
"""

import pytest

from app.core.errors import AppError, ErrorCode
from app.services.settings import WEBHOOK_HOST_ALLOWLIST, validate_webhook


def test_allows_official_wecom_host() -> None:
    url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc"
    assert validate_webhook(url) == url


def test_rejects_plain_http() -> None:
    with pytest.raises(AppError) as exc:
        validate_webhook("http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc")
    assert exc.value.code is ErrorCode.VALIDATION_ERROR


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:8000/api/admin/overview",
        "https://169.254.169.254/latest/meta-data/",
        "https://example.invalid/hook",
        "https://qyapi.weixin.qq.com.evil.com/hook",
        "https://10.0.0.5/hook",
    ],
)
def test_rejects_non_allowlisted_targets(url: str) -> None:
    with pytest.raises(AppError):
        validate_webhook(url)


def test_rejects_missing_host() -> None:
    with pytest.raises(AppError):
        validate_webhook("https:///hook")


def test_allowlist_is_exactly_one_host() -> None:
    """白名单是安全边界：加宽它等于重新打开 SSRF，改之前必须想清楚。"""
    assert WEBHOOK_HOST_ALLOWLIST == frozenset({"qyapi.weixin.qq.com"})
