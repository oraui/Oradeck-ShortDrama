"""Read the shot's authored frames only while they still describe its source draft."""
import hashlib
import math


def current_panels(params, source, turns):
    board = (params or {}).get('authored_board') or {}
    if not isinstance(board, dict) or board.get('source_hash') != hashlib.sha256((source or '').encode()).hexdigest():
        return []
    frames = board.get('panels')
    if not isinstance(frames, list) or len(frames) != 9:
        return []
    seen = []
    last = -1
    for frame in frames:
        if not isinstance(frame, dict) or not isinstance(frame.get('image'), str) or not frame['image'].strip():
            return []
        at = frame.get('at')
        if type(at) not in (int, float) or not math.isfinite(at) or at < 0 or at <= last:
            return []
        last = at
        turn = frame.get('turn')
        if turn is not None:
            if type(turn) != int or not 1 <= turn <= len(turns) or at != turns[turn - 1]['start']:
                return []
            seen.append(turn)
    return frames if seen == list(range(1, len(turns) + 1)) else []
