"""上线前应用层安全与轻量渗透自检脚本（docs/工程治理/迭代路线图.md §1.3）。

覆盖 6 项上线红线：
  1. 未登录访问业务接口一律 401
  2. 写接口缺少 X-CSRF-Token 一律 403
  3. 连续 5 次错密码触发账号锁定
  4. 双账号交叉越权访问一律 404（不泄存在性）且全局检索零串号
  5. 企微 Webhook 拒绝内网 IP / 非白名单域名（防 SSRF）
  6. ZIP 导出归档条目无路径穿越（无 `..` / 绝对路径）

用法：
  cd backend && APP_ENV=test uv run python scripts/security_audit.py
（仅在测试库创建并清理临时账号，绝不碰生产/开发库真实数据，绝不打印密钥。）
"""

from __future__ import annotations

import asyncio
import io
import os
import sys
import uuid
import zipfile
from pathlib import Path

os.environ.setdefault("APP_ENV", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from app.config import settings  # noqa: E402
from app.core.ratelimit import login_limiter  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.main import app  # noqa: E402


def _create_temp_user(sync_engine: object, prefix: str, password: str) -> tuple[int, str]:
    username = f"secaudit-{prefix}-{uuid.uuid4().hex[:8]}"
    with sync_engine.begin() as conn:  # type: ignore[attr-defined]
        row = conn.execute(
            text(
                """
                INSERT INTO users
                    (username, password_hash, display_name, role, is_active,
                     failed_attempts, keep_original_images)
                VALUES (:u, :h, :u, 'member', true, 0, true)
                RETURNING id
                """
            ),
            {"u": username, "h": hash_password(password)},
        ).one()
    return int(row[0]), username


def _delete_temp_users(sync_engine: object, ids: list[int]) -> None:
    if not ids:
        return
    with sync_engine.begin() as conn:  # type: ignore[attr-defined]
        for uid in ids:
            conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})


async def run_audit() -> list[tuple[str, bool, str]]:
    if settings.app_env == "prod":
        raise RuntimeError("禁止在 APP_ENV=prod 上执行渗透自检脚本")

    sync_engine = create_engine(settings.database_url, pool_pre_ping=True)
    pwd = "Audit-Pass-9876"
    created_ids: list[int] = []
    results: list[tuple[str, bool, str]] = []

    try:
        uid_a, user_a = _create_temp_user(sync_engine, "a", pwd)
        uid_b, user_b = _create_temp_user(sync_engine, "b", pwd)
        uid_lock, user_lock = _create_temp_user(sync_engine, "lock", pwd)
        created_ids.extend([uid_a, uid_b, uid_lock])
        login_limiter.clear()

        transport = httpx.ASGITransport(app=app)

        # 1) 未登录 401
        async with httpx.AsyncClient(transport=transport, base_url="http://audit") as anon:
            r_unauth = await anon.get("/api/persons")
            results.append(
                (
                    "未登录访问拦截 (401)",
                    r_unauth.status_code == 401,
                    f"HTTP {r_unauth.status_code}",
                )
            )

        # 2) 登录 A + CSRF 403 检查 + 建人 + SSRF 检查 + ZIP 路径穿越检查
        async with httpx.AsyncClient(transport=transport, base_url="http://audit") as ca:
            r_login = await ca.post("/api/auth/login", json={"username": user_a, "password": pwd})
            assert r_login.status_code == 200
            csrf = ca.cookies.get("csrf", "")

            r_no_csrf = await ca.post("/api/persons", json={"nickname": "无CSRF"})
            results.append(
                (
                    "缺 X-CSRF-Token 拦截 (403)",
                    r_no_csrf.status_code == 403,
                    f"HTTP {r_no_csrf.status_code}",
                )
            )

            headers_a = {"X-CSRF-Token": csrf}
            r_person = await ca.post(
                "/api/persons",
                json={"nickname": "安全自检../穿越测试", "roles": ["customer"]},
                headers=headers_a,
            )
            assert r_person.status_code in (200, 201)
            person_id = int(r_person.json()["data"]["id"])

            # SSRF 检查：拒绝内网元数据地址
            r_ssrf = await ca.post(
                "/api/notification-channels",
                json={
                    "kind": "wecom",
                    "name": "ssrf-test",
                    "webhook": "http://169.254.169.254/latest/meta-data/",
                },
                headers=headers_a,
            )
            results.append(
                (
                    "企微 Webhook SSRF/非白名单拦截 (400)",
                    r_ssrf.status_code == 400,
                    f"HTTP {r_ssrf.status_code}",
                )
            )

            # ZIP 导出无路径穿越
            r_zip = await ca.get("/api/export")
            zip_ok = r_zip.status_code == 200
            bad_entries: list[str] = []
            if zip_ok:
                with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
                    for name in zf.namelist():
                        if name.startswith("/") or ".." in Path(name).parts:
                            bad_entries.append(name)
            results.append(
                (
                    "ZIP 导出零路径穿越",
                    zip_ok and not bad_entries,
                    f"HTTP {r_zip.status_code}, bad_entries={len(bad_entries)}",
                )
            )

        # 3) 跨账号越权访问 404（不泄存在性）
        async with httpx.AsyncClient(transport=transport, base_url="http://audit") as cb:
            r_login_b = await cb.post("/api/auth/login", json={"username": user_b, "password": pwd})
            assert r_login_b.status_code == 200
            r_cross = await cb.get(f"/api/persons/{person_id}")
            r_cross_search = await cb.get("/api/search", params={"q": "安全自检"})
            cross_hits = len(r_cross_search.json()["data"]["items"])
            cross_ok = r_cross.status_code == 404 and cross_hits == 0
            results.append(
                (
                    "双账号越权全 404 + 检索零串号",
                    cross_ok,
                    f"person HTTP {r_cross.status_code}, search hits={cross_hits}",
                )
            )

        # 4) 连续 5 次错误密码触发账号锁定（error.code == ACCOUNT_LOCKED）
        async with httpx.AsyncClient(transport=transport, base_url="http://audit") as cl:
            codes: list[str] = []
            for _ in range(6):
                r_bad = await cl.post(
                    "/api/auth/login",
                    json={"username": user_lock, "password": "wrong-password-123"},
                )
                err_code = str((r_bad.json().get("error") or {}).get("code") or r_bad.status_code)
                codes.append(err_code)
            locked = "ACCOUNT_LOCKED" in codes[-2:]
            results.append(("5 次错密码触发锁定", locked, f"codes={codes}"))

        return results
    finally:
        _delete_temp_users(sync_engine, created_ids)
        sync_engine.dispose()


def main() -> int:
    rows = asyncio.run(run_audit())
    print("\n=== Keeper 应用层安全自检报告 ===")
    failed = 0
    for name, passed, detail in rows:
        mark = "PASS" if passed else "FAIL"
        if not passed:
            failed += 1
        print(f"  [{mark}] {name:<32} ({detail})")
    print(f"\n总计：{len(rows) - failed}/{len(rows)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
