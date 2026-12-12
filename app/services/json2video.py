"""Build the JSON2Video scenes from the approved shots and recordings."""
import math
import textwrap
from html import escape

from app.core import storage
from app.core.video_sections import section_headings
from app.core.video_timing import BODY_SECONDS, INTRO_SECONDS


def intro_scene(title: str) -> dict:
    # Keep the existing title card legible for both short and long Korean titles.
    width = max(13, math.ceil(math.sqrt(len(title) * 4)))
    lines = textwrap.wrap(" ".join(title.split()), width=width)
    size = min(66, 800 // max(map(len, lines)))
    return {"duration": INTRO_SECONDS, "elements": [
        {"type": "image", "src": storage.presigned_url("assets/intro/template_vertical.png"),
         "duration": INTRO_SECONDS, "resize": "cover"},
        {"type": "text", "text": "\n".join(lines), "duration": INTRO_SECONDS,
         "position": "custom", "x": 0, "y": 0, "settings": {
             "font-family": "Noto Sans KR", "font-size": f"{size}px", "color": "#FFFFFF",
             "font-weight": "700", "text-align": "left"}},
    ]}


def _text(text: str, start: float, duration: float, *, heading: bool) -> dict:
    return {
        "type": "text", "text": text, "start": start, "duration": duration,
        "position": "custom", "x": 52, "y": 92 if heading else 1176,
        "width": 760, "height": 70 if heading else 184,
        "settings": {
            "font-family": "Noto Sans KR", "font-size": "38px", "font-weight": "700",
            "color": "#ffffff", "background-color": "#0b203a" if heading else "#09111d",
            "text-align": "left" if heading else "center", "border-radius": "10px",
            "horizontal-position": "left" if heading else "center",
            "word-break": "keep-all",
        },
    }


def timed_scenes(rows: list[dict], source_durations: dict[str, float]) -> list[dict]:
    total = sum(row["durationSec"] for row in rows)
    if not 0 < total <= BODY_SECONDS:
        raise ValueError("본편 길이가 허용 범위를 벗어났습니다.")
    headings = iter(section_headings([cue["section"] for row in rows for cue in row["narrationCues"]]))
    scenes = []
    for row in rows:
        duration = row["durationSec"]
        key = row["sceneSourceKey"]
        seconds = source_durations.get(key)
        if seconds is None or not math.isfinite(seconds) or not 0 < seconds <= 4 * duration:
            raise ValueError("원본 장면 길이가 없거나 재생 속도 범위를 벗어났습니다.")
        src = storage.presigned_url(key)
        video = {
            "type": "video", "src": src, "resize": "contain", "position": "center-center",
            "muted": True, "duration": -1, "loop": 1,
        }
        if seconds > duration:
            video["speed"] = seconds / duration
        elements = [video]
        if seconds < duration:
            # Cover the last output frame boundary as well as the gap after it.
            hold = max(0, (math.floor(seconds * 25) - 1) / 25)
            elements.append({
                "type": "html", "width": 864, "height": 1536, "position": "center-center",
                "start": hold, "duration": duration - hold, "wait": 3,
                "html": (
                    '<style>html,body{width:100%;height:100%;padding:0;margin:0;background:black}'
                    'video{width:100%;height:100%;display:block;object-fit:contain}</style>'
                    '<video muted playsinline preload="auto" '
                    'onloadedmetadata="this.currentTime=Math.max(0,this.duration-0.001)" '
                    f'src="{escape(src, quote=True)}"></video>'
                ),
            })
        cues = row["narrationCues"]
        for index, cue in enumerate(cues):
            start = cue["start"]
            end = cues[index + 1]["start"] if index + 1 < len(cues) else duration
            if not (0 <= start < end <= duration and 0 < cue["seconds"] <= end - start + 0.00002):
                raise ValueError("문장 음성이 장면 또는 다음 문장의 시간을 벗어났습니다.")
            elements.extend([
                {"type": "audio", "src": storage.presigned_url(cue["audio_key"]), "start": start},
                _text(cue["text"], start, end - start, heading=False),
            ])
            heading = next(headings)
            if heading:
                elements.append(_text(heading, start, end - start, heading=True))
        scenes.append({"duration": duration, "elements": elements})
    return scenes


def legacy_heading_elements(description: str, heading: str) -> list[dict]:
    # Supplying custom elements replaces Make's default voice in older storyboards.
    return [
        {"type": "voice", "model": "elevenlabs-v4", "voice": "fHzGR8qcnsDR2uaj9r16",
         "text": description, "speed": 1, "volume": 1},
        _text(heading, 0, -2, heading=True),
    ]
