"""Presentation rules for placing one attached sheet in the chosen draft."""
from prompts.skill_pack import read_skill
import json


def sheet_binding_rules(sheet, language):
    templates = json.loads(read_skill("storyboard_sheet_templates"))["en" if language == "en" else "zh"]
    generic = templates["video"]
    registry = json.loads(read_skill("video_prompt_models"))
    bindings = templates.get("model_binding", {})
    rules = {
        "general": {"line": "{image} " + generic, "headings": ["【角色 / 道具 / 场景引用】", "[Character / Prop / Location references]"]},
        **{key: dict(bindings[profile["skill"]]) for key, profile in registry.items()
           if profile["skill"] in bindings},
    }
    legacy = ["{image} " + templates["legacy_video"], templates["legacy_h3"]]
    if sheet.get('video_guidance'):
        legacy.append('{image} ' + sheet['video_guidance'])
    for rule in rules.values():
        rule['legacy_lines'] = legacy
    return rules


def sheet_binding_lines(sheet, marker):
    return {line.replace('{image}', marker) for locale in ('zh', 'en')
            for rule in sheet_binding_rules(sheet, locale).values()
            for line in [rule['line'], *rule['legacy_lines']]}


def remove_sheet_binding(prompt, sheet, marker):
    for line in sorted(sheet_binding_lines(sheet, marker), key=len, reverse=True):
        prompt = prompt.replace(line, '')
    return prompt.replace(marker, '')


def model_image_format(model_type):
    profile = json.loads(read_skill("video_prompt_models")).get(model_type, {})
    binding = json.loads(read_skill("storyboard_sheet_templates"))["en"].get("model_binding", {}).get(profile.get("skill"), {})
    return binding.get("image_format", "[图{}]")


def blocking_rules(language):
    templates = json.loads(read_skill("storyboard_sheet_templates"))
    local = "en" if language == "en" else "zh"
    lines = json.loads(read_skill("blocking_prompt"))
    registry = json.loads(read_skill("video_prompt_models"))
    rules = {"general": {"line": lines[local], "headings": ["空间关系：", "Spatial relations:"]}}
    for model, profile in registry.items():
        skill = profile["skill"]
        locale = "en" if skill == "h3-prompt-writing" else local
        template = templates[locale]
        if skill in template["model_binding"]:
            rules[model] = {"line": lines[locale], "headings": template["model_binding"][skill]["headings"]}
    return rules


def bind_blocking(prompt, rule, marker):
    if marker in prompt:
        return prompt
    lines = prompt.splitlines()
    insert = next((i + 1 for i, line in enumerate(lines)
                   if any(line.strip().startswith(h) for h in rule["headings"])), len(lines))
    lines.insert(insert, rule["line"].replace("{image}", marker))
    return "\n".join(lines)


def unbind_blocking(prompt: str, marker: str) -> str:
    if marker not in prompt:
        return prompt
    templates = json.loads(read_skill("blocking_prompt"))
    generated_lines = {line.replace("{image}", marker).strip() for line in templates.values()}
    return "\n".join(line.replace(marker, "") for line in prompt.splitlines()
                     if line.strip() not in generated_lines)
