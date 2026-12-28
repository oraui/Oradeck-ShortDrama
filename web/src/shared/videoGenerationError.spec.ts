import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { extractVideoErrorText, formatVideoGenerationError } from './videoGenerationError'
import BillingMediaDetailModal from '@/features/billing/BillingMediaDetailModal.vue'
import type { BillingRecord } from '@/types'

it('extracts readable video error messages from strings, structured error dicts, and fallbacks', () => {
  expect(
    extractVideoErrorText({
      error: '***.wav 时长为 1.16s, audio 需在 2–45.2s 之间, 请裁剪后重新提交',
    }),
  ).toBe('***.wav 时长为 1.16s, audio 需在 2–45.2s 之间, 请裁剪后重新提交')

  expect(
    extractVideoErrorText({
      error: {
        code: 'InvalidAudioDuration',
        message: 'audio 需在 2–45.2s 之间',
      },
    }),
  ).toBe('audio 需在 2–45.2s 之间（InvalidAudioDuration）')

  expect(extractVideoErrorText({}, '默认失败提示')).toBe('默认失败提示')
})

it('renders failure reason details card and copies error message in BillingMediaDetailModal', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  Object.assign(navigator, { clipboard: { writeText } })
  const errorText = '***.wav 时长为 1.16s, audio 需在 2–45.2s 之间, 请裁剪后重新提交'
  const failedRecord: BillingRecord = {
    id: 42,
    novel_id: 1,
    task_type: 4,
    billing_type: 'video',
    model: 'happywan-jm',
    model_name: 'HappyWan-JM',
    cost: 0,
    currency: 'CNY',
    usage: {},
    status: 4,
    error_message: errorText,
    created_at: '2026-12-22T18:03:28Z',
    updated_at: '2026-12-22T18:04:00Z',
  }
  const wrapper = mount(BillingMediaDetailModal, {
    props: {
      record: failedRecord,
      projectName: '测试短剧',
    },
    global: {
      stubs: {
        teleport: true,
      },
    },
  })
  expect(wrapper.text()).toContain('失败原因详情')
  expect(wrapper.text()).toContain('错误消息')
  expect(wrapper.text()).toContain(errorText)

  await wrapper.get('button[aria-label="复制错误信息"]').trigger('click')
  await flushPromises()
  expect(writeText).toHaveBeenCalledWith(errorText)
  wrapper.unmount()
})

describe('formatVideoGenerationError', () => {
  it('explains Grok interrupted image downloads and keeps the real trace', () => {
    const error = formatVideoGenerationError('Failed to download the provided image (image_download_error=image_download_interrupted): the connection dropped while downloading the image. Request id: dbe21352-2581-4f3d-b623-0c178aeb3bc7（invalid_argument）')
    expect(error.title).toBe('参考图片下载失败')
    expect(error.message).toContain('连接中断')
    expect(error.suggestion).toContain('原图保留')
    expect(error.suggestion).not.toContain('生成参数')
    expect(error.category).toBe('download')
    expect(error.requestId).toBe('dbe21352-2581-4f3d-b623-0c178aeb3bc7')
    expect(error.errorCode).toBe('invalid_argument')
  })
  it('explains the discount channel size limit and retains the request ID', () => {
    const error = formatVideoGenerationError('参考素材总大小不能超过 50 MB（ReferenceMediaTotalSizeExceeded）（HTTP 422，request_id=limit-1）')
    expect(error.message).toContain('合计不能超过 50 MB')
    expect(error.suggestion).toContain('减少或压缩')
    expect(error.requestId).toBe('limit-1')
  })

  it.each([
    ['invalid_inputs', '参考音频合计 16.44 秒，最多 15 秒。'],
    ['ReferenceMediaTotalSizeExceeded', '参考素材共 54.3 MB，当前上限为 50 MB。'],
    ['OutputVideoSensitiveContentDetected', 'This specific shot failed the final review.'],
    ['UnexpectedValidatorV7', '字段 (duration) 校验失败。\n实际为 17 秒（最大 15 秒）。'],
  ])('shows the business message verbatim for %s', (code, message) => {
    const raw = message + '\n\nerror_code=' + code + '\nrequest_id=req-123\nparam=audios[1]\nHTTP 422'
    expect(formatVideoGenerationError(raw)).toMatchObject({
      message, raw, errorCode:code, requestId:'req-123', param:'audios[1]', httpStatus:422,
    })
  })

  it.each([
    ["input image 'content[2]' may contain real person Request id: upstream-123（InputImageSensitiveContentDetected.PrivacyInformation）", 2, 'InputImageSensitiveContentDetected.PrivacyInformation'],
    ['resource download failed: content[1].image_uri Request id: upstream-123（InvalidParameterValue）', 1, 'InvalidParameterValue'],
    ['resource download failed: content[1].video_url（InvalidParameter）（HTTP 400，request_id=upstream-123）', undefined, 'InvalidParameter'],
    ['output video may contain sensitive information Request id: upstream-123（OutputVideoSensitiveContentDetected）', undefined, 'OutputVideoSensitiveContentDetected'],
  ])('keeps technical fields for historical records', (raw, index, code) => {
    const detail = formatVideoGenerationError(String(raw))
    expect(detail.referenceImageNumber).toBe(index)
    expect(detail.errorCode).toBe(code)
    expect(detail.requestId).toBe('upstream-123')
    expect(detail.message).not.toContain('Request id:')
  })

  it('does not remove parenthesized business text or normalize whitespace', () => {
    const message = '图片大小 (max) 不符合要求。\n按  50 MiB 校验。'
    expect(formatVideoGenerationError(message).message).toBe(message)
  })

  it('shows the transport cause without exposing a provider address', () => {
    const raw = '接口网络请求失败：连接接口超时（ConnectTimeout）；timed out'
    const detail = formatVideoGenerationError(raw)
    expect(detail.message).toBe(raw)
    expect(detail.message).toContain('连接接口超时')
    expect(detail.message).not.toMatch(/https?:\/\//)
  })
})
