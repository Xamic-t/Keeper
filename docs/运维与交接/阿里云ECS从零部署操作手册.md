# Keeper · 阿里云 ECS 从零部署操作手册

> 适用版本：**v1.5.0**  
> 当前已购实机：**阿里云 ECS · 华北2（北京）· `ecs.e-c1m1.large`（2 核 2G · 40G ESSD Entry · 100Mbps 按流量计费 · 1 年包年包月 · Ubuntu · 学生券后 ¥0.00）**  
> 推荐拓扑：**单机全栈（`docker-compose.yml` + `docker-compose.2g.yml` 轻量化覆写，跑 `db + app + scheduler + web/Caddy`）**

---

## 0. 你这台已购 2 核 2G 机器的「专属快速上手路线」

你已购买 **Ubuntu + 2核2G + 国内北京（待备案）**，直接照下面 4 段命令即可在 10 分钟内跑通纯 IP 体验，所有内存限额原因见 [工程演进与架构决策日志.md](../工程治理/工程演进与架构决策日志.md)（ADR-014）。

### ① 连接服务器
推荐直接点阿里云控制台实例右侧 **「远程连接 → Workbench」** 免装客户端登录，或在自己 Mac 终端运行：
```bash
ssh root@你的公网IP
```

### ② 一次性初始化（加 2G Swap + 安装 Git 与 Docker）
> Ubuntu 使用 `apt-get` 安装（推荐官方阿里云镜像源加速）：
```bash
# 1. 加 2G Swap（防止构建镜像峰值或偶发高峰 OOM）
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
free -h

# 2. 安装 Git 与 Docker（阿里云镜像源加速）
apt-get update && apt-get install -y ca-certificates curl git
curl -fsSL https://get.docker.com | sh -s -- --mirror Aliyun
systemctl enable --now docker
docker compose version
```

### ③ 私有仓库拉取代码（推荐只读 Deploy Key）+ 写 `.env`
如果 GitHub 仓库是**私有（未开源）**，不要在服务器上放账号密码，用**只读 Deploy Key** 最安全：
```bash
# 1. 在服务器上生成一把部署专用 SSH 公钥（一路回车即可）
ssh-keygen -t ed25519 -C "keeper-aliyun-deploy" -f ~/.ssh/id_ed25519 -N ""
cat ~/.ssh/id_ed25519.pub
# → 复制输出的一整行，去 GitHub 仓库 Settings → Deploy keys → Add deploy key 粘贴保存（不勾 Allow write access）

# 2. 拉取私有仓库代码
mkdir -p /opt && cd /opt
git clone git@github.com:Xamic-t/Keeper.git keeper
cd /opt/keeper

# 3. 在服务器上现场生成强随机密钥（不要发到聊天里）
python3 - <<'PY'
import secrets
print("DB_PASSWORD=" + secrets.token_urlsafe(24))
print("APP_DB_PASSWORD=" + secrets.token_urlsafe(24))
print("SECRET_KEY=" + secrets.token_urlsafe(32))
print("BACKUP_PASSPHRASE=" + secrets.token_urlsafe(24))
PY

cp .env.example .env && chmod 600 .env
nano .env
# 填入：APP_ENV=prod、COOKIE_SECURE=false（纯 IP HTTP 过渡用）、DB_PASSWORD、APP_DB_PASSWORD、SECRET_KEY、DEEPSEEK_API_KEY、EMBEDDING_API_KEY
```

### ④ 使用 2 核 2G 轻量化覆写 + 纯 IP 网关一键启动
```bash
cd /opt/keeper
# 备案前用纯 IP 网关 Caddyfile.ip 临时替换挂载（备案完成后改回 Caddyfile）
cp Caddyfile Caddyfile.https.bak
cp Caddyfile.ip Caddyfile

# 叠加 docker-compose.2g.yml（全链路内存限额 1524m + Harness 1进程/堆256m + Postgres 128m）
docker compose -f docker-compose.yml -f docker-compose.2g.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.2g.yml exec -T app uv run --no-sync alembic upgrade head
docker compose -f docker-compose.yml -f docker-compose.2g.yml exec -T app uv run --no-sync python scripts/seed_catalog.py

# 查看 4 容器健康与真实内存占用
docker compose ps
docker stats --no-stream --format "table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}"
docker compose logs app | grep "runtime posture" | tail -n 1
```
> **安全组记得**：阿里云控制台 → 安全组 → 入方向只放行 **`22` 和 `80`**（备案上域名后再放行 **`443`**），**严禁放行 `5432` 和 `8000`**。  
> **费用预警记得**：带宽是 **按流量 ¥0.80/GB**，去阿里云「费用中心 → 费用预警」设一条「自付超过 ¥10 短信提醒」。  
> **建 Owner 账号**：按下面第 **4.3 节** 命令执行即可。

### ⑤ 未来 ICP 备案完成后，30 秒切回正式 HTTPS 域名
```bash
cd /opt/keeper
cp Caddyfile.https.bak Caddyfile
# 编辑 Caddyfile 把 yourdomain.com 换成已备案域名
# 编辑 .env 删掉 COOKIE_SECURE=false（恢复默认 true）
nano Caddyfile .env
docker compose -f docker-compose.yml -f docker-compose.2g.yml up -d web app
```

### ⑥ 可选自动化：本地 `git push origin main` → 阿里云自动拉代码上线（CI/CD）
已内置或可按如下方式启用 GitHub Actions 自动部署（私有仓库同样免费可用）：
1. 在 GitHub 仓库 **Settings → Secrets and variables → Actions** 中添加 3 个 Secret：
   - `ECS_HOST`：服务器公网 IP
   - `ECS_USER`：`root`
   - `ECS_SSH_KEY`：服务器允许登录的私钥内容（建议单独生成一把部署钥匙放进服务器 `~/.ssh/authorized_keys`）
2. 每次你在本地 `git push origin main`，GitHub Actions 自动通过 SSH 连上阿里云执行：
   `git pull origin main` → `docker compose -f docker-compose.yml -f docker-compose.2g.yml up -d --build` → `alembic upgrade head` → 健康检查。
3. 提醒：国内服务器直连 GitHub SSH (`22`) 偶尔慢，如卡顿可改走 `ssh.github.com:443` 或先手动在服务器 `git pull`。

---

## 先答最关键的架构问题：前端要不要放 Vercel / Cloudflare？

**强烈不建议拆到 Vercel / Cloudflare Pages，直接用仓库自带的 Caddy 容器同机托管前端最稳、最快、零踩坑。** 原因有 4 条硬技术事实：

| 对比项 | 阿里云后端 + Vercel / CF 前端（踩坑多） | 全放一台阿里云 ECS（Caddy 托管前端 + 反代 `/api/*`，推荐） |
|---|---|---|
| **Cookie & CSRF 认证** | Keeper 用 `HttpOnly session` + `SameSite=Lax` + JS 读 `csrf` Cookie，且 `prod` 关闭 CORS；跨站部署会直接触发 **登录态丢失 / 403 CSRF**，必须大改 Cookie Domain 与 CORS | **天然同域**，代码一行不改，安全边界最紧 |
| **大文件上传限制** | Vercel 代理/函数硬卡 **4.5 MB** 请求体，直接打死 Keeper 的 **8 MB 截图**和 **10 MB 语音** | Caddy 直通无 4.5 MB 限制 |
| **SSE 流式助理对话** | 助理 Harness 冷启动/多步工具推理需要 20–60 秒长连接 SSE，Vercel/CF 代理极易触发超时断流或缓冲卡顿 | Caddy 直反代 `app:8000`，流式毫秒级透传 |
| **国内访问速度与成本** | `*.vercel.app` / `*.pages.dev` 在国内被墙或极慢；绑自定义域名后流量绕海外回阿里云，多 200–400ms 延迟 | 国内直连 **20–40ms**；Caddy 托管静态 Vue 包仅占 **~15 MB 内存**，几乎零 CPU 开销 |

> 仓库里的 [docker-compose.yml](../../docker-compose.yml) 和 [frontend/Dockerfile](../../frontend/Dockerfile) 已经配好自动构建静态前端并交由 `caddy:2-alpine` 托管。

---

## 第 0 步：买服务器时怎么选（避坑清单）

1. **规格**：阿里云 ECS（或轻量应用服务器）**2 核 4G**、系统盘 **40–60 GB ESSD**、带宽 **3–5 Mbps**（或按流量计费，私域个人/小圈子前期按流量极省钱）。
2. **镜像**：选 **Ubuntu 24.04 LTS 64 位**（最省心）。
3. **地域选择（很关键）**：
   - **国内地域（杭州/上海/北京等）**：国内访问最快，但绑定正式域名走 80/443 **必须先完成 ICP 备案**（通常 10–20 天）；未备案前只能先用 IP 临时体验。
   - **中国香港地域**：**免 ICP 备案**，域名解析过来 5 分钟直接出 HTTPS 证书；国内直连延迟约 50–90ms，同样可以正常调用 DeepSeek / 硅基流动 / 通义千问 API。
4. **登录方式**：下单时顺手设置好 **root 密码** 或绑定 **SSH 密钥对**。

---

## 第 1 步：买到服务器后先做 4 件事（控制台 + 初始化）

### 1.1 配置阿里云安全组（防火墙）
打开阿里云控制台 → **云服务器 ECS → 安全组 → 配置规则 → 入方向**：
- ✅ 放行 **22**（SSH，建议只对自己的 IP 放行）
- ✅ 放行 **80**（HTTP，Caddy 自动续签证书与跳 HTTPS 用）
- ✅ 放行 **443**（HTTPS，正式访问入口）
- ❌ **绝对不要放行 5432（PostgreSQL）和 8000（FastAPI）到公网！**

### 1.2 SSH 连上服务器
```bash
ssh root@你的服务器公网IP
```

### 1.3 给 2 核 4G 机器加 2 GB Swap（防构建镜像或 Harness 峰值 OOM）
```bash
fallocate -l 2G /swapfile
chmod 600 /swapfile
mkswap /swapfile
swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
free -h
```

### 1.4 安装 Git、Docker 与 Docker Compose 插件
```bash
apt-get update && apt-get install -y ca-certificates curl git ufw

# 安装 Docker 官方包（国内机器可用阿里云镜像源加速）
curl -fsSL https://get.docker.com | sh -s -- --mirror Aliyun
systemctl enable --now docker
docker compose version
```

> 若拉镜像较慢，可配置 Docker 镜像加速（写入 `/etc/docker/daemon.json` 后 `systemctl restart docker`）。

---

## 第 2 步：拉取代码并配置生产 `.env`

### 2.1 克隆仓库到 `/opt/keeper`
```bash
mkdir -p /opt && cd /opt
git clone https://github.com/Xamic-t/Keeper.git keeper
cd /opt/keeper
```

### 2.2 生成强随机密钥（直接在服务器上生成，不要明文发到聊天里）
```bash
python3 - <<'PY'
import secrets
print("DB_PASSWORD=" + secrets.token_urlsafe(24))
print("APP_DB_PASSWORD=" + secrets.token_urlsafe(24))
print("SECRET_KEY=" + secrets.token_urlsafe(32))
print("BACKUP_PASSPHRASE=" + secrets.token_urlsafe(24))
PY
```

### 2.3 复制并填写 `.env`
```bash
cp .env.example .env
chmod 600 .env
nano .env
```
重点核对并填入以下关键项：
```dotenv
# 正式 HTTPS 域名上线设为 prod；纯 IP 无 HTTPS 临时试跑先设 dev（原因见第 3 步）
APP_ENV=prod

# 数据库两个密码必须不同（应用角色 keeper_app 强制受 RLS 约束）
DB_PASSWORD=<上面生成的第一个强密码>
APP_DB_PASSWORD=<上面生成的第二个强密码>

# 会话签名密钥（≥32 位强随机串，绝不留 change-me）
SECRET_KEY=<上面生成的第三个强密码>

# 模型与检索密钥（按你实际持有的 Key 填写）
DEEPSEEK_API_KEY=<你的 DeepSeek Key>
EMBEDDING_API_KEY=<你的硅基流动 Key（同源自动复用给语音 ASR）>
DASHSCOPE_API_KEY=<可选：通义千问备通道 Key>
```

### 2.4 生产收紧：不要把 5432 映射到宿主机
确认 [docker-compose.yml](../../docker-compose.yml) 中 `db` 服务的 `ports:` 仅绑定 `127.0.0.1:5432:5432`（安全组未放行外网，外网无法直连；如需极致收紧可直接注释掉 `ports:` 两行）。

---

## 第 3 步：配置域名与 `Caddyfile`（两种模式二选一）

### 模式 A · 有域名（已备案，或香港服务器免备案）—— 强烈推荐
1. 去域名控制台（阿里云万网 / 腾讯云 / Cloudflare）添加一条 **A 记录**：
   - 主机记录：`keeper`（或 `@`） → 记录值：`你的服务器公网IP`
2. 修改 `/opt/keeper/Caddyfile` 第 4 行，把 `yourdomain.com` 换成你的真实域名：
   ```caddyfile
   keeper.你的域名.com {
       ...
   }
   ```
3. 确认 `.env` 中 `APP_ENV=prod`（开启 `Secure` Cookie、关闭 `/docs` 与 `/openapi.json`）。Caddy 启动后会自动向 Let's Encrypt 申请 HTTPS 证书并自动续期，无需手动配 certbot。

### 模式 B · 暂时没域名，只想先用 `http://公网IP` 跑通测试
> ⚠️ **极易踩的坑**：Keeper 在 `APP_ENV=prod` 下会给登录 Cookie 加 `Secure` 属性（浏览器只在 HTTPS 下发送）。如果暂时走纯 `http://IP`，必须同时做两件事：
1. `.env` 里临时设为 `APP_ENV=dev`（等域名到位切 HTTPS 后立刻改回 `APP_ENV=prod`）；
2. 修改 `/opt/keeper/Caddyfile`，把首行 `yourdomain.com {` 临时改为 `:80 {`，并临时注释掉 `Strict-Transport-Security` 那一行。

---

## 第 4 步：一键预检、部署、建 Owner 账号与验收

### 4.1 上线前预检（有 ❌ 项先修再起）
```bash
cd /opt/keeper
./scripts/preflight_deploy.sh
```
> 若走模式 B（纯 IP 临时测试），`preflight` 会提示域名占位，确认已知后直接进入 4.2。

### 4.2 一键部署（拉镜像 → 构建前后端 → 起 4 容器 → 迁移 `0032` → 灌知识库 → 健康检查）
```bash
cd /opt/keeper
./deploy.sh --build
```
首次构建（下载基础镜像 + `uv sync` + 安装 `dsh` Harness + 构建 Vue 前端）大约需要 **3–6 分钟**，耐心等待看到：
```text
部署完成：API（含 Harness）+ scheduler + web 都在运行。
```

### 4.3 创建你的第一个 Owner 管理员账号
```bash
docker compose exec -T app uv run --no-sync python - <<'PY'
from sqlalchemy import create_engine, text
from app.config import settings
from app.core.security import hash_password

USERNAME = "Admin"          # 改成你想用的管理员登录名
PASSWORD = "请替换为至少12位强密码"
DISPLAY  = "主理人"

engine = create_engine(settings.database_url_migrate)
with engine.begin() as conn:
    conn.execute(text("""
        INSERT INTO users (username, password_hash, display_name, role, is_active,
                           failed_attempts, keep_original_images)
        VALUES (:u, :h, :d, 'owner', true, 0, true)
        ON CONFLICT (username) DO UPDATE
        SET password_hash = EXCLUDED.password_hash, role = 'owner', is_active = true
    """), {"u": USERNAME, "h": hash_password(PASSWORD), "d": DISPLAY})
print("Owner 账号创建成功:", USERNAME)
PY
```

### 4.4 核验服务状态与日志态势
```bash
# 查看 4 个容器均为 Up (healthy)
docker compose ps

# 核验启动安全态势日志（应看到 worker_mode=single、rls_role=keeper_app）
docker compose logs app | grep "runtime posture" | tail -n 3

# 核验健康接口
curl -fsS https://你的域名/api/health   # 纯 IP 模式用 http://你的IP/api/health
```
打开浏览器访问 `https://你的域名`（或 `http://你的IP`），用上面建的 Owner 账号登录 → 进入 `/admin` 检查「系统」页签与队列状态 → 建议再在 `/admin` 建一个普通 `member` 账号用于日常私域业务使用。

---

## 第 5 步：配置每日自动加密备份（上线当天必做）

```bash
crontab -e
```
加入一行（每天凌晨 03:30 自动加密备份并清理 30 天前旧备份）：
```cron
30 3 * * * cd /opt/keeper && BACKUP_PASSPHRASE='替换为第2步生成的强备份口令' ./backup.sh >> /var/log/keeper-backup.log 2>&1
```
随时手动跑一次验证备份可恢复：
```bash
cd /opt/keeper && ./backup.sh
./backend/scripts/verify_backup.sh "$(ls -t backup/keeper-*.sql | head -1)"
```

---

## 第 6 步：日常发版更新命令（以后你改代码后怎么更新线上）

```bash
cd /opt/keeper
./backup.sh                       # 1. 发版前留一份快照
git pull origin main              # 2. 拉取最新代码
./deploy.sh                       # 3. 重建并无缝更新（自动跑 alembic 迁移与健康检查）
```

---

## 附录：如果后续真的坚持要把前端拆到 Cloudflare Pages

仅在带宽成本极高时才需要考虑（Vercel 因 4.5MB 上传上限与长 SSE 截断不适合 Keeper），且必须同时满足 4 个改造条件：
1. 绑定**同根二级域名**：前端 `app.你的域名.com`（CF Pages）+ 后端 `api.你的域名.com`（阿里云 Caddy HTTPS）；
2. 修改后端 Cookie 设置增加 `domain=".你的域名.com"`，并在 `main.py` 将 `allow_origins` 精确放行 `https://app.你的域名.com`；
3. 前端 [client.ts](../../frontend/src/api/client.ts) 与构建环境变量支持 `VITE_API_BASE=https://api.你的域名.com/api`；
4. 所有图片/导出下载链接同步切换为完整后端域名。

在当前私域小规模阶段，**单机阿里云 ECS + Caddy 同域托管**是最省心、延迟最低、最安全的唯一推荐方案。
