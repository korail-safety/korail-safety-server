"""Build the JSON2Video scenes from the approved shots and recordings."""
import math
import textwrap
from html import escape

from app.core import storage
from app.core.video_sections import section_headings
from app.core.video_timing import BODY_SECONDS, INTRO_SECONDS
from app.services.narration import SPEED, VOICE_ID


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
    width = 760
    height = 70 if heading else 184
    padding_x = 24
    padding_y = 10 if heading else 14
    paragraphs = [" ".join(p.split()) for p in text.splitlines()]
    # A Hangul syllable fits in one em. Reserve the padding before wrapping,
    # and scale down for a long unspaced term or a cue with many lines.
    for size in range(38, 0, -1):
        columns = (width - 2 * padding_x) // size
        wrapper = textwrap.TextWrapper(width=columns, break_long_words=False, break_on_hyphens=False)
        lines = []
        for paragraph in paragraphs:
            lines.extend(wrapper.wrap(paragraph) or [""])
        text_height = len(lines) * size * 1.25
        if max(map(len, lines), default=0) <= columns and text_height <= height - 2 * padding_y:
            break
    display = escape("\n".join(lines))
    align = "left" if heading else "center"
    # 구간 제목은 진한 남색, 나레이션 자막은 뒤 화면이 비치도록 반투명 (불투명도 72%)
    color = "#0b203a" if heading else "rgba(9, 17, 29, 0.72)"
    return {
        "type": "html", "start": start, "duration": duration,
        "position": "custom", "x": 52, "y": 92 if heading else 1176,
        "width": width, "height": height,
        "html": (
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Noto+Sans+KR:wght@700">'
            # JSON2Video wraps this snippet in its own divs. Only style our two elements.
            f'<style>.korail-overlay{{position:absolute;top:0;left:0;width:{width}px;height:{height}px;'
            f'display:flex;align-items:center;justify-content:{"flex-start" if heading else "center"}}}'
            f'.korail-label{{white-space:pre;box-sizing:border-box;padding:{padding_y}px {padding_x}px;'
            f'border-radius:10px;background:{color};color:white;text-align:{align};'
            f'font:700 {size}px/1.25 "Noto Sans KR","Noto Sans CJK KR",sans-serif}}</style>'
            f'<div class="korail-overlay"><span class="korail-label" lang="ko">{display}</span></div>'
        ),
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
        {"type": "voice", "model": "elevenlabs-v4", "voice": VOICE_ID,
         "text": description, "speed": SPEED, "volume": 1},
        _text(heading, 0, -2, heading=True),
    ]


# 나레이션이 끝나자마자 다음 장면으로 넘어가거나 영상이 끝나면 뚝 끊겨 보인다.
# 문장마다 짧게 쉬고, 마지막 문장은 조금 더 길게 마지막 화면을 보여 준다.
# (합계는 스토리보드 예상 시간의 관찰 시간 OBSERVATION_SECONDS=2.5초와 비슷하게 맞춘다)
CUT_TAIL_SECONDS = 0.5
FINAL_TAIL_SECONDS = 1.2


def narrated_body_scenes(rows: list[dict], source_durations: dict[str, float]) -> list[dict]:
    """The voice sets the cut length. Captions and pictures end with it.

    목소리에 extra-time을 줘서 그만큼 장면이 길어진다 (장면은 가장 긴 요소에 맞춰 끝나고,
    영상·자막은 duration -2라 장면 끝까지 유지된다)."""
    cuts = []
    for row in rows:
        source = row["sceneSourceKey"]
        duration = source_durations.get(source)
        if not duration or duration <= 0:
            raise ValueError("장면 원본 길이를 확인할 수 없습니다.")
        url = storage.presigned_url(source)
        cues = row.get("narrationCues") or [
            {"text": row["description"], "start": 0, "section": None}
        ]
        for cue in cues:
            text = cue["text"].strip()
            if not text:
                raise ValueError("장면 내레이션이 비어 있습니다.")
            cuts.append((url, float(cue.get("start", 0)) % duration, text,
                         cue.get("section"), row.get("sectionHeading")))
    headings = section_headings([cut[3] for cut in cuts])
    scenes = []
    for number, ((url, seek, text, _, fallback), heading) in enumerate(zip(cuts, headings), start=1):
        tail = FINAL_TAIL_SECONDS if number == len(cuts) else CUT_TAIL_SECONDS
        elements = [
            {"type": "video", "src": url, "seek": seek, "muted": True,
             "duration": -2, "loop": -1, "resize": "contain"},
            {"type": "voice", "model": "elevenlabs-v4", "voice": VOICE_ID,
             "text": text, "volume": 1, "speed": SPEED, "extra-time": tail},
            _text(text, 0, -2, heading=False),
        ]
        if heading or fallback:
            elements.append(_text(heading or fallback, 0, -2, heading=True))
        scenes.append({"elements": elements})
    return scenes
