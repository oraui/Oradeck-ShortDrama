import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import { api } from '@/api'
import { defaultDirectionSettings, type CameraTechnique, type DirectionRow, type DirectionReport } from '@/shared/cinematography'
import ShotDirectionEditor from './ShotDirectionEditor.vue'

vi.mock('@/api', () => ({api: {saveShotDirection: vi.fn(), planShotDirection: vi.fn()}}))
const techniques: CameraTechnique[] = [{id: 'over_shoulder', name: '过肩镜头', english: 'Over-the-shoulder shot', category: '构图',
  intent: '对话与视线关系', execution: '从蒯夯右肩拍向栾无咎', continuity: '说话归属不随反打改变'}]
const row = (): DirectionRow => ({scene_id: 6, sequence: 6, plan: null, stale: false, video_id: null, audit: null,
  preferences: {camera_motion: null, state_continuity: null, techniques: null, notes: ''}, edit_version: 'first'})
const report = (value: DirectionRow): DirectionReport => ({settings: defaultDirectionSettings(), techniques, shots: [value], task: null})
beforeEach(() => vi.resetAllMocks())

describe('independent shot controls', () => {
  it('opens with reactive data and saves only this shot with the chosen technique', async () => {
    const data = reactive(row())
    vi.mocked(api.saveShotDirection).mockResolvedValue({data: report({...data, edit_version: 'next'})} as never)
    const wrapper = mount(ShotDirectionEditor, {props: {sceneId: 6, row: data, techniques}})
    await wrapper.get('.inherit input').setValue(false)
    expect(wrapper.text()).toContain('过肩镜头')
    await wrapper.get('.choice input').setValue(true)
    await wrapper.findAll('button').find(button => button.text() === '保存本镜选择')!.trigger('click')
    await flushPromises()
    expect(api.saveShotDirection).toHaveBeenCalledWith(6, {source_version: 'first', preferences: {
      camera_motion: true, state_continuity: null, techniques: ['over_shoulder'], notes: ''}})
    expect(api.planShotDirection).not.toHaveBeenCalled()
    expect(wrapper.emitted('report')).toHaveLength(1)
    expect(wrapper.text()).toContain('本镜选择已保存')
  })

  it('saves pending choices before requesting a single plan and asks to refresh', async () => {
    vi.mocked(api.saveShotDirection).mockResolvedValue({data: report({...row(), edit_version: 'next'})} as never)
    vi.mocked(api.planShotDirection).mockImplementation(async id => {
      expect(api.saveShotDirection).toHaveBeenCalledOnce()
      expect(id).toBe(6)
      return {data: {id: 'single'}} as never
    })
    const wrapper = mount(ShotDirectionEditor, {props: {sceneId: 6, row: row(), techniques}})
    await wrapper.findAll('button').find(button => button.text() === '规划本镜运镜与接戏')!.trigger('click')
    await flushPromises()
    expect(api.planShotDirection).toHaveBeenCalledOnce()
    expect(wrapper.emitted('refresh')).toHaveLength(1)
    expect(wrapper.emitted('report')).toHaveLength(1)
  })

  it('retains unsaved input when a newer remote plan arrives', async () => {
    const wrapper = mount(ShotDirectionEditor, {props: {sceneId: 6, row: row(), techniques}})
    await wrapper.get('textarea').setValue('从主角背后绕至正面')
    await wrapper.setProps({row: {...row(), edit_version: 'newer'}})
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('从主角背后绕至正面')
    expect(wrapper.text()).toContain('重新载入当前方案')
  })

  it('does not request planning when scene edits could not be saved', async () => {
    const wrapper = mount(ShotDirectionEditor, {props: {sceneId: 6, row: row(), techniques, beforeRun: async () => false}})
    await wrapper.findAll('button').find(button => button.text() === '规划本镜运镜与接戏')!.trigger('click')
    await flushPromises()
    expect(api.planShotDirection).not.toHaveBeenCalled()
    expect(api.saveShotDirection).not.toHaveBeenCalled()
    expect(wrapper.get('[role=alert]').text()).toContain('请先保存')
  })
})
