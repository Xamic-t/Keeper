import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'

import { type AdminMeteringOverview, v120Api } from '@/api/v120'
import MeteringQuotaPanel from '@/views/admin/MeteringQuotaPanel.vue'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

async function flush() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

function makeOverview(): AdminMeteringOverview {
  return {
    window_days: 30,
    as_of: '2026-12-25T12:00:00Z',
    total_tenants: 2,
    active_tenants: 2,
    warning_tenants: 1,
    exceeded_tenants: 0,
    total_tokens: 450_000,
    total_cache_read_tokens: 360_000,
    cache_hit_rate: 0.8,
    total_vision_calls: 28,
    total_asr_seconds: 960,
    total_kb_bytes: 4 * 1024 * 1024,
    total_cost_yuan: 0.62,
    avg_unit_cost_per_1k_tokens: 0.0014,
    avg_cost_per_active_tenant: 0.31,
    model_distribution: [
      {
        model_name: 'deepseek-flash',
        tokens: 350_000,
        cache_read_tokens: 287_000,
        cache_hit_rate: 0.82,
        cost_yuan: 0.24,
        share: 0.7778,
      },
      {
        model_name: 'deepseek-reasoner',
        tokens: 100_000,
        cache_read_tokens: 73_000,
        cache_hit_rate: 0.73,
        cost_yuan: 0.38,
        share: 0.2222,
      },
    ],
    tenants: [
      {
        user_id: 2,
        username: 'anchor_alpha',
        role: 'member',
        is_active: true,
        status: 'warning',
        max_ratio: 0.85,
        daily_tokens: 170_000,
        daily_token_limit: 200_000,
        monthly_tokens: 350_000,
        monthly_token_limit: 3_000_000,
        daily_vision: 18,
        daily_vision_limit: 100,
        monthly_asr_seconds: 600,
        monthly_asr_seconds_limit: 7_200,
        kb_bytes: 3 * 1024 * 1024,
        kb_max_bytes: 50 * 1024 * 1024,
        cache_read_tokens: 287_000,
        cache_hit_rate: 0.82,
        cost_yuan: 0.42,
        unit_cost_per_1k_tokens: 0.0012,
        soft_warn_ratio: 0.8,
        hard_stop_enabled: true,
        warnings: ['24h Token 算力已使用 85%'],
      },
      {
        user_id: 3,
        username: 'merchant_beta',
        role: 'member',
        is_active: true,
        status: 'normal',
        max_ratio: 0.25,
        daily_tokens: 50_000,
        daily_token_limit: 200_000,
        monthly_tokens: 100_000,
        monthly_token_limit: 3_000_000,
        daily_vision: 10,
        daily_vision_limit: 100,
        monthly_asr_seconds: 360,
        monthly_asr_seconds_limit: 7_200,
        kb_bytes: 1 * 1024 * 1024,
        kb_max_bytes: 50 * 1024 * 1024,
        cache_read_tokens: 73_000,
        cache_hit_rate: 0.73,
        cost_yuan: 0.2,
        unit_cost_per_1k_tokens: 0.002,
        soft_warn_ratio: 0.8,
        hard_stop_enabled: true,
        warnings: [],
      },
    ],
  }
}

async function mountPanel() {
  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(MeteringQuotaPanel)
  activeApp.mount(host)
  await flush()
  return host
}

beforeEach(() => {
  vi.restoreAllMocks()
})

afterEach(() => {
  activeApp?.unmount()
  activeApp = null
  host?.remove()
  host = null
  document.body.innerHTML = ''
})

describe('MeteringQuotaPanel', () => {
  it('展示实时计量、Prompt Cache 命中率与单位成本，且零商业订阅文案', async () => {
    const spy = vi.spyOn(v120Api, 'getAdminMeteringOverview').mockResolvedValue(makeOverview())

    const root = await mountPanel()
    expect(spy).toHaveBeenCalledWith(30)

    const text = root.textContent ?? ''
    expect(text).toContain('Prompt Cache 命中率')
    expect(text).toContain('80.0%')
    expect(text).toContain('¥0.0014')
    expect(text).toContain('deepseek-flash')
    expect(text).toContain('anchor_alpha')
    expect(text).toContain('软预警')

    // 红线校验：严禁商业定价/套餐/订阅/购买文案
    expect(text).not.toMatch(/订阅|商业套餐|立即升级|付费方案|月卡|年卡/)
  })

  it('切换时间窗重新请求，且热更新配额阈值后原地刷新行状态不重拉列表', async () => {
    const overviewSpy = vi
      .spyOn(v120Api, 'getAdminMeteringOverview')
      .mockResolvedValue(makeOverview())
    const patchSpy = vi.spyOn(v120Api, 'updateAdminTenantQuota').mockResolvedValue({
      user_id: 2,
      daily_token_limit: 500_000,
      monthly_token_limit: 3_000_000,
      daily_vision_limit: 100,
      monthly_asr_seconds_limit: 7_200,
      kb_max_bytes: 50 * 1024 * 1024,
      soft_warn_ratio: 0.7,
      hard_stop_enabled: false,
      updated_at: '2026-12-25T12:05:00Z',
    })

    const root = await mountPanel()

    // 切换 7 天窗口
    const win7 = root.querySelector('[data-testid="metering-window-7"]') as HTMLButtonElement
    win7.click()
    await flush()
    expect(overviewSpy).toHaveBeenLastCalledWith(7)

    // 打开租户 #2 的配额编辑器
    const editBtn = root.querySelector('[data-testid="edit-quota-btn-2"]') as HTMLButtonElement
    editBtn.click()
    await flush()
    expect(root.querySelector('[data-testid="quota-editor-2"]')).not.toBeNull()

    const dailyInput = root.querySelector(
      '[data-testid="input-daily-token-limit"]',
    ) as HTMLInputElement
    dailyInput.value = '500000'
    dailyInput.dispatchEvent(new Event('input', { bubbles: true }))

    const warnInput = root.querySelector('[data-testid="input-soft-warn-pct"]') as HTMLInputElement
    warnInput.value = '70'
    warnInput.dispatchEvent(new Event('input', { bubbles: true }))

    const hardStop = root.querySelector(
      '[data-testid="input-hard-stop-enabled"]',
    ) as HTMLInputElement
    hardStop.checked = false
    hardStop.dispatchEvent(new Event('change', { bubbles: true }))
    await flush()

    const form = root.querySelector('[data-testid="quota-editor-2"] form') as HTMLFormElement
    form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    await flush()

    expect(patchSpy).toHaveBeenCalledTimes(1)
    expect(patchSpy).toHaveBeenCalledWith(
      2,
      expect.objectContaining({
        daily_token_limit: 500_000,
        soft_warn_ratio: 0.7,
        hard_stop_enabled: false,
      }),
    )
    // 原地更新，不再触发第三次 overview 请求
    expect(overviewSpy).toHaveBeenCalledTimes(2)
    // 170,000 / 500,000 = 34% < 70%，行状态原地变为“正常”
    const row2 = root.querySelector('[data-testid="metering-tenant-row-2"]')
    expect(row2?.textContent).toContain('正常')
    expect(row2?.textContent).toContain('仅观察')
  })

  it('接口失败时展示可重试错误态', async () => {
    vi.spyOn(v120Api, 'getAdminMeteringOverview').mockRejectedValue(new Error('服务暂时不可用'))

    const root = await mountPanel()
    const errBox = root.querySelector('[data-testid="metering-error"]')
    expect(errBox?.textContent).toContain('服务暂时不可用')
  })
})
