/**
 * 管理后台的展示格式化。
 *
 * 抽出来的原因：后台是"一眼看数据"的页面，时间/数量写得含糊就等于没写。
 * 这些规则放模板里没法测，放这里 Vitest 直接钉。
 */

/** 数字：1000 → 1,000；空值 → 0。后台不做缩写，管理员要的是准确值。 */
export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '0'
  return value.toLocaleString('zh-CN')
}

/**
 * 相对时间：刚刚 / 12 分钟前 / 3 小时前 / 2 天前 / 2026-10-01。
 *
 * 为什么不做"xx 周前"：超过 30 天直接给日期，管理员要看的是"什么时候"，
 * 不是"多久以前"——3 周前不如 10-01 直观。
 */
export function formatRelative(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return '还没用过'
  const then = new Date(iso)
  if (Number.isNaN(then.getTime())) return '时间坏了'

  const diffMs = now.getTime() - then.getTime()
  if (diffMs < 0) return '刚刚'
  const minutes = Math.floor(diffMs / 60_000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return `${minutes} 分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} 小时前`
  const days = Math.floor(hours / 24)
  if (days <= 30) return `${days} 天前`

  const month = String(then.getMonth() + 1).padStart(2, '0')
  const day = String(then.getDate()).padStart(2, '0')
  return `${then.getFullYear()}-${month}-${day}`
}

/** 角色/状态的展示文案。库里存英文，界面说人话。 */
export function roleLabel(role: string): string {
  return role === 'owner' ? '管理员' : '成员'
}

export function statusLabel(isActive: boolean): string {
  return isActive ? '正常' : '已停用'
}

/**
 * 行为量的"有没有用过"判断：全 0 说明这个账号还没开始用，值得单独标出来。
 * 后台最怕的就是"看起来 8 个账号，其实 7 个是空的"。
 */
export function isEmptyAccount(counts: Record<string, number>): boolean {
  return Object.values(counts).every((value) => !value)
}

/** 人民币成本：默认保留 2 位；极小非零成本（< ¥0.01）自动展开到 4 位避免误显示 ¥0.00。 */
export function formatCurrencyCny(value: number | null | undefined, digits?: number): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  const abs = Math.abs(value)
  const decimals = digits ?? (abs > 0 && abs < 0.01 ? 4 : 2)
  return `¥${value.toFixed(decimals)}`
}

/** 0–1 比例格式化为百分比（如 0.9286 → "92.9%"）；空值 → "—"。 */
export function formatPercent(ratio: number | null | undefined, digits = 1): string {
  if (ratio === null || ratio === undefined || Number.isNaN(ratio)) return '—'
  return `${(ratio * 100).toFixed(digits)}%`
}

/** 已经是 0–100 的百分比数值格式化。 */
export function formatPercentRaw(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${value.toFixed(digits)}%`
}

/** 带正负号的 Delta 文本。 */
export function formatDelta(
  value: number | null | undefined,
  options?: { isPercentRatio?: boolean; digits?: number; suffix?: string },
): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  if (value === 0) return options?.isPercentRatio ? '0.0%' : `0${options?.suffix ?? ''}`
  const sign = value > 0 ? '+' : ''
  if (options?.isPercentRatio) {
    return `${sign}${(value * 100).toFixed(options.digits ?? 1)}%`
  }
  const digits = options?.digits ?? (Number.isInteger(value) ? 0 : 2)
  return `${sign}${value.toFixed(digits)}${options?.suffix ?? ''}`
}

/** 毫秒耗时格式化：< 1000ms 显示整数 ms，>= 1000ms 显示秒。 */
export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return '—'
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}s`
  return `${Math.round(ms)}ms`
}

/** 精确时间（YYYY-MM-DD HH:mm）。 */
export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '时间坏了'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 24h 授权 / 30d TTL 剩余倒计时（纯函数，支持传入基准 now）。 */
export function formatTtlCountdown(
  expiresIso: string | null | undefined,
  now: Date = new Date(),
): { label: string; expired: boolean; urgent: boolean } {
  if (!expiresIso) return { label: '—', expired: false, urgent: false }
  const expires = new Date(expiresIso)
  if (Number.isNaN(expires.getTime())) return { label: '时间异常', expired: false, urgent: false }
  const diffMs = expires.getTime() - now.getTime()
  if (diffMs <= 0) return { label: '已过期', expired: true, urgent: true }
  const totalMinutes = Math.floor(diffMs / 60_000)
  const days = Math.floor(totalMinutes / (60 * 24))
  const hours = Math.floor((totalMinutes % (60 * 24)) / 60)
  const mins = totalMinutes % 60
  if (days >= 1) {
    return {
      label: hours > 0 ? `剩 ${days} 天 ${hours} 小时` : `剩 ${days} 天`,
      expired: false,
      urgent: days <= 3,
    }
  }
  const hh = String(hours).padStart(2, '0')
  const mm = String(mins).padStart(2, '0')
  return {
    label: `剩 ${hh}:${mm}`,
    expired: false,
    urgent: hours < 4,
  }
}

/** 短哈希（Git commit / sha256）。 */
export function shortHash(hash: string | null | undefined, len = 8): string {
  if (!hash) return '—'
  return hash.slice(0, len)
}

export const SUITE_LABELS: Record<string, string> = {
  harness: 'Harness 编排',
  rag: 'RAG 检索',
  extract: '信息抽取',
  recommend: '推荐与感知',
  perception: '需求感知',
  sensing: '需求感知',
  preference: '偏好推荐',
  extraction: '信息抽取',
}

export function suiteLabel(suite: string | null | undefined): string {
  if (!suite) return '—'
  return SUITE_LABELS[suite] ?? suite
}

export const SIGNOFF_META: Record<string, { label: string; tone: 'moss' | 'seal' | 'ochre' | 'mute' }> = {
  pending: { label: '待签核', tone: 'ochre' },
  approved: { label: '已通过', tone: 'moss' },
  rejected: { label: '已驳回', tone: 'seal' },
}

export function signoffMeta(status: string | null | undefined): {
  label: string
  tone: 'moss' | 'seal' | 'ochre' | 'mute'
} {
  return SIGNOFF_META[status ?? 'pending'] ?? { label: status || '待签核', tone: 'mute' }
}

export const BAD_CASE_STATUS_META: Record<
  string,
  { label: string; tone: 'moss' | 'seal' | 'ochre' | 'mute' }
> = {
  new: { label: '待审阅', tone: 'ochre' },
  promoted: { label: '已升格', tone: 'moss' },
  ignored: { label: '已忽略', tone: 'mute' },
}

export function badCaseStatusMeta(status: string | null | undefined): {
  label: string
  tone: 'moss' | 'seal' | 'ochre' | 'mute'
} {
  return BAD_CASE_STATUS_META[status ?? 'new'] ?? { label: status || '未知', tone: 'mute' }
}

export const QUADRANT_META: Record<string, { label: string; short: string; tone: 'moss' | 'seal' | 'ochre' | 'mute' }> = {
  regression: { label: '退化 Regressed', short: '退化', tone: 'seal' },
  improved: { label: '提升 Improved', short: '提升', tone: 'moss' },
  both_fail: { label: '双败 Both Fail', short: '双败', tone: 'ochre' },
  both_pass: { label: '双过 Both Pass', short: '双过', tone: 'mute' },
}

export function quadrantMeta(quadrant: string): {
  label: string
  short: string
  tone: 'moss' | 'seal' | 'ochre' | 'mute'
} {
  return QUADRANT_META[quadrant] ?? { label: quadrant, short: quadrant, tone: 'mute' }
}

export const AUDIT_ACTION_LABELS: Record<string, string> = {
  create_user: '建号',
  disable_user: '停用',
  enable_user: '启用',
  reset_password: '重置密码',
  update_role: '改角色',
  update_user: '改资料',
  retry_failed_jobs: '重试失败任务',
  create_invite: '生成邀请码',
  revoke_invite: '作废邀请码',
  update_quota: '调整配额',
  support_inspect: '只读排障查阅',
}

export function auditActionLabel(action: string): string {
  return AUDIT_ACTION_LABELS[action] ?? action
}

export const CONFIG_KEY_LABELS: Record<string, string> = {
  prompt_version: 'Prompt 版本',
  harness_mode: 'Harness 模式',
  rag_mode: 'RAG 模式',
  embedding_mode: 'Embedding 模式',
  embedding_model: 'Embedding 模型',
  rerank_enabled: 'Rerank 开关',
  rerank_model: 'Rerank 模型',
  persona_tags_enabled: '人群标签加权',
  model: 'LLM 模型',
  llm_model: 'LLM 模型',
  fallback_model: '备选模型',
  trials_k: '重复次数 k',
  use_llm_judge: 'LLM 裁判',
  policy_version: '策略版本',
}

export function configKeyLabel(key: string): string {
  return CONFIG_KEY_LABELS[key] ?? key
}

/** 格式化文件字节数（Prompt 只读表用）。 */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return '—'
  if (bytes < 1024) return `${bytes} B`
  return `${(bytes / 1024).toFixed(1)} KB`
}

/** 提取 Run 的组件矩阵摘要标签列表（供列表与对比卡复用）。 */
export function summarizeConfigSnapshot(snapshot: Record<string, unknown> | null | undefined): string[] {
  if (!snapshot) return []
  const items: string[] = []
  if (snapshot.prompt_version) items.push(`Prompt ${String(snapshot.prompt_version)}`)
  if (snapshot.policy_version) items.push(`策略 ${String(snapshot.policy_version)}`)
  const model = snapshot.llm_model ?? snapshot.model
  if (model) items.push(String(model))
  const embMode = snapshot.embedding_mode ?? snapshot.rag_mode
  if (embMode) {
    items.push(
      snapshot.embedding_model ? `Emb:${String(embMode)}(${String(snapshot.embedding_model)})` : `Emb:${String(embMode)}`,
    )
  }
  if (typeof snapshot.rerank_enabled === 'boolean') {
    items.push(snapshot.rerank_enabled ? 'Rerank:开' : 'Rerank:关')
  }
  if (typeof snapshot.persona_tags_enabled === 'boolean') {
    items.push(snapshot.persona_tags_enabled ? '标签加权:开' : '标签加权:关')
  }
  const k = snapshot.k ?? snapshot.trials_k
  if (typeof k === 'number' && k > 1) items.push(`k=${k}`)
  return items
}

/** 判断某条 Run 是否存在禁忌违规/Veto 门禁未过。 */
export function hasVetoFailure(metrics: Record<string, unknown> | null | undefined): boolean {
  if (!metrics) return false
  if (metrics.gate_passed === false) return true
  if (typeof metrics.taboo_violation_rate === 'number' && metrics.taboo_violation_rate > 0) return true
  if (typeof metrics.veto_count === 'number' && metrics.veto_count > 0) return true
  return false
}
