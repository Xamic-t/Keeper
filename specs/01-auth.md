# 01 · 认证板块 Spec

> 对应文件：`core/security.py`、`services/auth.py`、`api/auth.py`、`deps.py`
> 计划：**W2**
> 依赖：`users` 表（W1 已建）

---

## 1. 这个板块解决什么问题

**一句话**：让人能登进来，并且只看到自己的数据。

产品上有四个约束，决定了这个板块的设计：

**① 不用短信验证码，支持一次性邀请码自助开通。** 面向职场向上管理与高价值关系维护用户，不强制邮箱校验；邀请制商业化支持两条路：① 管理员后台手工建号；② 管理员签发一次性邀请码（带套餐档位与有效期），新用户在登录页凭码自助注册并自动激活对应 AI 配额（`POST /api/auth/register`，使用 `FOR UPDATE` 行锁防并发复用，且受 IP 限流保护）。`username` 允许填用户名 / 手机号 / 邮箱，**不校验格式**。

**② 忘记密码找管理员。** 不做自助找回（要接 SMTP 或短信，成本不值）。管理员在后台重置，通过私信发给对方。

**③ 登录失败要有限制。** 连续 5 次锁 15 分钟，叠加按 IP 持久化限流（`login_limiter`）。

**④ 双端会话兼容（Web Cookie + 移动端原生壳 Bearer Token，2026-12-30 Stage 3）。** Web 同域继续使用 `httpOnly` Cookie + 双提交 CSRF；Capacitor iOS / Android 原生壳跨源请求无法稳定依赖 `SameSite=Lax` Cookie，支持通过 `Authorization: Bearer <token>` 携带同一 `itsdangerous` 签名会话串（存于原生安全存储 Keychain/Keystore，天然免疫 CSRF）。

---

## 2. 业务流程

```
                    ┌─────────────────┐
   输入账号密码 ───▶ │ 账号被锁？        │──是──▶ 401 ACCOUNT_LOCKED
                    └────────┬────────┘
                             │否
                    ┌────────▼────────┐
                    │ 账号存在且启用？  │──否──▶ 401 BAD_CREDENTIALS
                    └────────┬────────┘        （不区分"不存在"和"密码错"）
                             │是
                    ┌────────▼────────┐
                    │ 密码对？          │──否──▶ 失败计数+1，≥5 则锁定
                    └────────┬────────┘
                             │是
                    ┌────────▼────────┐
                    │ 失败计数清零      │
                    │ 写 last_login_at │
                    │ 签发会话令牌      │
                    └────────┬────────┘
                             ▼
            200 + Set-Cookie(session, csrf)
            （若 issue_bearer=true 或 X-Client-Platform: mobile，
              响应 data 额外返回 access_token）

   之后每个请求：
   优先取 Authorization: Bearer <token>（无则回退 cookie["session"]）
     → decode_session_token 验签 → 系统级 session 查 users → is_active？→ CurrentUser
   写操作（require_csrf）：
     若已携带有效 Bearer token → 放行（天然免疫 CSRF）
     否则 → 校验 csrf cookie 与 X-CSRF-Token 头一致
```

---

## 3. 数据流

| 操作 | 读 | 写 |
|---|---|---|
| 登录 | `users` | `users.failed_attempts`、`locked_until`、`last_login_at` |
| 每次请求 | `users` | — |
| 改密码 | `users` | `users.password_hash` |

---

## 4. 函数清单

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `hash_password` | 把明文密码变成 argon2 哈希 | `create_user`、`change_password` |
| `verify_password` | 验证明文和哈希是否匹配 | `authenticate` |
| `create_session_token` | 签发一个含 user_id 的签名串（供 Cookie 与移动端 Bearer 共用） | `api/auth.login`、`api/auth.register_with_invite` |
| `decode_session_token` | 验签并取出 user_id | `deps.get_current_user`、`deps.require_csrf` |
| `generate_csrf_token` | 生成 CSRF token | `api/auth.login`、`api/auth.register_with_invite` |
| `verify_csrf` | 恒定时间比对 CSRF cookie 与请求头 | `deps.require_csrf` |
| `authenticate` | 完整登录校验（锁/存在/密码） | `api/auth.login` |
| `record_login_failure` | 失败计数 +1，够了就锁 | `authenticate` |
| `record_login_success` | 清零计数、写最后登录时间 | `authenticate` |
| `change_password` | 验旧密码 → 写新密码 | `api/auth.change_password` |
| `ensure_active` | 校验用户仍存在且未停用 | `api/assistant` 侧车鉴权 |
| `api/auth.login` | 登录路由，签发 Cookie 并按需返回移动端 `access_token` | 前端 / 移动端登录页 |
| `api/auth.register_with_invite` | 凭一次性邀请码注册，签发 Cookie 并按需返回移动端 `access_token` | 前端 / 移动端注册页 |
| `api/auth.logout` | 清除会话 Cookie（移动端同步擦除本地 `access_token`） | 前端 / 移动端登出按钮 |
| `api/auth.me` | 返回当前登录用户快照 | 前端 / 移动端启动校验 |
| `deps.get_current_user` | 从 `Authorization: Bearer` 或 `session` Cookie 解析当前用户 | 所有业务路由（通过 `get_session`）、`require_owner`、`api/auth.me` |
| `deps.require_csrf` | 写操作 CSRF 校验（有效 Bearer 认证自动豁免） | 所有写操作业务路由 |

---

## 5. 逐函数六问

### 5.1 `core/security.py`

---

#### `hash_password(password: str) -> str`

1) **WHAT** —— 用 argon2id 把明文密码生成不可逆哈希。
2) **WHO** —— `services/auth.create_user`、`services/auth.change_password`。
3) **INPUT** —— `password`：明文，1-128 字符，已由 Pydantic 校验过长度。
4) **OUTPUT** —— 一个以 `$argon2id$` 开头的字符串，约 100 字符。**永不为空**。
5) **HAPPY** ——
   - 调用 `PasswordHasher().hash(password)`
   - 返回结果字符串
6) **EDGE** ——
   - 密码为空 → **不在这里校验**，抛给上游（Pydantic 已拦）
   - 哈希失败（内存不足等）→ 抛 `RuntimeError`，由全局 handler 转 500
   - **绝不记录明文密码到日志**

---

#### `verify_password(password: str, hashed: str) -> bool`

1) **WHAT** —— 判断明文密码是否匹配某个 argon2 哈希。
2) **WHO** —— `services/auth.authenticate`。
3) **INPUT** —— `password` 明文；`hashed` 库里存的哈希串。
4) **OUTPUT** —— `True` 匹配 / `False` 不匹配。**不抛异常**（除哈希格式非法）。
5) **HAPPY** ——
   - 调用 `PasswordHasher().verify(hashed, password)`
   - 返回布尔值
6) **EDGE** ——
   - `hashed` 格式非法（数据被污染）→ 捕获异常，**返回 False 并记 WARNING**（不能因为这个 500）
   - `password` 为空串 → 返回 False（argon2 本身也会拒）

---

#### `create_session_token(user_id: int, max_age: int | None = None) -> str`

1) **WHAT** —— 用 `itsdangerous` 签发一个带过期时间的会话串。
2) **WHO** —— `services/auth.authenticate` 成功后（实际由 `api/auth.login` 调用）。
3) **INPUT** —— `user_id` 正整数；`max_age` 有效期秒数，`None` 表示用 `settings.session_max_age`（7 天）。
4) **OUTPUT** —— URL-safe 的签名字符串。**永不为空**。
5) **HAPPY** ——
   - 组装 payload：`{"uid": user_id, "exp": now + max_age}`
   - `TimedSerializer(secret_key).dumps(payload)`
   - 返回字符串
6) **EDGE** ——
   - `secret_key` 为空 → 启动时就该失败，**不在这里兜底**（配置错误要早暴露）
   - 序列化异常 → 抛 500

---

#### `decode_session_token(token: str) -> int | None`

1) **WHAT** —— 验签并取出 user_id；过期或篡改返回 `None`。
2) **WHO** —— `deps.get_current_user`。
3) **INPUT** —— cookie 里的原始字符串。
4) **OUTPUT** —— 合法则返回 `user_id`（int），否则 `None`。**不抛异常**。
5) **HAPPY** ——
   - `TimedSerializer.loads(token, max_age=...)`
   - 取出 `payload["uid"]`
   - 返回 int
6) **EDGE** ——
   - `token` 为空 / 非字符串 → 返回 None
   - 签名不对 → `BadSignature` → 返回 None
   - 过期 → `SignatureExpired` → 返回 None
   - payload 里没有 `uid` → 返回 None
   - **所有失败一律返回 None，不区分原因**（避免给攻击者信息）

---

#### `generate_csrf_token() -> str`

1) **WHAT** —— 生成一个随机串，写进 cookie 供前端回传校验。
2) **WHO** —— `api/auth.login`。
3) **INPUT** —— 无。
4) **OUTPUT** —— 32 字节 URL-safe 随机串。
5) **HAPPY** —— `secrets.token_urlsafe(32)`
6) **EDGE** —— 无边界情况（`secrets` 不会失败）

---

#### `verify_csrf(cookie_token: str | None, header_token: str | None) -> bool`

1) **WHAT** —— 校验请求头里的 CSRF token 和 cookie 里的是否一致。
2) **WHO** —— `deps.get_current_user` 之后的写操作依赖。
3) **INPUT** —— cookie 值、请求头值，都可能为 None。
4) **OUTPUT** —— `True` 通过 / `False` 不通过。
5) **HAPPY** ——
   - 两者都非空
   - 用 `secrets.compare_digest` 恒定时间比较
   - 返回结果
6) **EDGE** ——
   - 任一为 None → False
   - 长度不同 → 直接 False（compare_digest 会报错，先比长度）
   - **只读请求（GET/HEAD）不校验**

---

### 5.2 `services/auth.py`

---

#### `authenticate(session, username: str, password: str) -> User`

1) **WHAT** —— 完整登录校验，通过则返回用户对象。
2) **WHO** —— `api/auth.login`。
3) **INPUT** —— `session` 系统级 session（**不能用带 RLS 的，此时还没 user_id**）；`username` 和 `password` 来自表单。
4) **OUTPUT** —— `User` 实例。
5) **HAPPY** ——
   - 按 `username` 查 `users`
   - 查不到 → 抛 `AppError(BAD_CREDENTIALS, 401)`
   - `locked_until > now()` → 抛 `AppError(ACCOUNT_LOCKED, 401)`，message 里带剩余分钟数
   - `is_active=False` → 抛 `AppError(BAD_CREDENTIALS, 401)`（**和密码错同一个码**）
   - `verify_password` 失败 → `record_login_failure` → 抛 `AppError(BAD_CREDENTIALS, 401)`
   - 全部通过 → `record_login_success` → 返回 user
6) **EDGE** ——
   - **账号不存在和密码错必须返回同一个错误码**，防账号枚举
   - 锁定判断要在密码校验**之前**（否则无法锁定期间试密码）
   - 数据库异常 → 抛 500，不要吞

---

#### `record_login_failure(session, user: User) -> None`

1) **WHAT** —— 失败计数 +1，达到 5 次则锁定 15 分钟。
2) **WHO** —— `authenticate`。
3) **INPUT** —— `session`、查到的 `user`。
4) **OUTPUT** —— 无。
5) **HAPPY** ——
   - `user.failed_attempts += 1`
   - 若 `>= 5`：`user.locked_until = now + 15min`，`failed_attempts` 归零
   - commit
6) **EDGE** ——
   - 并发两次失败请求 → 可能丢一次计数，**可接受**（不是安全关键）
   - 用户已被删除（并发）→ 忽略，不抛异常

---

#### `record_login_success(session, user: User) -> None`

1) **WHAT** —— 清零失败计数，写最后登录时间。
2) **WHO** —— `authenticate`。
3) **INPUT** —— `session`、`user`。
4) **OUTPUT** —— 无。
5) **HAPPY** ——
   - `failed_attempts = 0`
   - `locked_until = None`
   - `last_login_at = now`
   - commit
6) **EDGE** —— commit 失败 → 抛 500（登录成功但记录没写，宁可报错）

---

#### `change_password(session, user_id: int, old_password: str, new_password: str) -> None`

1) **WHAT** —— 验旧密码后更新为新密码。
2) **WHO** —— `api/auth.change_password`。
3) **INPUT** —— `user_id` 当前用户 id；两个密码串。
4) **OUTPUT** —— 无。
5) **HAPPY** ——
   - 回表取 `User`（查不到 → 401 UNAUTHENTICATED）
   - `verify_password(old_password, user.password_hash)` 失败 → 抛 `AppError(BAD_CREDENTIALS, 400)`
   - `hash_password(new_password)` → 写入
   - commit
6) **EDGE** ——
   - 新旧密码相同 → 允许（不做历史密码校验）
   - 新密码长度不合规 → Pydantic 已拦（8-128）
   - **改完要不要踢掉其他设备？** V1 不做（无会话表）
   - 收 `user_id` 而不是 `User` / `CurrentUser`：`CurrentUser` 定义在 `deps.py`（import 了 fastapi），
     service 不能反向依赖它，否则"能脱离 HTTP 单测"这条就断了

---

### 5.3 `api/auth.py`

---

#### `login(request: Request, payload: LoginRequest, response: Response, session) -> dict`

1) **WHAT** —— 登录接口，校验凭证、签发 Web Cookie，并在移动端请求时额外返回 `access_token`。
2) **WHO** —— Web 前端登录页、Capacitor 移动端原生壳登录页。
3) **INPUT** —— `payload`：`{username, password, issue_bearer: bool = False}`；可选请求头 `X-Client-Platform: mobile`。
4) **OUTPUT** —— `{"data": {"user": {...}, "csrf_token": "...", "access_token": "..." | null, "token_type": "bearer" | null}}`（Web 默认不触发 Bearer 时 `access_token` 与 `token_type` 为 `None`）。
5) **HAPPY** ——
   - 按 `client_ip` 调 `login_limiter.check_persistent` 做 IP 限流（超限 429 `RATE_LIMITED`）
   - 调 `auth_service.authenticate(session, payload.username, payload.password)`
   - 成功则重置 IP 限流计数 `login_limiter.reset_persistent`
   - 生成 `session_token = create_session_token(user_out.id)` 与 `csrf_token = generate_csrf_token()`
   - 写 `session`（httpOnly）与 `csrf`（可读）两个 Cookie
   - 若 `payload.issue_bearer` 为真或 `request.headers.get("X-Client-Platform", "").lower() == "mobile"`，将同一 `session_token` 填入响应 `access_token`
   - 后台触发 `harness.schedule_prewarm(user_out.id)`
   - 返回 `ok(LoginData(user=user_out, csrf_token=csrf_token, access_token=...))`
6) **EDGE** ——
   - 失败由 `AppError` 统一处理，路由里**不写 try/except**
   - cookie 参数：`httponly=True, secure=settings.effective_cookie_secure, samesite="lax", max_age=settings.session_max_age, path="/"`
   - 严禁在日志中打印 `password`、`csrf_token` 或 `access_token`
   - 路由函数保持 ≤30 行，Cookie / Bearer 判断可抽成私有辅助函数 `_wants_bearer(request, issue_bearer)`

---

#### `register_with_invite(request: Request, payload: InviteRegisterRequest, response: Response, session) -> dict`

1) **WHAT** —— 凭一次性邀请码自助注册普通账号，自动激活套餐配额、签发 Web Cookie，并在移动端请求时额外返回 `access_token`。
2) **WHO** —— Web 前端与 Capacitor 移动端注册入口。
3) **INPUT** —— `payload`：`{invite_code, username, password, display_name?, issue_bearer: bool = False}`；可选请求头 `X-Client-Platform: mobile`。
4) **OUTPUT** —— HTTP `201 Created`，`{"data": {"user": {...}, "csrf_token": "...", "access_token": "..." | null, "token_type": "bearer" | null}}`。
5) **HAPPY** ——
   - 与 `login` 共享 `login_limiter.check_persistent` IP 限流
   - 调 `invite_service.register_with_invite(...)`（行锁核销邀请码并建号）
   - 重置 IP 限流计数，签发 `session` / `csrf` Cookie，按 `issue_bearer` 或 `X-Client-Platform: mobile` 决定是否返回 `access_token`
   - 后台触发 `harness.schedule_prewarm(user_out.id)`，返回 `ok(LoginData(...))`
6) **EDGE** ——
   - 邀请码无效/已用/过期 → `invite_service` 抛 400 `INVALID_INVITE_CODE`
   - 用户名重复 → 409 `CONFLICT`
   - 同样绝不在日志打印密码或 `access_token`

---

#### `logout(response: Response) -> dict`

1) **WHAT** —— 清除会话 Cookie，结束当前客户端登录态。
2) **WHO** —— Web 前端 / 移动端退出登录按钮。
3) **INPUT** —— 无（保持幂等，不强依赖登录态）。
4) **OUTPUT** —— `{"data": {"ok": true}}`。
5) **HAPPY** —— `response.delete_cookie("session", path="/")` + `response.delete_cookie("csrf", path="/")`，返回 `ok(PlainOk(ok=True))`。
6) **EDGE** ——
   - 未登录调用也返回 200 成功（幂等）
   - **无服务端 sessions 表说明**：当前会话机制为 `itsdangerous` 无状态签名串（与 `change_password` 一致，不维护服务端会话吊销表）。移动端原生壳登出时**必须立即删除本地安全存储（Keychain/Keystore）中的 `access_token`**；若需服务端强制踢出账号，管理员在后台将 `users.is_active` 置为 `False`，已签发的 Cookie 与 Bearer Token 下一次请求经 `get_current_user` 查库即刻返回 401。

---

#### `me(user: CurrentUser) -> dict`

1) **WHAT** —— 返回当前登录用户信息。
2) **WHO** —— 前端 / 移动端启动时校验登录态。
3) **INPUT** —— 依赖注入的 `user`（同时兼容 Cookie 与 Bearer 认证）。
4) **OUTPUT** —— `{"data": {"id", "username", "display_name", "role"}}`。
5) **HAPPY** —— 直接组装返回，**不查库**（`CurrentUser` 已够）。
6) **EDGE** —— 未登录或令牌失效 → 依赖抛 401 `UNAUTHENTICATED`。

---

### 5.4 `deps.py` 认证与 CSRF 依赖

---

#### `get_current_user(request: Request, session) -> CurrentUser`

1) **WHAT** —— 从 `Authorization: Bearer <token>` 请求头或 `session` httpOnly Cookie 解析当前用户，是所有业务路由的统一认证入口。
2) **WHO** —— `get_session`、`require_owner`、`api/auth.me`。
3) **INPUT** —— `request`（读 `Authorization` 头与 `cookies["session"]`）、`session`（`get_raw_session`）。
4) **OUTPUT** —— `CurrentUser(id, username, display_name, role)`。
   （`display_name` 是 W2 加上的：`/api/auth/me` 要返回它，而快照本来就来自同一次查询，不多花一次库。）
5) **HAPPY** ——
   - 检查 `auth_header = request.headers.get("Authorization")`：
     - 若存在且以 `Bearer ` 开头（前缀大小写不敏感，取去首尾空白后的 token），使用该 Bearer token
     - 若不存在 `Authorization` 头，则回退读取 `request.cookies.get("session")`
   - 调 `decode_session_token(token)` → `user_id`
   - 用**系统级 session**（`get_raw_session`）查 `users`（此时还没 user_id 设进 RLS）
   - 校验 `user is not None and user.is_active`
   - 返回 `CurrentUser`
6) **EDGE** ——
   - `Authorization` 头存在但格式非 `Bearer <non-empty-token>` 或 token 验签失败 / 过期 → **直接抛 401 `UNAUTHENTICATED`，不静默回退到 Cookie**（避免客户端误以为 Bearer 生效而掩盖移动端令牌失效）
   - Cookie 缺失 / 无效 / 过期 → `AppError(UNAUTHENTICATED, 401)`（所有失败统一返回 401，不区分原因）
   - 用户已被删除或 `is_active=False` → 401 `UNAUTHENTICATED`
   - **必须用 `get_raw_session`，不能用 `get_session`（否则循环依赖 + RLS 变量还没设）**

---

#### `require_csrf(request: Request, csrf_cookie, csrf_header) -> None`

1) **WHAT** —— 写操作的 CSRF 校验依赖；对通过有效移动端 Bearer Session Token 认证的请求自动豁免。
2) **WHO** —— 所有 `POST` / `PUT` / `PATCH` / `DELETE` 业务路由（`GET` / `HEAD` 路由不挂）。
3) **INPUT** —— `request`（读 `Authorization` 头）、`csrf_cookie`（`Cookie(alias="csrf")`）、`csrf_header`（`Header(alias="X-CSRF-Token")`）。
4) **OUTPUT** —— 通过返回 `None`；不通过抛 `AppError(FORBIDDEN, 403)`。
5) **HAPPY** ——
   - 检查 `Authorization` 请求头是否为 `Bearer <token>`：若是，且 `decode_session_token(token) is not None`，直接返回 `None` 放行（Bearer 令牌绝不会被浏览器跨站请求自动携带，天然免疫 CSRF）
   - 否则调用 `verify_csrf(csrf_cookie, csrf_header)`；通过则返回 `None`，失败则抛 403 `FORBIDDEN`
6) **EDGE** ——
   - 攻击者伪造 `Authorization: Bearer fake-garbage` 企图绕过 CSRF → `decode_session_token` 返回 `None`，**不放行**（仍落入 CSRF 校验返回 403，且即便走到 `get_current_user` 也会返回 401）
   - 仅带 Cookie 写请求缺少 `X-CSRF-Token` 或两者不一致 → 403 `FORBIDDEN`
   - 同时带了有效 Bearer 头与旧 Cookie（例如混合环境）→ Bearer 有效则放行，且 `get_current_user` 同样优先按 Bearer 身份鉴权，身份与 CSRF 口径严格一致

> ⚠️ 注意：此处需要系统级 session。W1 时按最小封装原则删掉了 `get_raw_session`，
> **现在有了真实调用者，可以加回来**——这正好符合 19.6「有调用者才加」。

---

## 6. 验收标准

| # | 检查 | 怎么验 |
|---|---|---|
| 1 | 三种格式都能登录 | `xamic` / `13800138000` / `a@b.com` 各建一个账号 |
| 2 | 密码错 5 次锁定 15 分钟 | 连错 5 次，第 6 次返回 `ACCOUNT_LOCKED` |
| 3 | 账号不存在和密码错同码 | 两者都返回 `BAD_CREDENTIALS` |
| 4 | 未登录访问业务接口 401 | 清 cookie 后请求 `/api/persons` |
| 5 | 改密码后旧密码失效 | 改完用旧密码登录应失败 |
| 6 | cookie 是 httpOnly | 浏览器 Console `document.cookie` 看不到 session |
| 7 | 移动端登录/注册签发 `access_token` | 传 `issue_bearer: true` 或 `X-Client-Platform: mobile`，返回非空 `access_token`；普通 Web 登录不返回 |
| 8 | Bearer 认证访问读写接口 | 不带任何 Cookie 与 `X-CSRF-Token`，仅带 `Authorization: Bearer <token>` 调 `GET /api/auth/me` 与写接口均返回 200，且双账号 RLS 严格隔离 |
| 9 | 伪造/过期 Bearer 不可绕过 | 带 `Authorization: Bearer invalid` 访问写接口被拒（403/401），停用账号的 Bearer 立即 401 |

---

## 7. W2 实现说明（写代码时定下的四件事）

**① `get_raw_session` 按 19.6 加回来了。** 登录时还没有 user_id，`get_current_user` 又要查
`users`（这张表没开 RLS），两者都不能走带 RLS 变量的 `get_session`，否则循环依赖。
它现在有两个真实调用者：`api/auth.login` 和 `deps.get_current_user`。

**② `CurrentUser` 多了 `display_name`。** `/api/auth/me` 要返回它，而 `get_current_user`
本来就把整行 `User` 查出来了，多带一个字段不花额外查询。

**③ CSRF 做成了依赖 `deps.require_csrf`，不是中间件。**
理由：框架的 `Depends` 就能表达"只有写接口要校验"，中间件还得自己维护路径白名单。
它读 `csrf` cookie 和 `X-CSRF-Token` 头，`GET` 路由不挂。

**④ 登录限流（`RATE_LIMITED`）W2 没做。**
按 19.6，框架没有现成机制，自己写要引入存储（内存计数在 reload 下会丢）。
账户锁定已经挡住单账号爆破；IP 限流等 W3 上 Docker + Caddy 时一起做（Caddy 有 rate_limit 指令）。

---

## 变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-10-28 | v1.0 | 首版：5 个安全原语 + 4 个 service + 3 个路由 + get_current_user 真实实现 |
| 2026-10-28 | v1.1 | W2 实现后回填：`max_age` 可空、`change_password` 收 `user_id`、`CurrentUser` 加 `display_name`；补第 7 节 W2 实现说明 |
| 2026-12-30 | v1.2 | Stage 3 移动端双端认证扩展：`deps.get_current_user` 支持 `Authorization: Bearer` 优先解析、`deps.require_csrf` 对有效 Bearer 自动豁免、`login`/`register_with_invite` 支持 `issue_bearer`/`X-Client-Platform: mobile` 返回 `access_token`、补齐 `logout` 无状态令牌擦除口径 |
