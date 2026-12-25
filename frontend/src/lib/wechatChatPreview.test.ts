import { describe, expect, it } from 'vitest'

import {
  detectChatExportFormat,
  MAX_CHAT_EXPORT_BYTES,
  MAX_CHAT_EXPORT_CHARS,
  parseChatExportPreview,
  validateChatExportFile,
} from '@/lib/wechatChatPreview'

describe('wechatChatPreview 客户端聊天记录预览解析', () => {
  it('解析微信多选复制格式（YYYY-MM-DD HH:MM:SS 与 HH:MM + 多行消息 + 日期分隔）', () => {
    const sample = [
      '————— 2026-12-20 —————',
      '陈姐 2026-12-20 14:30:05',
      '下周二孩子期末考完想去杭州',
      '顺便带点龙井回来',
      '我 2026-12-20 14:31:12',
      '好的姐，我帮你留两盒明前茶',
      '陈姐 14:35',
      '记得别放咖啡伴手礼，我最近胃不好',
    ].join('\n')

    const preview = parseChatExportPreview(sample)
    expect(preview.detectedFormat).toBe('wechat_text')
    expect(preview.messageCount).toBe(3)
    expect(preview.overCharLimit).toBe(false)
    expect(preview.speakers).toEqual([
      { name: '陈姐', count: 2, guessedSelf: false },
      { name: '我', count: 1, guessedSelf: true },
    ])
    expect(preview.sampleMessages[0]?.content).toContain('顺便带点龙井回来')
  })

  it('支持带时间戳前缀格式与斜杠日期格式', () => {
    const sample = [
      '王总 2026/12/21 9:15',
      '周四下午三点茶室见',
      '[2026-12-21 09:16:00] 小林: 收到王总，提前半小时到',
    ].join('\n')

    const preview = parseChatExportPreview(sample)
    expect(preview.detectedFormat).toBe('wechat_text')
    expect(preview.messageCount).toBe(2)
    expect(preview.speakers.map((s) => s.name)).toEqual(['王总', '小林'])
  })

  it('解析 JSON 聊天记录导出', () => {
    const json = JSON.stringify({
      messages: [
        { sender: '李姐', content: '下个月搬新家', timestamp: '2026-12-18 10:00:00' },
        { sender: 'Me', content: '恭喜乔迁！', timestamp: '2026-12-18 10:02:00' },
      ],
    })

    const preview = parseChatExportPreview(json, 'auto', 'chat.json')
    expect(preview.detectedFormat).toBe('json')
    expect(preview.messageCount).toBe(2)
    expect(preview.speakers).toEqual([
      { name: '李姐', count: 1, guessedSelf: false },
      { name: 'Me', count: 1, guessedSelf: true },
    ])
  })

  it('解析 CSV 聊天记录导出（含中文字段头与带逗号引号内容）', () => {
    const csv = [
      '时间,发件人,内容',
      '2026-12-19 20:00,赵哥,"下周五生日, 不用太破费"',
      '2026-12-19 20:01,本人,放心一定记着',
    ].join('\n')

    const preview = parseChatExportPreview(csv, 'auto', 'export.csv')
    expect(preview.detectedFormat).toBe('csv')
    expect(preview.messageCount).toBe(2)
    expect(preview.speakers).toEqual([
      { name: '赵哥', count: 1, guessedSelf: false },
      { name: '本人', count: 1, guessedSelf: true },
    ])
  })

  it('解析 HTML 导出文本并剥离标签', () => {
    const html = `<!doctype html><html><body><div>陈姐 2026-12-20 11:00:00</div><p>这周忙着出差</p><div>我 2026-12-20 11:05:00</div><p>辛苦了注意休息</p></body></html>`
    const preview = parseChatExportPreview(html, 'auto', 'wechat.html')
    expect(preview.detectedFormat).toBe('html')
    expect(preview.messageCount).toBe(2)
    expect(preview.speakers.map((s) => s.name)).toEqual(['陈姐', '我'])
  })

  it('准确检测超长粘贴（>100,000 字）与文件校验（大小/扩展名）', () => {
    const longText = '陈姐 10:00\n' + '好'.repeat(MAX_CHAT_EXPORT_CHARS)
    const preview = parseChatExportPreview(longText)
    expect(preview.overCharLimit).toBe(true)

    expect(validateChatExportFile({ name: 'chat.txt', size: 1024 })).toBeNull()
    expect(validateChatExportFile({ name: 'chat.pdf', size: 1024 })).toContain('.txt')
    expect(validateChatExportFile({ name: 'empty.json', size: 0 })).toContain('空文件')
    expect(
      validateChatExportFile({ name: 'huge.csv', size: MAX_CHAT_EXPORT_BYTES + 100 }),
    ).toContain('5MB')
  })

  it('无文件名时自动识别 JSON / CSV / HTML / 微信复制格式', () => {
    expect(detectChatExportFormat(null, '[{"sender":"A","content":"hi"}]')).toBe('json')
    expect(detectChatExportFormat(null, 'speaker,content\nA,hello')).toBe('csv')
    expect(detectChatExportFormat(null, '<html><div>hello</div></html>')).toBe('html')
    expect(detectChatExportFormat(null, '陈姐 14:30\n喝茶吗')).toBe('wechat_text')
    expect(detectChatExportFormat(null, '随便记一句')).toBe('txt')
  })
})
