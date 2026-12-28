"""Prepare optional line-art storyboard generation from a finished chapter's shots."""

import argparse
import json
import math
import re
import sys
from pathlib import Path
import tempfile


def read_settings(project):
    path = project / "novelvids.config.json"
    settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(settings, dict) or not isinstance(settings.get("storyboard_enabled", False), bool):
        raise ValueError("novelvids.config.json: storyboard_enabled must be a boolean")
    return settings


def set_enabled(project, settings, value):
    path = project / "novelvids.config.json"
    if settings.get("storyboard_enabled", False) == value:
        return
    settings["storyboard_enabled"] = value
    with tempfile.TemporaryDirectory(dir=project) as scratch:
        temp = Path(scratch) / path.name
        temp.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(path)


def panel_outline(actions, captions):
    if captions:
        return [f'{i}. {s}' for i, s in enumerate(captions, 1)]
    # Reserve a frame for each authored action before giving the longer beats more space.
    spans = [re.match(r'^\s*(\d+(?:\.\d+)?)s?\s*[-–—]\s*(\d+(?:\.\d+)?)s?\s*[:：]', s) for s in actions]
    weights = [max(.01, float(m[2]) - float(m[1])) if m else 1 for m in spans]
    if not all(math.isfinite(w) for w in weights):
        weights = [1] * len(actions)
    if len(actions) > 9:
        return [f'{i + 1}. ' + ' / '.join(actions[i * len(actions) // 9:(i + 1) * len(actions) // 9]) for i in range(9)]
    counts = [1] * len(actions)
    for _ in range(9 - len(actions)):
        i = max(range(len(actions)), key=lambda k: weights[k] / counts[k])
        counts[i] += 1
    result = []
    first = 1
    for action, count in zip(actions, counts):
        last = first + count - 1
        label = str(first) if count == 1 else f'{first}–{last}'
        result.append(f'{label}. {action}')
        first = last + 1
    return result


def prepare(board, templates):
    shots = board["shots"]
    if not isinstance(shots, list) or not shots:
        raise ValueError("Provide a non-empty shots list")
    jobs = []
    seen = set()
    visual_fields = ("time_setting", "environment", "spatial_relationships", "visual_prose", "blocking_map")
    for shot in shots:
        number = shot["sequence"]
        if type(number) is not int or number < 1 or number in seen:
            raise ValueError(f"Invalid or duplicate shot sequence: {number}")
        seen.add(number)
        prompt = shot["prompt"]
        if not isinstance(prompt, str) or not prompt.strip() or not shot.get("actions") or not shot.get("visual_prose"):
            raise ValueError(f"Shot {number} needs a finished prompt, initial frame and action timeline")
        visual = {key: shot[key] for key in visual_fields if shot.get(key)}
        actions = shot['actions']
        if not isinstance(actions, list) or not all(isinstance(s, str) and s.strip() for s in actions):
            raise ValueError(f"Shot {number} needs an ordered list of action descriptions")
        captions = shot.get('panel_captions')
        if captions is not None and not (isinstance(captions, list) and len(captions) == 9
                and all(isinstance(s, str) and s.strip() for s in captions)):
            raise ValueError(f"Shot {number} needs nine non-empty panel captions")
        outline = panel_outline(actions, captions)
        if captions:
            # The opening frame is already authored. Legacy visual_prose sometimes describes the entire shot.
            visual.pop('visual_prose', None)
        else:
            visual['camera'] = [seg.get('shot_size_and_camera') or seg.get('description') for seg in shot.get('segments', [])] or shot.get('shot_size_and_camera')
            visual['camera_movement'] = shot.get('camera_movement')
            for key in ('dialogue', 'narration'):
                if shot.get(key):
                    visual[key] = shot[key]
        # The panel sequence is last so the location reference cannot become a closing scene.
        jobs.append({"sequence": number, "file_stem": f"shot-{number:03}-board",
                     "image_prompt": templates["image"] + "\n\n" + json.dumps(visual, ensure_ascii=False)
                                     + "\n\n" + "\n".join(outline),
                     "video_prompt": prompt + "\n\n" + templates["video"]})
    return jobs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="production project root")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "on", "off"):
        commands.add_parser(name)
    job = commands.add_parser("prepare")
    job.add_argument("board", type=Path)
    job.add_argument("--language", choices=("zh", "en"), default="zh")
    args = parser.parse_args()
    try:
        settings = read_settings(args.project)
        if args.command in ("on", "off"):
            set_enabled(args.project, settings, args.command == "on")
        enabled = settings.get("storyboard_enabled", False)
        if args.command == "prepare":
            result = []
            if enabled:
                root = Path(__file__).resolve().parents[1]
                templates = root / "references/storyboard_sheet_templates.json"
                if not templates.exists():
                    templates = root / "novelvids-storyboard/references/storyboard_sheet_templates.json"
                source = args.project / args.board
                result = prepare(json.loads(source.read_text(encoding="utf-8")),
                                 json.loads(templates.read_text(encoding="utf-8"))[args.language])
        else:
            result = {"storyboard_enabled": enabled}
        print(json.dumps(result, ensure_ascii=not sys.stdout.isatty(), indent=2))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
