"""Resolve a locally prepared H3 read-through for the exact cast and timed script."""
import hashlib
import json
import wave
from pathlib import Path

from config import settings


def guide_signature(scene_id, duration, speech, references):
    lines = [[e["speaker"], e["words"], e["start"], e["end"]] for e in speech]
    voices = [[r.reference_id, list(r.subjects)] for r in references]
    payload = json.dumps([scene_id, duration, lines, voices], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def resolve_dialogue_guide(signature, scene_id, duration, speech, references, caps):
    if not speech or not references or signature != guide_signature(scene_id, duration, speech, references):
        return None
    if len({r.url for r in references}) != len(references):
        return None
    folder = Path("video-references") / f"scene-{scene_id}-{signature}"
    names = [f"voice-{i + 1}.wav" for i in range(len(references))] + ["dialogue.wav"]
    tracks = []
    for name in names:
        relative = folder / name
        try:
            with wave.open(str(Path(settings.MEDIA_PATH) / relative), "rb") as wav:
                seconds = wav.getnframes() / wav.getframerate()
        except (OSError, EOFError, wave.Error, ZeroDivisionError) as error:
            raise ValueError("分镜对白参考音频缺失或无法读取，请重新制作。") from error
        if seconds <= 0 or not caps.reference_audio_duration_min <= seconds <= caps.reference_audio_duration_max:
            raise ValueError("分镜对白参考音频单段时长超出模型限制。")
        tracks.append({"url": "/media/" + relative.as_posix(), "duration": seconds})
    if len(tracks) > caps.max_reference_audios or sum(t["duration"] for t in tracks) > caps.reference_audio_total_duration_max + 0.001:
        raise ValueError("分镜对白参考音频数量或总时长超出模型限制。")
    return tracks
