"""Project-selected grading direction for the final MiniMax H3 generation prompt."""

GRADES = {
    'neutral': 'Balance diffuse whites and greys to neutral under the scene light. Give faces natural '
        'midtones and separate skin, costume and background hues. Keep any amber bounce local to the lit surfaces.',
    'cool': 'Keep skin and lit whites neutral. Allow a restrained cool bias in ambient shadows, '
        'with clean separation from the highlights and no cyan cast on faces.',
    'warm': 'Keep warmth in motivated highlights and local reflections. Retain believable skin tones '
        'and neutral to slightly cool shadows; pale fabric retains its own colour.',
}


def grading_instruction(model_type, grade):
    if model_type not in {'minimax_h3', 'minimax_h3_autodl'} or grade not in GRADES:
        return ''
    return ('[Project colour grade] Apply this grade throughout the shot, overriding conflicting grading '
            'cues in the draft or the reference frames. ' + GRADES[grade] +
            ' Preserve the scripted time of day, light direction, complexion and costume dyes. '
            'Retain texture in shadows, a clean black point and gentle highlight roll-off. '
            'Avoid an overall ochre wash, faded grey veil or sepia filter.')
