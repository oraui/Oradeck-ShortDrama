import { beforeEach, expect, it, vi } from 'vitest'
import { api } from '@/api'
import { cachedModelPrompt, resolveModelPrompt, sd25OptimizationRevision, seedanceOptimizationRevision, type OptimizationFacts } from './sceneModelPrompt'
import type { Scene, VideoGenerationModel } from '@/types'

vi.mock('@/api', () => ({ api: { optimizeScenePrompt: vi.fn() }, retryableStatusError: vi.fn() }))

beforeEach(() => vi.clearAllMocks())

it('H3 ignores unversioned imports and invalidates drafts when the tail changes the image budget', () => {
  const scene = {id: 1, sequence: 1, created_at: '', updated_at: '',
    prompt_params: {generic_prompt: '原稿', model_optimized_prompt: {model_type: 'minimax_h3', prompt: '旧稿'}}} as Scene
  const model = {model_type: 'minimax_h3'} as VideoGenerationModel
  const facts: OptimizationFacts = {generic_prompt: '原稿', duration: 15, aspect_ratio: '9:16',
    generation_mode: 'reference', submitted_media: [], optimization_revision: 'h3-channel-v1'}
  expect(cachedModelPrompt(scene, model, facts, {})).toBeUndefined()
  const versions = {minimax_h3: {input: JSON.stringify(facts), prompt: '新稿'}}
  expect(cachedModelPrompt(scene, model, facts, versions)).toBe('新稿')
  expect(cachedModelPrompt(scene, model, {...facts, submitted_media: [{type: 'image', label: '上一镜实际尾帧'}]}, versions)).toBeUndefined()
})

it('versions every Seedance family so old look drafts cannot bypass the craft upgrade', () => {
  expect(seedanceOptimizationRevision('seedance_2_5', 'realistic-general')).toBe('sd25-realism-v3:c346c75c')
  for (const type of ['seedance_2', 'seedance_2_fast', 'seedance_2_mini', 'seedance_2_5_flash']) {
    expect(seedanceOptimizationRevision(type, 'realistic-general')).toBe('cinematic-realism-v1:c346c75c')
  }
  expect(seedanceOptimizationRevision('minimax_h3', 'realistic-general')).toBeUndefined()
  const facts: OptimizationFacts = {generic_prompt:'原稿',duration:6,aspect_ratio:'9:16',generation_mode:'reference',submitted_media:[],
    optimization_revision:sd25OptimizationRevision('realistic-general')}
  const old = {...facts,optimization_revision:'sd25-realism-v2:c346c75c'}
  expect(cachedModelPrompt({id:1} as Scene, {model_type:'seedance_2_5'} as VideoGenerationModel,
    facts,{seedance_2_5:{input:JSON.stringify(old),prompt:'旧稿'}})).toBeUndefined()
})

it('versions SD2.5 by current project style and rejects old imported specialist text', () => {
  expect(sd25OptimizationRevision('realistic-general')).toBe('sd25-realism-v3:c346c75c')
  expect(sd25OptimizationRevision('realistic-general', '真人古装🙂')).toBe('sd25-realism-v3:7482af59')
  const scene = { id: 1, sequence: 1, created_at: '', updated_at: '',
    prompt_params: { generic_prompt: '原稿', model_optimized_prompt: { model_type: 'seedance_2_5', prompt: '旧CG稿' } } } as Scene
  const model = { model_type: 'seedance_2_5' } as VideoGenerationModel
  const facts: OptimizationFacts = { generic_prompt: '原稿', duration: 6, aspect_ratio: '9:16',
    generation_mode: 'reference', submitted_media: [], optimization_revision: sd25OptimizationRevision('realistic-general') }
  expect(cachedModelPrompt(scene, model, facts, {})).toBeUndefined()
  const versions = { seedance_2_5: { input: JSON.stringify(facts), prompt: '真人摄影稿' } }
  expect(cachedModelPrompt(scene, model, facts, versions)).toBe('真人摄影稿')
  expect(cachedModelPrompt(scene, model, { ...facts,
    optimization_revision: sd25OptimizationRevision('anime-japanese') }, versions)).toBeUndefined()
})

it.each(['seedance_2_5', 'seedance_2_5_flash'] as const)('reuses %s synchronously only while its optimization inputs match', async modelType => {
  const scene: Scene = { id: 1, sequence: 1, created_at: '', updated_at: '' }
  const model = { config_id: 1, model_type: modelType } as VideoGenerationModel
  const facts: OptimizationFacts = { generic_prompt: '@{少年}走向门口', duration: 6,
    aspect_ratio: '16:9', generation_mode: 'reference', submitted_media: [] }
  const prompt = '镜头缓缓推进，@{少年}走向门口。'
  const versions = { [modelType]: { input: JSON.stringify(facts), prompt } }
  expect(cachedModelPrompt(scene, model, facts, versions)).toBe(prompt)
  expect(await resolveModelPrompt(scene, model, facts, versions, new AbortController().signal)).toBe(prompt)
  expect(api.optimizeScenePrompt).not.toHaveBeenCalled()
  for (const change of [{ generic_prompt: '@{少年}停在门口' }, { duration: 8 }, { aspect_ratio: '9:16' },
    { submitted_media: [{ type: 'image' as const, label: '新增参考图' }] }]) {
    expect(cachedModelPrompt(scene, model, { ...facts, ...change }, versions)).toBeUndefined()
  }
})

it('reoptimizes a cached draft that lost named bindings even when the input text is unchanged', async () => {
  const facts: OptimizationFacts = { generic_prompt: '@{苏玄#少年}看着@{墓牌}', duration: 24,
    aspect_ratio: '16:9', generation_mode: 'reference', submitted_media: [] }
  const scene: Scene = { id: 1, sequence: 1, created_at: '', updated_at: '' }
  const model = { config_id: 1, model_type: 'wan_3' } as VideoGenerationModel
  const prompt = '[核心任务] @{苏玄#少年}看着@{墓牌}'
  vi.mocked(api.optimizeScenePrompt).mockResolvedValue({code: 0, message: '', data: {
    id: 'fixed', status: 3, task_type: 8, created_at: '',
    response_data: { scene_id: 1, model_type: 'wan_3', prompt },
  }})
  const result = await resolveModelPrompt(scene, model, facts, {wan_3: {input: JSON.stringify(facts), prompt: '苏玄看着墓牌'}}, new AbortController().signal)
  expect(api.optimizeScenePrompt).toHaveBeenCalledOnce()
  expect(result).toBe(prompt)
})
