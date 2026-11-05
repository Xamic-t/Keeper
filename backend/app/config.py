"""应用配置。所有配置从环境变量或 .env 读取，代码里不出现硬编码。"""

from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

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
    app_name: str = "Keeper"
    app_env: str = "dev"
    app_version: str = "0.1.0"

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
    db_pool_size: int = 5
    db_max_overflow: int = 5
    # 打印 SQL（会带出插入的数据，默认关闭）
    db_echo: bool = False

    # ---- 安全 ----
    # 会话签名密钥：没有默认值。忘了配会在启动时直接失败，而不是 silently 用弱密钥。
    secret_key: SecretStr
    session_max_age: int = 604800  # 7 天，单位秒
    allow_registration: bool = False
    # 登录接口每 IP 每分钟允许的尝试次数（W3 起生效）
    login_rate_limit: int = 10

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
    # 视觉备通道 + 向量通道共用这一个 key（没填时向量链路自动降级为关键词）
    dashscope_api_key: SecretStr | None = None
    vision_timeout_s: float = 60.0
    # 助理对话预算（docs/37 F6）：只约束主服务原生/降级对话，不约束 Harness 编排。
    # 助理只记事、不写长文，800 token 够用且能压住慢模型；20 秒是**整轮**上限
    # （含两次 JSON 重试 + 主备切换 + 纯文本兜底），超了直接给人话 + 空动作。
    assistant_max_tokens: int = 800
    assistant_budget_s: float = 20.0

    # ---- 推送 ----
    wecom_webhook: str | None = None
    pushplus_token: SecretStr | None = None

    # ---- 助理编排（DeepSeek Harness 侧车，2026-11-03 回归）----
    # 关闭后助理走原生对话（services/conversation.py），不依赖 Node
    harness_enabled: bool = True
    # harness 目录（里面有 node_modules/.bin/dsh 和 keeper-tools 插件）
    harness_dir: str = str(Path(__file__).resolve().parents[2] / "harness")
    # 一轮对话的整体超时：模型慢 + 工具多跳，给足 3 分钟
    harness_timeout_s: float = 180.0
    # 登录后是否顺手预热 Harness 进程（把 26 秒冷启动挪到用户点页面的时候）。
    # 测试里必须关：每个用例都建号登录，预热会真的去起 dsh 子进程。
    harness_prewarm: bool = True
    # 向量模型（阿里百炼 text-embedding-v3，1024 维，对上 docs/06 的 vector(1024)）
    # key 复用上面「模型」分组的 DASHSCOPE_API_KEY，这里不再重复定义字段
    embedding_model: str = "text-embedding-v3"
    embedding_dim: int = 1024
    # 整条 RAG 链路的总开关（docs/38 C2）。关掉后检索直接返回空、切片仍照写，
    # 重新打开不用回填；关掉时也不该再去调外部向量服务。
    rag_enabled: bool = True

    # ---- 助理（DeepSeek Harness 侧车）----
    # 侧车用这个 token 调只读接口，不传用户密码（ARCHITECTURE 19.7.4）。
    # 不配的话 /api/assistant/* 整组返回 503 —— 主流程一条都依赖它，所以不影响使用。
    assistant_token: SecretStr | None = None
    # token 代表哪个账号的数据。单用户部署就是 owner 账号。
    assistant_username: str = "Admin"

    @model_validator(mode="after")
    def build_database_urls(self) -> "Settings":
        """根据账号密码拼默认连接串。

        显式设置 DATABASE_URL / DATABASE_URL_MIGRATE 时完全尊重显式值；
        否则运行时默认 keeper_app（RLS 生效），迁移默认 keeper（有 DDL 权限）。
        """
        if self.database_url is None:
            password = quote(self.app_db_password.get_secret_value(), safe="")
            self.database_url = f"postgresql+psycopg://keeper_app:{password}@localhost:5432/keeper"
        if self.database_url_migrate is None:
            password = quote(self.db_password.get_secret_value(), safe="")
            self.database_url_migrate = (
                f"postgresql+psycopg://keeper:{password}@localhost:5432/keeper"
            )
        return self

    @property
    def is_dev(self) -> bool:
        """是否开发环境。"""
        return self.app_env == "dev"


@lru_cache
def get_settings() -> Settings:
    """读取配置（单例，只解析一次 .env）。"""
    return Settings()


settings = get_settings()
