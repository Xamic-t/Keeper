/// <reference types="vite/client" />

/**
 * 自己用到的环境变量在这里声明，免得各处写 any。
 * 只放**前端可见**的配置 —— 任何密钥都不能出现在 VITE_ 开头的变量里，
 * 它们会被打进 bundle。
 */
interface ImportMetaEnv {
  /** 只读演示模式开关；为 'true' 时前端拦截请求，不发网络。 */
  readonly VITE_DEMO_MODE?: string
  // 刻意不再声明 VITE_HARNESS_URL：2026-11-06 起 Harness 是主服务孵化的
  // `dsh --profile sdk` 常驻子进程，前端不直连 3080 Web UI（docs/40 H1）。
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
