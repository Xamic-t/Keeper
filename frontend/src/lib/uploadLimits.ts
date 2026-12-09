/**
 * 上传前的前置校验（`docs/29` D-33）。
 *
 * 为什么要有：接口上限是 10 张 / 单张 8MB，但前端选完文件**直接发请求**，
 * 超限时要等 30 秒超时才报「请求超时」——用户会以为是网络问题，反复重试。
 * 2026-12-09 用 11 张真实截图实测踩到：连续两次都被这个假象误导。
 *
 * 这里的数值必须和 `backend/app/config.py` 的 `max_upload_count` /
 * `max_upload_mb` 保持一致；改后端限制时同步改这里（有单测钉住常量）。
 */

export const MAX_UPLOAD_COUNT = 10
export const MAX_UPLOAD_MB = 8

export interface PickedFile {
  name: string
  size: number
}

/** 返回一句能直接弹给用户的话；没问题返回 null。 */
export function validateUploadFiles(files: PickedFile[]): string | null {
  if (!files.length) return '先选一张图吧'
  if (files.length > MAX_UPLOAD_COUNT) {
    return `一次最多 ${MAX_UPLOAD_COUNT} 张，你选了 ${files.length} 张 —— 分两批传就行`
  }
  const limit = MAX_UPLOAD_MB * 1024 * 1024
  const tooBig = files.find((file) => file.size > limit)
  if (tooBig) {
    const mb = (tooBig.size / 1024 / 1024).toFixed(1)
    return `「${tooBig.name}」有 ${mb}MB，单张不能超过 ${MAX_UPLOAD_MB}MB`
  }
  return null
}
