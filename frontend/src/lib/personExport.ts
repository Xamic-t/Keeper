/** 联系人完整档案导出（Markdown / JSON，走 v1.1.1 附件流接口，按需动态加载）。 */

import type { DownloadResult, ExportFormat } from '@/api/types'
import { v111Api } from '@/api/v111'

export async function exportPersonDossier(
  personId: number,
  format: ExportFormat = 'md',
  nickname?: string,
): Promise<DownloadResult> {
  return v111Api.exportPersonDossier(personId, format, nickname)
}

export async function exportPersonJson(personId: number, nickname?: string): Promise<DownloadResult> {
  return v111Api.exportPersonDossier(personId, 'json', nickname)
}
