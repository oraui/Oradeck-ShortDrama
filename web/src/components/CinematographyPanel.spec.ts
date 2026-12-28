import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/api'
import { cameraTechniques, defaultDirectionSettings, type DirectionReport, type ShotDirection } from '@/shared/cinematography'
import CinematographyPanel from './CinematographyPanel.vue'
import CinematographyShot from './CinematographyShot.vue'

vi.mock('@/api', () => ({mediaUrl: (value: string) => value, api: {
  cinematography: vi.fn(), updateNovel: vi.fn(), runCinematography: vi.fn(),
}}))

const report = (): DirectionReport => ({settings: {...defaultDirectionSettings(), camera_motion: true}, task: null,
  shots: [{scene_id: 1, sequence: 1, plan: null, stale: false, video_id: null, audit: null}]})
const wrappers: ReturnType<typeof mount>[] = []
beforeEach(() => {
  vi.resetAllMocks()
  vi.useFakeTimers()
  vi.mocked(api.cinematography).mockResolvedValue({data: report()} as never)
  vi.mocked(api.updateNovel).mockResolvedValue({} as never)
  vi.mocked(api.runCinematography).mockResolvedValue({} as never)
})
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount())
  vi.useRealTimers()
})
async function panel() {
  const wrapper = mount(CinematographyPanel, {props: {projectId: 1, chapterId: 2}})
  wrappers.push(wrapper)
  await flushPromises()
  const details = wrapper.get('.technique-library')
  const element = details.element as HTMLDetailsElement
  element.open = true
  await details.trigger('toggle')
  return wrapper
}

describe('episode technique selection', () => {
  it('loads all 18 choices locally and keeps checkbox changes pending until planning', async () => {
    const wrapper = await panel()
    expect(wrapper.findAll('.choice input')).toHaveLength(18)
    expect(api.cinematography).toHaveBeenCalledTimes(1)
    await wrapper.findAll('.choice input')[0].setValue(true)
    await wrapper.findAll('.choice input')[3].setValue(true)
    expect(api.updateNovel).not.toHaveBeenCalled()
    expect(api.runCinematography).not.toHaveBeenCalled()
    expect(wrapper.find('progress').exists()).toBe(false)
    expect(wrapper.text()).toContain('当前页面暂存')
    vi.mocked(api.runCinematography).mockImplementation(async () => {
      expect(api.updateNovel).toHaveBeenCalledOnce()
      return {} as never
    })
    await wrapper.findAll('button').find(button => button.text().includes('规划本集运镜与接戏'))!.trigger('click')
    await flushPromises()
    expect(api.updateNovel).toHaveBeenCalledWith(1, {cinematography_settings: {
      ...report().settings, preferred_techniques: [cameraTechniques[0].id, cameraTechniques[3].id],
    }})
    expect(api.runCinematography).toHaveBeenCalledWith(2, 'plan')
    expect(wrapper.text()).not.toContain('当前页面暂存')
  })

  it('retains pending choices through polling and stops planning if saving fails', async () => {
    const wrapper = await panel()
    await wrapper.findAll('.choice input')[0].setValue(true)
    await vi.advanceTimersByTimeAsync(10000)
    expect((wrapper.findAll('.choice input')[0].element as HTMLInputElement).checked).toBe(true)
    vi.mocked(api.updateNovel).mockRejectedValueOnce(new Error('保存失败'))
    await wrapper.findAll('button').find(button => button.text().includes('规划本集运镜与接戏'))!.trigger('click')
    await flushPromises()
    expect(api.runCinematography).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('当前页面暂存')
    expect(wrapper.get('[role=alert]').text()).toContain('保存失败')
  })
})

it('shows the chosen techniques alongside the underlying camera movement', () => {
  const plan: ShotDirection = {sequence: 1, continuity_group: 'room', transition: 'continuous', transition_reason: '同一场景',
    camera_move: 'dolly_in', camera_start: '过肩中景', camera_end: '人物近景', camera_path: '沿同侧推进并移焦',
    movement_reason: '揭示说话人反应', techniques: ['over_shoulder', 'rack_focus'], boundary_action: '保持站位', start_states: [], end_states: []}
  const wrapper = mount(CinematographyShot, {props: {row: {...report().shots[0], plan}}})
  wrappers.push(wrapper)
  expect(wrapper.get('summary').text()).toContain('过肩镜头 · 虚实焦切换')
  expect(wrapper.text()).toContain('主运动 推进')
  expect(wrapper.text()).toContain('方案采用技巧 过肩镜头 · 虚实焦切换')
})

it('shows confirmed storyboards as ready for direct reference generation without a written plan', () => {
  const wrapper = mount(CinematographyShot, {props: {row: {...report().shots[0], storyboard_confirmed: true}}})
  wrappers.push(wrapper)
  expect(wrapper.get('summary').text()).toContain('故事板主导')
  expect(wrapper.text()).toContain('使用参考模式可直接生成视频')
  expect(wrapper.text()).toContain('跨时空可关闭本镜人物接戏')
})
