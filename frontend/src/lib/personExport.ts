/** 联系人完整档案 JSON 导出（按需动态加载，不进入首屏主包）。 */

import { api } from '@/api/client'

export async function exportPersonJson(personId: number, nickname?: string): Promise<void> {
  const data = await api.get<Record<string, unknown>>(`/persons/${personId}/export`, undefined, {
    timeoutMs: 120_000,
  })
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `${nickname ?? 'person'}-${personId}.json`
  link.click()
  URL.revokeObjectURL(url)
}
