import { afterEach, describe, expect, it, vi } from 'vitest'

import { parseContentDispositionFilename, v111Api } from '@/api/v111'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('v111Api 接口契约测试', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('parseContentDispositionFilename 兼容 RFC 5987 中文文件名与普通 filename', () => {
    expect(
      parseContentDispositionFilename(
        `attachment; filename="fallback.md"; filename*=UTF-8''%E9%99%88%E5%A7%90-%E6%A1%A3%E6%A1%88.md`,
        'default.md',
      ),
    ).toBe('陈姐-档案.md')

    expect(
      parseContentDispositionFilename('attachment; filename="keeper-backup.json"', 'default.json'),
    ).toBe('keeper-backup.json')

    expect(parseContentDispositionFilename(null, 'fallback.md')).toBe('fallback.md')
  })

  it('importChatExportText 发送 JSON 到 POST /api/ingest/chat-export', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse({
        data: {
          raw_input_ids: [101],
          chunk_count: 1,
          message_count: 4,
          speakers: ['陈姐', '我'],
          extraction_ids: [501],
          auto_written: 2,
          pending_confirmations: 1,
          status: 'done',
        },
        meta: {},
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const res = await v111Api.importChatExportText({
      content: '陈姐 10:00\n喜欢白茶',
      person_id: 12,
      self_names: ['我'],
      source_format: 'wechat_text',
    })

    expect(res.auto_written).toBe(2)
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/ingest/chat-export',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          content: '陈姐 10:00\n喜欢白茶',
          source_format: 'wechat_text',
          person_id: '12',
          self_names: ['我'],
        }),
      }),
    )
  })

  it('importChatExportFile 发送 FormData 到 POST /api/ingest/chat-export', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse({
        data: {
          raw_input_ids: [201, 202],
          chunk_count: 2,
          message_count: 20,
          speakers: ['王总', '我'],
          extraction_ids: [601],
          auto_written: 3,
          pending_confirmations: 0,
          status: 'done',
        },
        meta: {},
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const file = new File(['王总 10:00\n茶室见'], 'chat.txt', { type: 'text/plain' })
    const res = await v111Api.importChatExportFile({
      file,
      person_id: 8,
      self_names: ['我'],
      source_format: 'txt',
    })

    expect(res.chunk_count).toBe(2)
    const callInit = fetchMock.mock.calls[0]?.[1] as RequestInit
    expect(callInit.body).toBeInstanceOf(FormData)
    const sentForm = callInit.body as FormData
    expect(sentForm.get('person_id')).toBe('8')
    expect(sentForm.get('self_names')).toBe('["我"]')
    expect(sentForm.get('source_format')).toBe('txt')
  })

  it('exportPersonDossier 与 exportPersonalData 正确传递参数并触发浏览器下载', async () => {
    const createUrl = vi.fn(() => 'blob:mock-download')
    const revokeUrl = vi.fn()
    vi.stubGlobal('URL', {
      ...URL,
      createObjectURL: createUrl,
      revokeObjectURL: revokeUrl,
    })
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response('# 陈姐档案\n', {
          status: 200,
          headers: {
            'Content-Type': 'text/markdown; charset=utf-8',
            'Content-Disposition': `attachment; filename*=UTF-8''%E9%99%88%E5%A7%90.md`,
          },
        }),
      )
      .mockResolvedValueOnce(
        new Response('{"persons":[]}', {
          status: 200,
          headers: {
            'Content-Type': 'application/json',
            'Content-Disposition': 'attachment; filename="backup-redacted.json"',
          },
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const dossier = await v111Api.exportPersonDossier(9, 'md', '陈姐')
    expect(dossier.filename).toBe('陈姐.md')
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/api/persons/9/export?format=md',
      expect.objectContaining({ method: 'GET', credentials: 'include' }),
    )

    const backup = await v111Api.exportPersonalData({ format: 'json', redact: true })
    expect(backup.filename).toBe('backup-redacted.json')
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/api/settings/export-data?format=json&redact=true',
      expect.objectContaining({ method: 'GET', credentials: 'include' }),
    )
    expect(clickSpy).toHaveBeenCalledTimes(2)
  })
})
