from math import ceil


MAX_VIDEO_SECONDS = 30
INTRO_SECONDS = 3
BODY_SECONDS = MAX_VIDEO_SECONDS - INTRO_SECONDS
CHARS_PER_SECOND = 7  # Estimated Korean narration, including internal spaces and punctuation.


def narration_seconds(text: str) -> int:
    return ceil(len(text.strip()) / CHARS_PER_SECOND)
