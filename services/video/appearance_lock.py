"""Remove stale costume guesses only where a pictured character owns the text."""
import re

_COSTUME = re.compile(
    r'\b(?:(?:washed|warm|cool|dark|light|deep|pale|faded)[ -]+)*'
    r'(?:gray|grey|blue|teal|navy|brown|white|black|red|green|silver|beige|ochre)'
    r'(?:[- ](?:gray|grey|blue|teal|brown|white|black|green))*'
    r'(?:[- ][A-Za-z]+){0,7}?\s+(?:robes?|clothing|outfits?|tunics?|gowns?|coats?|jackets?)\b'
    r'|(?:黛青|藏青|灰蓝|青灰|深褐|棕|褐|白|黑|灰|蓝|青|红|绿|银白)(?:色)?'
    r'(?:的|旧|粗布|绸面|暗纹|银纹|青缎|长|短){0,6}(?:道袍|长袍|衣袍|长衫|短打|外袍|衣服)', re.I)
_TOKEN = re.compile(r'<Subject\s+\d+>|@\{([^}]+)\}')


def lock_appearance(prompt, subjects, character_names, ordered_images):
    pictured = {s['name']: s for s in subjects if s['name'].partition('#')[0] in character_names and s.get('images')}
    if not pictured:
        return prompt, {'locks': [], 'corrections': []}
    identities = {}
    # The optimizer's subject numbers differ from image numbers. Resolve through
    # its retained named asset marker, never assume Subject N == Picture N.
    for line in prompt.splitlines():
        match = re.match(r'\s*(<Subject\s+\d+>)\s+is\b', line)
        names = re.findall(r'@\{([^}]+)\}', line)
        if match and names:
            identities[match[1]] = names[0] if names[0] in pictured else None
    corrections = []
    repeated_guesses = {}
    # Learn exact costume phrases only from an explicit pictured actor binding.
    # Unattributed recap/color sentences can repeat the same stale guess later.
    for line in prompt.splitlines():
        markers = list(_TOKEN.finditer(line))
        for match in _COSTUME.finditer(line):
            previous = [token for token in markers if token.end() <= match.start()]
            if not previous:
                continue
            token = previous[-1]
            name = token[1] if token[1] else identities.get(token[0])
            if name in pictured:
                repeated_guesses.setdefault(match[0].casefold(), set()).add(name)
    lines = []
    for line in prompt.splitlines(keepends=True):
        markers = list(_TOKEN.finditer(line))
        def replace(match):
            previous = [token for token in markers if token.end() <= match.start()]
            if previous:
                token = previous[-1]
                name = token[1] if token[1] else identities.get(token[0])
            else:
                owners = repeated_guesses.get(match[0].casefold(), set())
                name = next(iter(owners)) if len(owners) == 1 else None
            if name not in pictured:
                return match[0]
            # Never turn quoted dialogue into an instruction or change its words.
            before = line[:match.start()]
            if (before.rfind('<d>') > before.rfind('</d>') or before.count('“') > before.count('”')
                    or before.count('"') % 2):
                return match[0]
            replacement = '与角色参考图完全一致的服饰' if re.search('[\u4e00-\u9fff]', match[0]) else 'reference-matched outfit'
            corrections.append({'name': name, 'original': match[0], 'replacement': replacement})
            return replacement
        lines.append(_COSTUME.sub(replace, line))
    locks = [{'name': name, 'image_index': ordered_images.index(s['images'][0]) + 1}
        for name, s in pictured.items() if s['images'][0] in ordered_images]
    rendered = ''.join(lines)
    if locks:
        rendered += '\n【服饰锁定】' + '；'.join(f'{item["name"]}服饰唯一依据为[图{item["image_index"]}]' for item in locks)
        forms = {}
        for s in pictured.values():
            if s.get('asset_id') is not None:
                forms.setdefault(s['asset_id'], []).append(s)
        # A base identity and its wardrobe alias can resolve to exactly the same submitted views.
        multiple = [[s['name'] for s in group] for group in forms.values() if len(group) > 1 and
                    (len({tuple(s['images']) for s in group}) > 1 or sum('#' in s['name'] for s in group) > 1)]
        if multiple:
            rendered += '。同一人物已绑定多形态：' + '；'.join('、'.join(names) for names in multiple)
            rendered += '。各形态按自己的参考图保持服装、配色、饰边、材质和发型；形态切换仅按本镜原有剧情、时序和动作执行，保持同一张脸和身份，不添加第二个人，不自行增加换装。其他人物保持各自同一套服饰。'
        else:
            rendered += '。连续场景保持同一套服装、配色、饰边、材质和发型；'
        rendered += '不要从路人或旧稿猜衣服。尾帧只辅助姿态站位，若其中服饰已错，须按角色图纠正。'
    return rendered, {'locks': locks, 'corrections': corrections}
