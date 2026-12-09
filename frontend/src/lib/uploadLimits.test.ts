import { describe, expect, it } from 'vitest'

import { MAX_UPLOAD_COUNT, MAX_UPLOAD_MB, validateUploadFiles } from './uploadLimits'

const file = (name: string, mb: number) => ({ name, size: Math.round(mb * 1024 * 1024) })

describe('上传前置校验（D-33）', () => {
  it('正常文件通过', () => {
    expect(validateUploadFiles([file('a.png', 1), file('b.png', 2)])).toBeNull()
  })

  it('空选择要提示', () => {
    expect(validateUploadFiles([])).toContain('先选')
  })

  it('超过 10 张直接拦下（不等超时）', () => {
    const files = Array.from({ length: MAX_UPLOAD_COUNT + 1 }, (_, i) => file(`${i}.png`, 0.5))
    const message = validateUploadFiles(files)
    expect(message).toContain('最多')
    expect(message).toContain(String(MAX_UPLOAD_COUNT + 1))
  })

  it('单张超过 8MB 要指出是哪张、多大', () => {
    const message = validateUploadFiles([file('big.png', MAX_UPLOAD_MB + 1)])
    expect(message).toContain('big.png')
    expect(message).toContain(String(MAX_UPLOAD_MB))
  })

  it('边界值不拦：正好 8MB 与正好 10 张', () => {
    const files = Array.from({ length: MAX_UPLOAD_COUNT }, (_, i) =>
      file(`${i}.png`, MAX_UPLOAD_MB),
    )
    expect(validateUploadFiles(files)).toBeNull()
  })
})
