"""Build the JSON2Video scenes from the approved shots and recordings."""
import hashlib
import math
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core import storage
from app.core.video_sections import section_headings
from app.core.video_timing import BODY_SECONDS
from app.services.video_duration import media_seconds


def _last_frame_url(source: Path, key: str) -> str:
    with source.open("rb") as video:
        digest = hashlib.file_digest(video, "sha256").hexdigest()[:20]
    image_key = f"{key.removesuffix('.mp4')}.last-{digest}.png"
    if not storage.exists(image_key):
        image = source.with_suffix(".png")
        # Decode only the tail and export its final frame; JSON2Video holds this still.
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-sseof", "-0.5",
            "-protocol_whitelist", "file", "-f", "mov", "-i", str(source),
            "-map", "0:v:0", "-vf", "reverse", "-frames:v", "1", str(image),
        ], check=True, capture_output=True, timeout=30)
        storage.upload_bytes(image_key, image.read_bytes(), "image/png")
    return storage.presigned_url(image_key)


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


def timed_scenes(rows: list[dict]) -> list[dict]:
    total = sum(row["durationSec"] for row in rows)
    if not 0 < total <= BODY_SECONDS:
        raise ValueError("본편 길이가 허용 범위를 벗어났습니다.")
    headings = iter(section_headings([cue["section"] for row in rows for cue in row["narrationCues"]]))
    scenes = []
    with TemporaryDirectory(prefix="korail-scene-duration-") as directory:
        source = Path(directory) / "source.mp4"
        for row in rows:
            duration = row["durationSec"]
            key = row["sceneSourceKey"]
            storage.download_file(key, source)
            seconds = media_seconds(source)
            video = {
                "type": "video", "src": storage.presigned_url(key), "resize": "contain",
                "position": "center-center", "muted": True, "duration": -1, "loop": 1,
            }
            if seconds > duration:
                video["speed"] = seconds / duration
            elements = [video]
            if seconds < duration:
                start_hold = math.floor(seconds * 25) / 25
                elements.append({
                    "type": "image", "src": _last_frame_url(source, key),
                    "position": "center-center", "resize": "contain",
                    "start": start_hold, "duration": duration - start_hold,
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
