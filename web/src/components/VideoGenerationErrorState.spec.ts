import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import VideoGenerationErrorState from './VideoGenerationErrorState.vue'

const privacyError = "视频供应商请求失败：The request failed because the input image 'content[3]' may contain real person. Request id: req-123 (InputImageSensitiveContentDetected.PrivacyInformation)（HTTP 400，request_id=req-123）"
const downloadError = '视频供应商请求失败：The parameter `content[1].image_uri` specified in the request is not valid: resource download failed. (InvalidParameterValue)（HTTP 400，request_id=req-400）'

describe('VideoGenerationErrorState', () => {
  it('shows changed direction inputs and navigates to planning instead of resubmitting a video', async () => {
    const wrapper = mount(VideoGenerationErrorState, { props: {
      error: '运镜方案需要更新：第 2 镜的画面提示词、时长已改变。请在「运镜与接戏」核对并更新规划',
    } })
    expect(wrapper.text()).toContain('请更新本集运镜方案')
    expect(wrapper.text()).toContain('第 2 镜的画面提示词、时长已改变')
    expect(wrapper.text()).toContain('尚未提交视频生成')
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('reviewDirection')).toHaveLength(1)
    expect(wrapper.emitted('retry')).toBeUndefined()
  })
  it('queries the original platform review task without offering another generation', async () => {
    const wrapper = mount(VideoGenerationErrorState, { props: {
      error: '平台未能确认提交 Request id: receipt-123（PlatformSubmissionReview）',
    } })
    expect(wrapper.text()).toContain('平台提交结果待核对')
    expect(wrapper.text()).toContain('暂勿重复生成')
    expect(wrapper.text()).toContain('receipt-123')
    expect(wrapper.text()).not.toContain('重新生成')
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('recheck')).toHaveLength(1)
    expect(wrapper.emitted('retry')).toBeUndefined()
  })
  it.each(['light', 'dark'])('explains output moderation without blaming a reference in %s mode', async theme => {
    document.documentElement.dataset.appTheme = theme
    try {
      const wrapper = mount(VideoGenerationErrorState, { props: {
        error: '视频生成失败，请检查生成内容或联系管理员（OutputVideoSensitiveContentDetected）',
      } })
      expect(wrapper.get('.video-generation-error > strong').text()).toBe('视频生成失败')
      expect(wrapper.text()).toContain('视频生成失败，请检查生成内容或联系管理员')
      expect(wrapper.find('.video-generation-error__reference').exists()).toBe(false)
      expect(wrapper.get('.video-generation-error__technical').text()).toContain('OutputVideoSensitiveContentDetected')
      expect(wrapper.emitted('retry')).toBeUndefined()
      await wrapper.get('button').trigger('click')
      expect(wrapper.emitted('retry')).toHaveLength(1)
    } finally {
      delete document.documentElement.dataset.appTheme
    }
  })

  it('shows the asset nickname and locates the rejected reference', async () => {
    const wrapper = mount(VideoGenerationErrorState, {
      props: {
        error: privacyError,
        reference: {
          number: 3,
          url: '/media/chen.png',
          label: '陈经理',
          source: 'asset',
          assetId: 2,
        },
      },
    })

    expect(wrapper.text()).toContain('陈经理')
    expect(wrapper.get('.video-generation-error__message').text()).toContain("The request failed because the input image 'content[3]' may contain real person.")
    expect(wrapper.get('.video-generation-error__reference img').attributes('src')).toBe('/media/chen.png')
    await wrapper.get('[aria-label="定位参考图 陈经理"]').trigger('click')
    expect(wrapper.emitted('locateReference')).toEqual([[3]])
  })

  it('下载失败时显示问题参考图昵称与定位按钮', async () => {
    const wrapper = mount(VideoGenerationErrorState, {
      props: {
        error: downloadError,
        reference: {
          number: 1,
          url: '/media/li.png',
          label: '李七夜',
          source: 'asset',
          assetId: 2,
        },
      },
    })

    expect(wrapper.text()).toContain('李七夜')
    expect(wrapper.get('.video-generation-error__message').text()).toContain('resource download failed.')
    expect(wrapper.get('.video-generation-error__reference img').attributes('src')).toBe('/media/li.png')
    await wrapper.get('[aria-label="定位参考图 李七夜"]').trigger('click')
    expect(wrapper.emitted('locateReference')).toEqual([[1]])
  })
})
