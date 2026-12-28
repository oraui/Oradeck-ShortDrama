import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import CinematographyShot from './CinematographyShot.vue'
import type { DirectionRow } from '@/shared/cinematography'

describe('CinematographyShot', () => {
  it('shows explicit end subjects and current design locks separately from observed costumes', () => {
    const row: DirectionRow = {
      scene_id: 5, sequence: 5, video_id: null, stale: false,
      plan: { sequence: 5, continuity_group: 'market', transition: 'continuous', transition_reason: '同一场景',
        camera_move: 'dolly_in', camera_start: '人群外', camera_end: '卦桌前', camera_path: '穿过人群推进',
        movement_reason: '揭示人物', boundary_action: '端坐与敲锣持续', start_states: [], end_states: [] },
      appearance_locks: [{name:'栾无咎', asset_id:79}],
      presence_contract: {instruction: '末尾显露坐在桌后的栾无咎与旁边敲锣的蒯夯', required_end_names:['栾无咎','蒯夯']},
      audit: {status:'issues', confidence:.9, start_states:[], end_states:[{name:'栾无咎',posture:'sitting',position:'桌后',
        facing:'向前',held_props:[],action_phase:'等待',wardrobe:'棕色长袍',wardrobe_matches_reference:false}],
        camera_observation:'推进',boundary_observation:'尾态缺人',uncertain:[],contact_sheet:'',freeze_candidates:[],
        issues:[{severity:'error',at_seconds:12,category:'costume',evidence:'服饰与白衣设计图不符',suggestion:'跟随角色图'}]},
    }
    const wrapper=mount(CinematographyShot,{props:{row}})
    expect(wrapper.text()).toContain('必须出现的人物')
    expect(wrapper.text()).toContain('栾无咎、蒯夯')
    expect(wrapper.text()).toContain('换装请切换角色形态')
    expect(wrapper.text()).toContain('服饰记录 棕色长袍')
    expect(wrapper.text()).toContain('服饰与白衣设计图不符')
    expect(wrapper.text()).toContain('尚未代表成片实现')
  })
})
