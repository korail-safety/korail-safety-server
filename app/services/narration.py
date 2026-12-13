"""Estimate storyboard timing. The approved voice is synthesized in the body render."""
import math
import re

from app.core.video_timing import BODY_SECONDS, CHARS_PER_SECOND

VOICE_ID = "fHzGR8qcnsDR2uaj9r16"
SPEED = 1.0
CUE_GAP = 0.25
OBSERVATION_SECONDS = 2.5
MAX_SPEECH_SECONDS = BODY_SECONDS - OBSERVATION_SECONDS
MAX_LINE_SECONDS = 9


def complete_line(text: str) -> bool:
    return bool(re.search(r"(?:다|요|까|오|죠|라|자)[.!?。！？][”’\"]?$", text.strip()))


def plan_line(section: str, text: str) -> dict:
    text = text.strip()
    return {"section": section, "text": text, "seconds": max(1, len(text) / CHARS_PER_SECOND)}


def time_shot(lines: list[dict], shot_count: int) -> tuple[list[dict], int]:
    cues = []
    start = 0.0
    for line in lines:
        cues.append({**line, "start": round(start, 5)})
        start += line["seconds"] + CUE_GAP
    duration = max(4, math.ceil(start - CUE_GAP + OBSERVATION_SECONDS / shot_count))
    return cues, duration


def fits_speech_budget(lines: list[dict]) -> bool:
    return sum(line["seconds"] for line in lines) <= MAX_SPEECH_SECONDS
