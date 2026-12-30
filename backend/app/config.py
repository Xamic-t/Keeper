"""应用配置。所有配置从环境变量或 .env 读取，代码里不出现硬编码。"""

from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

# 项目根目录的 .env（backend/app/config.py → 上三层）
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """全局配置。字段名小写，对应环境变量的大写形式。"""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        env_ignore_empty=True,
    )

    # ---- 应用 ----
    app_name: str = "向上管理"
    app_env: str = "dev"
    app_version: str = "1.3.0"

    # ---- 数据库 ----
    # 应用运行时使用：普通角色（NOSUPERUSER NOBYPASSRLS），受 RLS 约束。
    # 默认从 APP_DB_PASSWORD 拼 keeper_app；不要在这里写 owner 账号。
    database_url: str | None = None
    # 迁移专用：owner 角色，需要 DDL 权限；默认从 DB_PASSWORD 拼 keeper。
    # compose 里必须显式覆盖成 db 主机名，见 docker-compose.yml 的 app.environment。
    database_url_migrate: str | None = None
    # 建库 owner 密码（仅用于拼迁移连接串；compose 的 db 服务也读这个变量）
    db_password: SecretStr = SecretStr("keeper")
    # 应用连接角色 keeper_app 的密码
    app_db_password: SecretStr = SecretStr("keeper")
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_pool_recycle: int = 1800
    db_pool_timeout: int = 15
    # 后台抽取/异步刷新并发护栏上限，避免多用户同时投喂占满数据库连接池
    bg_task_concurrency: int = Field(default=4, ge=1, le=32)
    # 打印 SQL（会带出插入的数据，默认关闭）
    db_echo: bool = False

    # ---- 安全 ----
    # 会话签名密钥：没有默认值。忘了配会在启动时直接失败，而不是 silently 用弱密钥。
    secret_key: SecretStr
    session_max_age: int = 604800  # 7 天，单位秒
    # Cookie Secure 属性覆盖：None 时按 app_env=="prod" 自动启用；
    # 仅在国内服务器备案前使用纯 http://IP 临时访问时设为 false（仍保持 APP_ENV=prod 关闭 /docs）
    cookie_secure: bool | None = None
    allow_registration: bool = False
    # 登录接口每 IP 每分钟允许的尝试次数（W3 起生效）
    login_rate_limit: int = 10
    # 跨源白名单（逗号分隔，如 capacitor://localhost,http://localhost）；生产默认空（同域收敛）
    cors_allow_origins: str = ""

    # ---- 存储 ----
    # 上传原图落盘根目录。默认是项目根的 data/（与 cwd 无关，
    # 不然从 backend/ 启动就会落到 backend/data，跟文档说的路径对不上）
    data_dir: str = str(Path(__file__).resolve().parents[2] / "data")
    max_upload_mb: int = 8
    max_upload_count: int = 10

    # ---- 模型 ----
    vision_provider: str = "deepseek"
    vision_model: str = "deepseek-flash"
    vision_base_url: str = "https://api.deepseek.com/v1"
    deepseek_api_key: SecretStr | None = None
    fallback_provider: str = "qwen"
    fallback_model: str = "qwen-vl-max"
    fallback_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    # 视觉备通道 key（通义千问）
    dashscope_api_key: SecretStr | None = None
    vision_timeout_s: float = 60.0
    # 助理对话预算（docs/37 F6）：只约束主服务原生/降级对话，不约束 Harness 编排。
    # 2026-12-09 从 800 提到 4096（`docs/50` A3）：原值是按"只记事、不写长文"定的，
    # 但用户让它出建议时，方案 + 取舍 + 下一步会被硬切在半句上（finish_reason=length）。
    # 4096 够写一份分点方案，又不至于让慢模型把整轮拖到预算外；撞上限会标 `truncated`。
    # 范围校验（docs/40 M6）：不给 0 / 负数 / 大到失去意义的数钻空子。
    assistant_max_tokens: int = Field(default=4096, ge=1, le=8000)
    # 一轮的**整轮**上限（含两次 JSON 重试 + 主备切换 + 纯文本兜底），超了直接给人话 + 空动作。
    # 4096 token 在 deepseek-flash 上实测约 12–18 秒写完，20 秒卡得太紧，给到 45 秒。
    assistant_budget_s: float = Field(default=45.0, gt=0, le=120)

    # ---- v1.1.0 只读排障与评测中台（Judge 可选独立配置，未填回退 DeepSeek）----
    # 内测阶段默认 False（管理员可只读排障并强制审计）；商业化开启后改为 True（须用户 24h 授权）
    support_require_user_consent: bool = False
    eval_judge_api_key: SecretStr | None = None
    eval_judge_base_url: str | None = None
    eval_judge_model: str | None = None

    # ---- 推送 ----
    wecom_webhook: str | None = None
    pushplus_token: SecretStr | None = None

    # ---- 助理编排（DeepSeek Harness，2026-11-03 回归）----
    # 关闭后助理走原生对话（services/conversation.py），不依赖 Node
    harness_enabled: bool = True
    # harness 目录（里面有 node_modules/.bin/dsh 和 keeper-tools 插件）
    harness_dir: str = str(Path(__file__).resolve().parents[2] / "harness")
    # 一轮对话的整体超时：模型慢 + 工具多跳，给足 3 分钟
    harness_timeout_s: float = 180.0
    # 登录后是否顺手预热 Harness 进程（把 26 秒冷启动挪到用户点页面的时候）。
    # 测试里必须关：每个用例都建号登录，预热会真的去起 dsh 子进程。
    harness_prewarm: bool = True
    # 常驻 Harness 子进程池上限（每进程约 150-250MB，防 2vCPU/4GB 生产机 OOM；
    # 满池按 LRU 回收闲置进程）
    harness_max_procs: int = Field(default=4, ge=1, le=32)
    # 闲置回收秒数（默认 15 分钟；2核2G 部署可调至 300s 更快释放 Node 内存）
    harness_idle_ttl_s: float = Field(default=900.0, ge=60.0, le=7200.0)
    # Node V8 老生代堆上限（MB，0=不限制；2核2G 部署建议设 256 防止单个 dsh 子进程吃光内存）
    harness_node_max_old_space_mb: int = Field(default=0, ge=0, le=2048)
    # 向量模型（OpenAI 兼容，默认硅基流动 BAAI/bge-m3，原生 1024 维，对上 docs/06 的 vector(1024)）
    # 独立使用 EMBEDDING_API_KEY，与视觉备通道解耦；未填时自动降级为关键词检索。
    # 维度由下面的 field_validator 钉死：迁移 0008 的列是 vector(1024)，
    # 只改配置会让迁移列 / ORM / API 三者打架（docs/40 M6）。
    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_model: str = "BAAI/bge-m3"
    embedding_api_key: SecretStr | None = None
    embedding_dim: int = 1024
    # 整条 RAG 链路的总开关（docs/38 C2）。关掉后检索直接返回空、切片仍照写，
    # 重新打开不用回填；关掉时也不该再去调外部向量服务。
    rag_enabled: bool = True
    # 可选轻量化 Cross-Encoder 重排（§23.13，默认关闭零额外延迟；开启后默认复用 EMBEDDING_API_KEY）
    rerank_enabled: bool = False
    rerank_base_url: str | None = None
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    rerank_api_key: SecretStr | None = None
    rerank_timeout_s: float = 8.0

    # ---- 语音输入 ASR（批次 5，默认硅基流动 FunAudioLLM/SenseVoiceSmall）----
    asr_base_url: str = "https://api.siliconflow.cn/v1"
    asr_model: str = "FunAudioLLM/SenseVoiceSmall"
    # 未单独配置且与 EMBEDDING_BASE_URL 同源时，自动复用 EMBEDDING_API_KEY
    asr_api_key: SecretStr | None = None
    asr_timeout_s: float = 60.0
    max_audio_mb: int = 10
    max_audio_seconds: int = 180

    # ---- 助理接口的认证说明（docs/40 H1，2026-11-06 起唯一路径）----
    # `/api/assistant/*` 用主服务签发的**用户级令牌**（`services/assistant_token.py`），
    # 只在孵化 Harness 子进程时注入 env（services/harness.py::_env），不落盘、不写日志。
    # 早期那组全局 ASSISTANT_TOKEN / ASSISTANT_USERNAME 能固定以 owner 身份读写，
    # 与 ARCHITECTURE 19.7.11 冲突，已在 V2 评审整改中删除；这里不再有对应配置项。

    @field_validator("cors_allow_origins")
    @classmethod
    def _reject_wildcard_cors_origin(cls, value: str) -> str:
        """禁止通配符 '*' 与 allow_credentials=True 组合使用（CORS 安全红线）。"""
        origins = [origin.strip() for origin in value.split(",") if origin.strip()]
        if "*" in origins:
            raise ValueError(
                "CORS_ALLOW_ORIGINS 不允许包含通配符 '*'（allow_credentials=True 下须显式列举源）"
            )
        return value

    @field_validator("embedding_dim")
    @classmethod
    def _embedding_dim_matches_migration(cls, value: int) -> int:
        """维度必须和迁移 0008 的 `vector(1024)` 一致（docs/40 M6）。"""
        if value != 1024:
            raise ValueError(
                "EMBEDDING_DIM 只能是 1024：迁移 0008 把列类型钉成 vector(1024)，"
                "改维度要连迁移、向量模型与回填一起动，不是改一个配置就行"
            )
        return value

    @model_validator(mode="after")
    def build_database_urls(self) -> "Settings":
        """根据账号密码拼默认连接串。

        显式设置 DATABASE_URL / DATABASE_URL_MIGRATE 时完全尊重显式值；
        否则运行时默认 keeper_app（RLS 生效），迁移默认 keeper（有 DDL 权限）。
        """
        # D-3：prod 缺 APP_DB_PASSWORD 直接拒启动，和 SECRET_KEY「无默认值、缺了就拒」对齐。
        # dev 保留默认口令，本地不用配两遍。
        # 只卡 prod：dev 保留默认口令，test 走 keeper_test（D-9）也不该被这条挡住
        if (
            self.app_env == "prod"
            and self.database_url is None
            and self.app_db_password.get_secret_value() == "keeper"
        ):
            raise ValueError(
                "APP_ENV 不是 dev 时必须显式配置 APP_DB_PASSWORD（或 DATABASE_URL）："
                "默认口令等于把库口令设成密码本第一页。生产环境不允许用默认值启动。"
            )
        # D-9：测试库与开发库必须隔离。APP_ENV=test 时默认连 keeper_test，
        # 这样 pytest 的清理不会碰到开发库，e2e 残留也不会串进测试（docs/29 D-9）。
        database = "keeper_test" if self.app_env == "test" else "keeper"
        if self.database_url is None:
            password = quote(self.app_db_password.get_secret_value(), safe="")
            self.database_url = (
                f"postgresql+psycopg://keeper_app:{password}@localhost:5432/{database}"
            )
        if self.database_url_migrate is None:
            password = quote(self.db_password.get_secret_value(), safe="")
            self.database_url_migrate = (
                f"postgresql+psycopg://keeper:{password}@localhost:5432/{database}"
            )

        # `.env` 里通常显式写了 DATABASE_URL / DATABASE_URL_MIGRATE（指向 keeper），
        # 所以 test 环境只改默认值不够——必须把显式配置里的库名也换成 keeper_test。
        # 只换库名，主机 / 账号 / 口令 / 参数一律不动（D-9）。
        if self.app_env == "test":
            for attr in ("database_url", "database_url_migrate"):
                value = getattr(self, attr)
                if value:
                    url = make_url(value)
                    if url.database != "keeper_test":
                        setattr(
                            self,
                            attr,
                            url.set(database="keeper_test").render_as_string(
                                hide_password=False
                            ),
                        )
        return self

    @property
    def is_dev(self) -> bool:
        """是否开发环境。"""
        return self.app_env == "dev"

    @property
    def effective_cookie_secure(self) -> bool:
        """登录 Cookie 是否强制 Secure（未显式配置时仅 prod 开启）。"""
        if self.cookie_secure is not None:
            return self.cookie_secure
        return self.app_env == "prod"

    @property
    def cors_origins_list(self) -> list[str]:
        """解析逗号分隔的 CORS 白名单，去空白与空项。"""
        return [origin.strip() for origin in self.cors_allow_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    """读取配置（单例，只解析一次 .env）。"""
    return Settings()


settings = get_settings()
