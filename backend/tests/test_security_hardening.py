"""Day 12 商业级安全渗透测试：SSRF/DNS、公式注入、ZIP 炸弹、CSRF、越权 404、锁定与 prod。"""

import io
import pathlib
import socket
import zipfile

import httpx
import pytest

from app.core.errors import AppError, ErrorCode
from app.core.sanitize import neutralize_formula_cell, strip_formula_prefix, validate_xlsx_archive
from app.main import create_app
from app.services import person as person_service
from app.services import settings as settings_service
from tests.conftest import Account, csrf_headers, login, new_client, rls_session


@pytest.mark.parametrize(
    "bad_ip",
    [
        "127.0.0.1",
        "10.0.0.8",
        "172.16.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "::1",
        "fe80::1",
        "fc00::1",
    ],
)
def test_webhook_ssrf_blocks_private_loopback_and_metadata_dns(
    monkeypatch: pytest.MonkeyPatch, bad_ip: str
) -> None:
    """即使域名在白名单，DNS 解析到内网/回环/云元数据 IP 时必须拦截（防 DNS Rebinding）。"""
    fam = socket.AF_INET6 if ":" in bad_ip else socket.AF_INET
    fake_addr = (bad_ip, 443, 0, 0) if fam == socket.AF_INET6 else (bad_ip, 443)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(fam, socket.SOCK_STREAM, 6, "", fake_addr)],
    )
    with pytest.raises(AppError) as exc:
        settings_service.validate_webhook(
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test",
            resolve_dns=True,
        )
    assert exc.value.code == ErrorCode.VALIDATION_ERROR


def test_webhook_rejects_non_standard_port_and_userinfo_and_allows_public_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """拦截非 443 端口与带凭证 URL；公网 IP 正常放行。"""
    with pytest.raises(AppError):
        settings_service.validate_webhook("https://qyapi.weixin.qq.com:8443/hook")
    with pytest.raises(AppError):
        settings_service.validate_webhook("https://user:pass@qyapi.weixin.qq.com/hook")

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("101.91.42.100", 443))
        ],
    )
    safe = settings_service.validate_webhook(
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=ok",
        resolve_dns=True,
    )
    assert safe.startswith("https://qyapi.weixin.qq.com/")


def test_formula_injection_sanitization_and_export_index_csv() -> None:
    """所有 = + - @ \\t \\r 前缀载荷均被中和；导入清洗保留正常文本与负数。"""
    for payload in ("=1+1", "+CMD|' /C calc'!A0", "-2+3", "@SUM(A1:A2)", "\t=1", "\r=1"):
        neutralized = neutralize_formula_cell(payload)
        assert neutralized.startswith("'")

    assert strip_formula_prefix("=HYPERLINK('http://x','y')") == "HYPERLINK('http://x','y')"
    assert strip_formula_prefix("-123") == "-123"


@pytest.mark.asyncio
async def test_full_export_neutralizes_formula_in_index_csv(single_user: Account) -> None:
    """全量 ZIP 导出的 index.csv 对恶意公式昵称做前缀转义。"""
    async with rls_session(single_user.id) as session:
        await person_service.create_person(
            session, single_user.id, nickname="=HYPERLINK(1)", roles=["customer"]
        )

    async with new_client() as http:
        await login(http, single_user)
        resp = await http.get("/api/export")
        assert resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            csv_text = zf.read("index.csv").decode("utf-8")
            assert "'=HYPERLINK(1)" in csv_text


def test_xlsx_zip_bomb_protection_blocks_oversized_uncompressed_and_too_many_entries() -> None:
    """XLSX ZIP 炸弹（超高解压体积 / 成员数超限）在交给 openpyxl 前直接拦截。"""
    # 1. 解压体积 > 30MB（高压缩比零字节）
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/worksheets/sheet1.xml", b"0" * (32 * 1024 * 1024))
    with pytest.raises(AppError) as exc1:
        validate_xlsx_archive(bomb_buf.getvalue())
    assert exc1.value.code == ErrorCode.FILE_TOO_LARGE
    assert exc1.value.status_code == 413

    # 2. ZIP 成员数 > 200
    many_buf = io.BytesIO()
    with zipfile.ZipFile(many_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for i in range(210):
            zf.writestr(f"xl/entry_{i}.xml", b"<a/>")
    with pytest.raises(AppError) as exc2:
        validate_xlsx_archive(many_buf.getvalue())
    assert exc2.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.asyncio
async def test_csrf_cross_tenant_404_and_login_lockout(
    two_users: tuple[Account, Account],
) -> None:
    """写接口缺 CSRF 必须 403；跨租户访问必须 404（非 403）；连续 5 次错密锁定账号。"""
    user_a, user_b = two_users

    async with rls_session(user_a.id) as sa:
        pa = await person_service.create_person(
            sa, user_a.id, nickname="隐私客", roles=["customer"]
        )
        pa_id = pa.person.id or 0

    async with new_client() as hb:
        csrf_b = await login(hb, user_b)

        # 1. 缺 CSRF 头的写请求全部 403
        no_csrf = await hb.post(
            "/api/persons", json={"nickname": "无头尝试", "roles": ["customer"]}
        )
        assert no_csrf.status_code == 403
        no_csrf_patch = await hb.patch("/api/settings", json={"keep_original_images": False})
        assert no_csrf_patch.status_code == 403

        # 2. 跨租户访问 A 的 person_id 返回 404（绝不返回 403 泄露存在性）
        cross_get = await hb.get(f"/api/persons/{pa_id}")
        assert cross_get.status_code == 404
        cross_patch = await hb.patch(
            f"/api/persons/{pa_id}",
            json={"note": "越权修改"},
            headers=csrf_headers(csrf_b),
        )
        assert cross_patch.status_code == 404

    # 3. 连续 5 次输错密码触发账号锁定（ACCOUNT_LOCKED）
    async with new_client() as h_lock:
        for _ in range(5):
            bad = await h_lock.post(
                "/api/auth/login",
                json={"username": user_a.username, "password": "wrong-password-123"},
            )
            assert bad.status_code == 401
        # 第 6 次即使密码正确也必须被锁住
        locked = await h_lock.post(
            "/api/auth/login",
            json={"username": user_a.username, "password": user_a.password},
        )
        assert locked.status_code == 401
        assert locked.json()["error"]["code"] == "ACCOUNT_LOCKED"


@pytest.mark.asyncio
async def test_prod_app_disables_docs_and_openapi_and_caddy_has_security_headers() -> None:
    """APP_ENV=prod 下关闭 /docs、/redoc、/openapi.json；Caddyfile 含完整压缩与安全响应头。"""
    prod_app = create_app(app_env="prod")
    transport = httpx.ASGITransport(app=prod_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://prodtest") as http:
        assert (await http.get("/docs")).status_code == 404
        assert (await http.get("/redoc")).status_code == 404
        assert (await http.get("/openapi.json")).status_code == 404

    caddy_text = (pathlib.Path(__file__).resolve().parents[2] / "Caddyfile").read_text(
        encoding="utf-8"
    )
    for expected in (
        "encode zstd gzip",
        "X-Content-Type-Options",
        "X-Frame-Options",
        "Referrer-Policy",
        "Strict-Transport-Security",
        "Content-Security-Policy",
        "immutable",
    ):
        assert expected in caddy_text
