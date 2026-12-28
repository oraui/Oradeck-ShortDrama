"""Muse-specific input evidence and deterministic output checks; no paid calls."""
import re

REVISION = 'muse-director-v2'
HEADINGS = ['参考素材职责','人物与空间锁定','运镜路径','动作与运镜时间轴','对白与口型归属','首尾接戏','成片约束']


def validate_selection(facts, caps):
    from fastapi import HTTPException
    seconds = facts['duration']
    if not caps.duration_min <= seconds <= caps.duration_max or (caps.duration_choices and seconds not in caps.duration_choices):
        raise HTTPException(422, f'Muse 本次通道仅支持 {list(caps.duration_choices) or str(caps.duration_min)+"–"+str(caps.duration_max)} 秒；'
            '请按动作和对白拆镜，不会自动截短原分镜。')
    counts={kind:sum(item['type']==kind for item in facts.get('submitted_media',[])) for kind in ('image','audio','video')}
    if facts['generation_mode'] not in caps.generation_modes or facts['aspect_ratio'] not in caps.aspect_ratios:
        raise HTTPException(422,'Muse 不支持所选模式或画幅，请按当前模型能力选择')
    if counts['image']>caps.max_reference_images or counts['audio']>caps.max_reference_audios or counts['video']>caps.max_reference_videos:
        raise HTTPException(422,'Muse 参考素材超出当前通道能力：仅允许真实图片位，不支持的声音/视频不可伪装成已提交')


def speech_contract(tracks):
    from services.storyboard.speech_tracks import spoken_parts
    result=[]
    for field in ('dialogue','narration'):
        for line in (tracks or {}).get(field,[]) or []:
            if not isinstance(line,str):continue
            try:
                start,name,text=spoken_parts(line)
            except ValueError:continue
            result.append({'speaker':name,'text':text,'kind':field,'source_start':start})
    return sorted(result,key=lambda item:item['source_start'])


async def context_for_scene(scene, generic_prompt=None):
    from services.video.asset_resolver import normalize_selected_variant_ids, select_asset_variants
    from services.storyboard.cinematography import episode_input
    from services.storyboard.direction_sources import plan_is_current
    await scene.fetch_related('chapter','assets')
    selected=normalize_selected_variant_ids((scene.metadata or {}).get('asset_variant_ids'))
    designs=[]
    for asset in scene.assets:
        await asset.fetch_related('variants')
        variants=select_asset_variants(asset,scene.chapter.number,selected)
        for variant in variants:
            qualified=variant and ('@{'+asset.canonical_name+'#'+variant.name+'}') in (generic_prompt or scene.prompt or '')
            name=asset.canonical_name+(('#'+variant.name) if variant and (qualified or len(variants)>1) else '')
            designs.append({'name':name,'variant_name':variant.name if variant else None,
                'type':{1:'人物',2:'场景',3:'道具'}.get(asset.asset_type,asset.asset_type),
                'description':(variant.description or variant.base_traits) if variant else asset.description or asset.base_traits or '',
                'has_design_image':bool(variant.images if variant else asset.main_image),
                'image_is_not_automatically_attached':True})
    _,rows,facts,_=await episode_input(scene.chapter_id)
    index=next(i for i,row in enumerate(rows) if row.id==scene.id)
    stored=(scene.metadata or {}).get('cinematography') or {}
    valid=bool(stored.get('plan')) and plan_is_current(stored,facts['shots'][index],facts,facts['shots'][index-1] if index else None)
    nxt=rows[index+1] if index+1<len(rows) else None
    next_stored=((nxt.metadata or {}).get('cinematography') or {}) if nxt else {}
    next_valid=bool(next_stored.get('plan')) and plan_is_current(next_stored,facts['shots'][index+1],facts,facts['shots'][index])
    next_plan=next_stored['plan'] if next_valid else {}
    speech=speech_contract(scene.prompt_params)
    for item in speech:
        candidates=[design['name'] for design in designs if design['name'].partition('#')[0]==item['speaker']]
        if len(candidates)==1:
            item['binding']=candidates[0]
    return {'shot_description':scene.description,'source_duration':scene.duration,'asset_designs':designs,
        'speech_contract':speech,
        'speech_contract_authoritative':any(key in (scene.prompt_params or {}) for key in ('dialogue','narration')),
        'direction_plan':stored.get('plan') if valid else None,'direction_needs_update':bool(stored.get('plan')) and not valid,
        'next_opening':{'description':nxt.description,'transition':next_plan.get('transition'),
            'start_states':next_plan.get('start_states')} if nxt else None,
        'single_image_policy':'Only submitted_media is attached. A continuity tail may replace that sole image at generation. '
            'Use one complete composed scene for multi-character identity; asset_designs are text evidence only.'}


def section(prompt,name):
    match=re.search(r'【'+re.escape(name)+r'】\s*(.*?)(?=\n\s*【|\Z)',prompt,re.S)
    return match[1] if match else ''


def use_actual_tail(prompt):
    """The only image slot changed since optimization; never retain its old role."""
    from prompts.video_optimizer import asset_markers
    previous=section(prompt,'参考素材职责')
    roles=('本次唯一[图1]为上一镜实际尾帧，替代优化时的角色/场景设计附件；'
        '按其中实际可见的人物、服饰、姿态、位置、道具与光线承接连续动作。'
        '它不是所有独立素材的造型合成图，不得声称其他设计图也已上传；'
        '不可见的人物只保留本镜文字身份与已确认位置，不从人群中凭空变出。')
    markers='、'.join(sorted(asset_markers(previous)))
    if markers:
        roles+='\n本镜身份绑定（只有尾帧实际可见者具备图像证据，其余仅文字设定）：'+markers+'。'
    return prompt.replace(previous,roles+'\n',1) if previous else '【参考素材职责】\n'+roles+'\n'+prompt


def validate_prompt(prompt,facts):
    for name in HEADINGS:
        if not section(prompt,name).strip():
            raise ValueError('Muse 专项稿缺少已填写部分：【'+name+'】')
    if re.search(r'<(?:Subject|Picture|Audio)\s*[^>]*>|\bS\d+\b|@(?:image|audio|video|音频|视频)\d+|https?://|\b(?:TODO|TBD)\b|待填|待补|\[(?:角色名|场景名|占位)\]|@\{[^}]*:',prompt,re.I):
        raise ValueError('Muse 专项稿含未解析占位、其他模型专用编号或素材URL，请写完整自然语言和真实资产绑定')
    from prompts.video_optimizer import asset_markers, validate_media_numbers
    context=facts.get('muse_context') or {}
    allowed=asset_markers(facts['generic_prompt'])
    allowed.update('@{'+item['name']+'}' for item in context.get('asset_designs',[]))
    allowed.update('@{'+item.get('binding',item['speaker'])+'}' for item in context.get('speech_contract',[]))
    if asset_markers(prompt)-allowed:
        raise ValueError('Muse 专项稿新增了未绑定资产或人物占位：'+'、'.join(sorted(asset_markers(prompt)-allowed)))
    validate_media_numbers(prompt,facts,'muse_video')
    timeline=section(prompt,'动作与运镜时间轴')
    spans=list(re.finditer(r'(?m)^\s*(\d+(?:\.\d+)?)s\s*[-–—]\s*(\d+(?:\.\d+)?)s\s*[：:]\s*(.+)$',timeline))
    if not spans:raise ValueError('Muse 时间轴必须逐行使用实际数字，如 0s-2s：动作')
    cursor=0.0
    for span in spans:
        start,end=float(span[1]),float(span[2])
        if abs(start-cursor)>.001 or end<=start or end>facts['duration']+.001:
            raise ValueError('Muse 动作时间轴存在重叠、空档或超时；必须从0连续覆盖本次实际时长')
        cursor=end
    if abs(cursor-facts['duration'])>.001:raise ValueError('Muse 最后一段必须结束于本次实际时长')
    # Catch stale 00:13 / 13s references outside the validated timeline too.
    # A spoken line may mention waiting 30 seconds without occupying 30 seconds.
    timed_text=prompt.replace(section(prompt,'对白与口型归属'),'')
    for match in re.finditer(r'(?<![\w.])(\d+(?:\.\d+)?)\s*(?:s\b|秒)|(?<!\d)(\d{2}):(\d{2})(?:\.(\d+))?',timed_text,re.I):
        seconds=float(match[1]) if match[1] else int(match[2])*60+int(match[3])+float('0.'+(match[4] or '0'))
        if seconds>facts['duration']+.001:raise ValueError('Muse 稿保留了超过本次时长的旧时间码，请拆镜或重新安排动作')
    contract=(facts.get('muse_context') or {}).get('speech_contract',[])
    dialogue=section(prompt,'对白与口型归属')
    validate_dialogue(dialogue, contract, authoritative=context.get('speech_contract_authoritative', False))


def validate_dialogue(dialogue, contract, *, authoritative):
    prior=-1
    for item in contract:
        name=item.get('binding',item['speaker']) if item['kind']=='dialogue' else item['speaker']
        expected=('@{'+name+'}' if item['kind']=='dialogue' else name)+'：'+item['text']
        at=dialogue.find(expected,prior+1)
        if at<0:raise ValueError('Muse 必须逐字保留说话者与对白顺序：'+expected)
        prior=at
    if authoritative:
        written=re.findall(r'(?m)^\s*(@\{[^}]+\}：[^\n]+)',dialogue)
        expected=['@{'+item.get('binding',item['speaker'])+'}：'+item['text']
            for item in contract if item['kind']=='dialogue']
        if [line.strip() for line in written]!=expected:
            raise ValueError('Muse 对白栏新增或改写了说话者/台词，请逐行保留原话，口型指令另起句')


def validate_wire(prompt, image_count):
    # All actual host markers must have become provider references before POST.
    if re.search(r'@\{|\[图\d+\]|<(?:Subject|Picture|Audio)\s|\b(?:TODO|TBD)\b|待填|待补',prompt,re.I):
        raise ValueError('Muse 最终请求仍含未解析素材标记或占位，本地已拦截，未提交生成')
    validate_media_tokens(prompt, image_count)


def validate_media_tokens(prompt, image_count):
    for match in re.finditer(r'@(image|audio|video|图片|音频|视频)(\d+)',prompt,re.I):
        if match[1].lower() not in {'image','图片'} or not 1<=int(match[2])<=image_count:
            raise ValueError('Muse 最终请求引用了未提交的图片或不支持的音视频，本地已拦截')
