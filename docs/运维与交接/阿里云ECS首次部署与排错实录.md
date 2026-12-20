# Keeper v1.0.6 阿里云 ECS 首次部署与排错实录

- **日期**：2026-12-19
- **目标环境**：阿里云 ECS 华北2（北京）· `ecs.e-c1m1.large`（2 核 2G · 40G ESSD Entry · 100Mbps 按流量计费 · Ubuntu 24.04 Noble）
- **公网 IP**：`8.156.80.237`（ICP 备案前纯 HTTP 过渡态）
- **仓库与版本**：`git@github.com:Xamic-t/Keeper.git`（branch `main`，初始部署 commit `04f34d6`，排查中修复推送 `a074136`，版本 `v1.0.6`〔原内部 `v1.5.0`〕）
- **部署架构**：单机 Docker Compose 全栈叠加 2G 轻量化覆写（`docker compose -f docker-compose.yml -f docker-compose.2g.yml up -d --build`）
- **安全基线**：
  - 密钥/密码/API Key 全部在服务器现场生成或本地终端手填，不经聊天工具；`.env` 权限 `chmod 600`
  - `DB_PASSWORD` 与 `APP_DB_PASSWORD` 互异，`SECRET_KEY` 为 48 位强随机串
  - 阿里云安全组入方向仅放行 `22`、`80`（严禁放行 `5432`、`8000`；`443` 待备案切 HTTPS 后开启）
  - 私有仓库拉取使用服务器专用只读 GitHub Deploy Key

---

## 一、部署流程总览

1. **Ubuntu 初始化**：配置 `2G Swap`（`vm.swappiness=10`），安装 Git `2.43.0`、Docker `29.10.2`（`build 57d3ebd`）、Docker Compose `v5.8.1`（阿里云镜像源）。
2. **只读 Deploy Key 与代码克隆**：在 ECS 生成 `/root/.ssh/keeper_deploy`（ed25519），添加至 GitHub 仓库 `Settings -> Deploy keys`（只读），验证 `github.com:22` 直连正常后克隆至 `/opt/keeper`。
3. **环境变量配置**：从 `.env.example` 生成 `/opt/keeper/.env`，通过 `python3` 现场写入随机 `SECRET_KEY`（48 位）、`DB_PASSWORD`、`APP_DB_PASSWORD` 并同步 `DATABASE_URL` / `DATABASE_URL_MIGRATE`，开启 `APP_ENV=prod` 与 `COOKIE_SECURE=false`，设权限 `600`，手动在终端通过 `nano` 填入 `DEEPSEEK_API_KEY` 与 `EMBEDDING_API_KEY`。
4. **Caddy 切换与全栈构建**：备份 `Caddyfile` 为 `Caddyfile.https.bak`，复制 `Caddyfile.ip` 覆盖 `Caddyfile`；配置国内 Docker 镜像加速源后拉取并构建 4 个容器镜像。
5. **数据库权限修补、迁移与种子导入**：拉取 `a074136` 修复 `db/init-keeper-app.sh`，补齐 `keeper_app` 权限，启动全部 4 个容器，执行 Alembic 迁移至 `0032 (head)`，修复挂载遮蔽后导入 96 条礼赠知识卡并完成向量化。
6. **上线验收与建号**：验证 `ps`、`stats`、`runtime posture`、`/api/health` 全部通过；在容器内创建首个 `owner` 账号 `Admin`。

---

## 二、遇到的问题、排查过程与解决方案

### 问题 1：Docker 安装脚本看似卡死（第 1 步）

- **现象与终端输出**：
  ```text
  + sh -c DEBIAN_FRONTEND=noninteractive apt-get -y -qq install docker-ce docker-ce-cli containerd.io docker-compose-plugin docker-ce-rootless-extras docker-buildx-plugin docker-model-plugin >/dev/null
  ```
  画面停在此行，无进度条也未回到命令行提示符。
- **排查方式**：观察末尾无 shell 提示符（`root@...:~#`），确认进程仍在运行而非结束。
- **根因分析**：Docker 安装脚本使用了 `-qq` 和 `>/dev/null` 静默输出，后台正在下载并解压软件包。
- **解决方案**：耐心等待约 1～2 分钟待提示符恢复，再执行：
  ```bash
  systemctl enable --now docker
  free -h && git --version && docker --version && docker compose version
  ```
  确认 `Swap: 2.0Gi` 及各工具版本号均正常。

---

### 问题 2：通过 `tmux` 远程发送 `git clone` 时命令被吞与串行（第 2 步）

- **原样报错**：
  ```text
  root@iZ2vcgmkvjp3j0l75liuqeZ:~# echo '/swapfile none swap sw 0 0' >> /etc/fstabgit clone -b main git@github.com:Xamic-t/Keeper.git /opt/keeper && cd /opt/keeper && git log -1 --oneline && ls -la .env* Caddyfile* docker-compose*; touch /tmp/step2_done
  -bash: cd: /opt/keeper: No such file or directory
  ```
- **排查方式**：通过 `tmux capture-pane` 回看完整窗口历史，发现上一条 `ssh -T git@github.com` 退出前就发送了 `git clone` 导致被吞；随后重发时，提示符上残留了一段未回车的旧命令 `echo '/swapfile none swap sw 0 0' >> /etc/fstab`，新指令被直接拼接在后面，误创建了 `/etc/fstabgit`。
- **根因分析**：向交互式 `tmux` 面板注入按键流时，未确保前一命令已完全退出且输入行已清空。
- **解决方案**：删除误生成的 `/etc/fstabgit`，在干净提示符下重新执行 `git clone -b main git@github.com:Xamic-t/Keeper.git /opt/keeper`，以 `2.78 MiB/s` 成功克隆并核对 commit `04f34d6`。

---

### 问题 3：北京 ECS 直连 Docker Hub 拉取镜像超时（第 4 步）

- **原样报错**：
  ```text
  [+] up 1/1
   ✘ Image pgvector/pgvector:pg17 Error failed to resolve reference "docker.io/p...  30.0s
  Error response from daemon: failed to resolve reference "docker.io/pgvector/pgvector:pg17": failed to do request: Head "[https://registry-1.docker.io/v2/pgvector/pgvector/manifests/pg17](https://registry-1.docker.io/v2/pgvector/pgvector/manifests/pg17)": dial tcp 128.242.245.244:443: i/o timeout
  ```
- **排查方式**：直接从报错定位到 `registry-1.docker.io:443` 连接超时，同时检查 `backend/Dockerfile` 与 `frontend/Dockerfile`，确认共需拉取 5 个 Docker Hub 镜像（`pgvector/pgvector:pg17`、`node:22-slim`、`python:3.13-slim`、`node:22-alpine`、`caddy:2-alpine`）。
- **根因分析**：国内 ECS 默认无 Docker 镜像加速配置，无法直连海外 Docker Hub。
- **解决方案**：写入 `/etc/docker/daemon.json` 配置国内可用镜像加速源并重启 Docker：
  ```json
  {
    "registry-mirrors": [
      "[https://docker.1ms.run](https://docker.1ms.run)",
      "[https://docker.xuanyuan.me](https://docker.xuanyuan.me)",
      "[https://docker.m.daocloud.io](https://docker.m.daocloud.io)"
    ]
  }
  ```
  ```bash
  systemctl daemon-reload && systemctl restart docker
  docker info | grep -A 5 'Registry Mirrors'
  ```
  重跑 `docker compose -f docker-compose.yml -f docker-compose.2g.yml up -d --build` 后，`pgvector/pgvector:pg17` 25.1s 拉取完成，前端（`keeper-web`）与后端（`keeper-app`、`keeper-scheduler`）镜像全部构建成功。

---

### 问题 4：`db/init-keeper-app.sh` 漏传 `psql` 变量导致 `keeper-db-1` 首启失败（仓库真实 Bug，第 4 步）

- **原样报错**：
  - Compose 输出：
    ```text
    ✘ Container keeper-db-1        Error dependency db failed to start                 4.7s
    ✘ Container keeper-scheduler-1 not started: condition "service_healthy" of se...   0.1s
    ✘ Container keeper-app-1       not started: condition "service_healthy" of se...   0.1s
    ✘ Container keeper-web-1       not started: condition "service_healthy" of se...   0.1s
    dependency failed to start: container keeper-db-1 is unhealthy
    ```
  - `docker compose logs db` 输出：
    ```text
    /usr/local/bin/docker-entrypoint.sh: sourcing /docker-entrypoint-initdb.d/init-keeper-app.sh
    CREATE ROLE
    2026-12-19 08:31:53.134 UTC [60] ERROR:  syntax error at or near ":" at character 27
    2026-12-19 08:31:53.134 UTC [60] STATEMENT:  GRANT CONNECT ON DATABASE :"POSTGRES_DB" TO keeper_app;
    ERROR:  syntax error at or near ":"
    LINE 1: GRANT CONNECT ON DATABASE :"POSTGRES_DB" TO keeper_app;
                                      ^
    ```
- **排查方式**：执行 `docker compose logs --tail=60 db` 抓到 SQL 语法错，再 `cat -n /opt/keeper/db/init-keeper-app.sh` 逐行核对第 11～33 行。
- **根因分析**：
  1. **主故障（Line 12–17）**：单引号 heredoc `<<'EOSQL'` 中使用了 `psql` 标识符插值语法 `:"POSTGRES_DB"`，但调用 `psql` 时只传了 `-v app_password="$APP_DB_PASSWORD"`，**漏传了 `-v POSTGRES_DB="$POSTGRES_DB"`**。`psql` 不会自动展开 Shell 环境变量，导致字面量 `:"POSTGRES_DB"` 被直接发给 PostgreSQL 报错；脚本因 `set -e` 和 `ON_ERROR_STOP=1` 在刚建完 `keeper_app` 后异常退出，容器首启崩溃被标为 `unhealthy`。
  2. **隐蔽坑 2（Line 18）**：业务库 `"$POSTGRES_DB"` 缺少 `GRANT USAGE ON SCHEMA public TO keeper_app;`。
  3. **隐蔽坑 3（Line 24）**：检测 `keeper_test` 存在性的 `psql -tAc` 漏了 `--username "$POSTGRES_USER" --dbname "$POSTGRES_DB"`（容器默认用户是 `keeper` 而非 `postgres`）。
- **解决方案**：
  1. 上游仓库修复上述 3 处并推送至 `origin/main`（commit `a074136`）。
  2. 服务器拉取最新代码，并在已初始化的 `db` 容器内幂等补齐 `keeper_app` 角色与权限：
     ```bash
     cd /opt/keeper
     git checkout -- db/init-keeper-app.sh && git pull origin main
     docker compose -f docker-compose.yml -f docker-compose.2g.yml exec -T db sh -c '
     psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
       -v app_password="$APP_DB_PASSWORD" \
       -v POSTGRES_DB="$POSTGRES_DB" <<'\''EOSQL'\''
     SELECT format('\''CREATE ROLE keeper_app LOGIN PASSWORD %L'\'', :'\''app_password'\'')
     WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '\''keeper_app'\'')
     \gexec
     GRANT CONNECT ON DATABASE :"POSTGRES_DB" TO keeper_app;
     GRANT USAGE ON SCHEMA public TO keeper_app;
     EOSQL
     '
     ```
  3. 验证 `SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname='keeper_app';` 返回 `f | f`，随后 `up -d` 全部 4 个容器正常启动，Alembic `d0a58eb7fdfe -> 0032` 全部 32 个版本迁移通过。

---

### 问题 5：数据卷挂载遮蔽 `gift_catalog.json` 导致种子导入失败（仓库部署坑，第 4 步）

- **原样报错**：
  ```text
  Traceback (most recent call last):
    File "/app/scripts/seed_catalog.py", line 163, in <module>
      asyncio.run(main())
    ...
    File "/app/scripts/seed_catalog.py", line 41, in load_catalog_items
      raw = json.loads(path.read_text(encoding="utf-8"))
  FileNotFoundError: [Errno 2] No such file or directory: '/app/data/gift_catalog.json'
  ```
- **排查方式**：在宿主机执行 `find /opt/keeper -name "gift_catalog.json" -ls`，确认文件实际存在于 `/opt/keeper/backend/data/gift_catalog.json`（30,043 bytes），再对照 `docker-compose.yml` 的 `volumes` 挂载配置。
- **根因分析**：`backend/Dockerfile` 通过 `COPY backend/ ./` 将 `gift_catalog.json` 打进了镜像的 `/app/data/` 目录；但 `docker-compose.yml` 将宿主机空目录 `./data` 挂载到了 `/app/data`（`- ./data:/app/data`），运行期直接遮蔽了镜像中原有的 `/app/data/gift_catalog.json`。
- **解决方案**：
  - **现场解决**：将文件复制到挂载目录后重跑导入：
    ```bash
    cp /opt/keeper/backend/data/gift_catalog.json /opt/keeper/data/gift_catalog.json
    docker compose -f docker-compose.yml -f docker-compose.2g.yml exec -T app uv run --no-sync python scripts/seed_catalog.py
    ```
    输出验证成功：
    ```text
    读取知识卡：96 条（/app/data/gift_catalog.json）
    embedding.available: True
    完成：新增 96 / 更新 0 / 跳过 0；库内合计 96 条（带向量 96 条）
    ```
  - **仓库长期改进建议**：将只读种子文件移出运行时上传卷目录（例如放到 `backend/seed/gift_catalog.json` 并更新 `seed_catalog.py` 路径），避免被 `./data:/app/data` 遮蔽。

---

### 问题 6：浏览器首次访问公网 IP 返回 `502 Bad Gateway`（第 5 步后）

- **现象**：用户浏览器访问 `http://8.156.80.237` 返回 `502 Bad Gateway`。
- **排查方式**：
  1. 在 ECS 本机执行 `docker compose ps`、`curl -i http://127.0.0.1/`、`curl -i http://127.0.0.1/api/health`，均返回 **`HTTP/1.1 200 OK`**。
  2. 查看 `docker compose logs --tail=25 web` 与 `docker compose logs --tail=25 app`，确认**没有任何 502 报错，且没有任何外部公网请求到达 Caddy**。
- **根因分析**：服务端完全正常，请求未到达 ECS。`502` 来自客户端链路：
  1. **本机代理/梯子回源失败**（Clash / Surge 等代理节点访问国内新购公网 IP 的 80 端口失败或超时，由代理软件自身返回 `502 Bad Gateway`）；
  2. 或**阿里云安全组入方向未放行 `TCP 80`**（直连表现超时，经代理时代理返回 502）。
- **解决方案**：关闭代理（或将 `8.156.80.237` 加入直连绕过列表）并确认安全组入方向放行 `TCP 80` 后，浏览器成功加载登录页（`app` 日志于 `16:52:55` 收到 `GET /api/auth/me -> 401`）。

---

### 问题 7：登录页输入密码不跳转，输错也无密码错误提示（待浏览器端进一步确认）

- **现象**：打开 `http://8.156.80.237` 登录页后，输入账号密码点击登录不跳转；故意输错密码也没有弹出任何“密码错误”提示。
- **排查方式（纯只读排查，未做改动）**：
  1. 查数据库 `users` 表：
     ```text
      id | username | role  | is_active | failed_attempts
     ----+----------+-------+-----------+-----------------
       1 | Admin    | owner | t         |               0
     ```
     账号已创建且可用，但 **`failed_attempts` 仍为 `0`**。
  2. 查后端 `app` 容器日志：仅在 `16:52:55`（`08:52:55 UTC`）收到一条 `GET /api/auth/me -> 401`，**之后没有任何 `POST /api/auth/login` 请求到达后端**。
  3. 核对前端源码 `frontend/src/views/LoginView.vue`、`frontend/src/ui/KInput.vue`、`frontend/src/ui/KButton.vue`、`frontend/src/stores/auth.ts`、`frontend/src/api/client.ts`：
     - 只要 `fetch('/api/auth/login')` 实际发出，任何 HTTP 错误（401/500/502）或网络异常都会进入 `LoginView.vue` 第 61–67 行的 `catch` 块并设置 `error.value` 渲染红色提示框，绝不会静默无反应。
- **根因分析（前端请求未发出）**：
  1. **最大嫌疑 — 触发 `LoginView.vue:35` 静默返回**：
     ```ts
     if (!username.value.trim() || !password.value) return
     ```
     该分支判定任一字段为空时**直接静默 `return`，无任何 UI 提示**。由于 `KInput.vue` 仅绑定了 `@input`（未绑定 `@change`），在浏览器密码管理器自动填充未触发 `input` 事件、或漏填账号栏时，Vue 状态仍为空字符串，导致点登录毫无反应。
  2. **次要可能**：前端页面存在 JS 运行时报错或静态资源未加载完整导致事件未绑定；或请求卡在本地代理尚未到 `client.ts` 的 30 秒超时阈值。
- **定位与验证步骤（浏览器 DevTools）**：
  - 按 `Cmd + Option + I` 打开开发者工具 → 切到 **Network** 勾选 Preserve log → 点击登录观察是否发出 `POST /api/auth/login` 及状态码；同时检查 **Console** 是否有红色报错。
  - 若确认是空值静默或自动填充问题，后续建议在 `LoginView.vue:35` 补充明确表单提示，并在 `KInput.vue` 同时监听 `@change`。

---

## 三、第 5 步上线验收快照（2026-12-19 16:42）

| 检查项 | 实际结果 | 状态 |
| --- | --- | --- |
| 容器运行状态 | `db` (healthy)、`app` (healthy)、`scheduler` (Up)、`web` (Up) | 通过 |
| 内存占用（总上限 1,524 MiB） | `app` 163.7M/820M · `scheduler` 105.3M/220M · `db` 62.1M/420M · `web` 46.26M/64M（合计 ~377 MiB） | 通过 |
| Runtime Posture | `worker_mode=single app_env=prod rls_role=keeper_app docs_enabled=False openapi_enabled=False secure_cookie=False harness_enabled=True harness_max_procs=1 harness_prewarm=False harness_heap_mb=256 db_pool=5+5 bg_concurrency=2` | 通过 |
| 健康检查 `/api/health` | `HTTP/1.1 200 OK`，`database: ok`，安全响应头完整且无 HSTS | 通过 |
| 数据库迁移 | Alembic 全部 32 个版本升至 `0032 (head)` | 通过 |
| 知识库种子与向量 | 96 条全部导入且带向量（`embedding.available: True`） | 通过 |
| 首个 Owner 账号 | `Admin`（`role=owner, is_active=true`）已写入数据库 | 通过 |

---

## 四、剩余收尾与后续优化清单

1. **收回临时 SSH 权限**（部署结束后在 ECS 执行）：
   ```bash
   sed -i '/gemini-ecs-temp/d' /root/.ssh/authorized_keys
   ```
2. **配置每日 `03:30` 自动加密备份 `crontab`**：在服务器现场生成强备份口令并离线留存一份，写入 `crontab` 定时执行 `./backup.sh` 并手跑一次 `./backend/scripts/verify_backup.sh` 验证可恢复性。
3. **仓库代码优化**：
   - 将 `backend/data/gift_catalog.json` 移出数据卷挂载路径（如 `backend/seed/`）。
   - 优化 `LoginView.vue:35` 空值提示与 `KInput.vue` 自动填充兼容性。
4. **ICP 备案通过后切 HTTPS**：
   - 阿里云安全组入方向放行 `443`。
   - 恢复 `Caddyfile.https.bak` 为 `Caddyfile` 并填入正式域名。
   - 删除 `/opt/keeper/.env` 中的 `COOKIE_SECURE=false` 并重启 `app` 与 `web`。
