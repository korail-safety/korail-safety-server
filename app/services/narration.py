"""Measure and reuse the exact Korean voice recording approved for each cue."""
import hashlib
import io
import math
import re
import wave

from app.core import storage
from app.core.video_timing import BODY_SECONDS

MODEL = "gpt-4o-mini-tts"
VOICE = "coral"
INSTRUCTIONS = "한국 철도 직원 교육용입니다. 한국어로 명료하고 차분하게 자연스러운 보통 속도로 읽고, 주어진 대본만 발음하세요. 영문 약어는 한국 현장 발음으로 읽으세요."
SAMPLE_RATE = 24000
CUE_GAP = 0.25
OBSERVATION_SECONDS = 2.5
MAX_SPEECH_SECONDS = BODY_SECONDS - OBSERVATION_SECONDS
MAX_LINE_SECONDS = 9


def complete_line(text: str) -> bool:
    return bool(re.search(r"(?:다|요|까|오|죠|라|자)[.!?。！？][”’\"]?$", text.strip()))


def record_line(client, video_id, section: str, text: str) -> dict:
    text = text.strip()
    digest = hashlib.sha256("\n".join((MODEL, VOICE, INSTRUCTIONS, text)).encode()).hexdigest()
    key = f"storyboards/{video_id}/narration/{digest}.wav"
    if storage.exists(key):
        wav = storage.read_bytes(key)
    else:
        pcm = client.with_options(timeout=90, max_retries=1).audio.speech.create(
            model=MODEL, voice=VOICE, instructions=INSTRUCTIONS, input=text, response_format="pcm",
        ).content
        if not pcm or len(pcm) % 2:
            raise ValueError("음성 샘플을 읽을 수 없습니다.")
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as out:
            out.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            out.writeframes(pcm)
        wav = buffer.getvalue()
        storage.upload_bytes(key, wav, "audio/wav")
    with wave.open(io.BytesIO(wav), "rb") as source:
        seconds = source.getnframes() / source.getframerate()
    return {"section": section, "text": text, "audio_key": key, "seconds": seconds}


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
