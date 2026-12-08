"""Report-derived title card, added only during final composition."""
import html
import json
from pathlib import Path

from app.core import make_files, storage

INTRO_SECONDS = 3
TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "assets/intro/title-card-portrait.png"
TEMPLATE_KEY = "templates/intro/title-card-portrait-v1.png"


def title_lines(title: str | None) -> list[str]:
    text = " ".join((title or "").split()) or "철도 안전사고 사례 교육"
    # The analysis schema requests <=30 characters. Bound older/manual titles too.
    if len(text) > 30:
        text = text[:29].rstrip() + "…"
    if len(text) <= 15:
        return [text]
    candidates = [i for i, char in enumerate(text) if char == " " and 8 <= i <= 20]
    split = min(candidates, key=lambda i: abs(i - len(text) / 2)) if candidates else len(text) // 2
    return [text[:split].strip(), text[split:].strip()]


def build_intro_scene(title: str | None, image_url: str) -> dict:
    # Text supports HTML: escape report content before adding our line break.
    lines = title_lines(title)
    text = "<br>".join(html.escape(line) for line in lines)
    font_size = min(56, 700 // max(map(len, lines)))
    return {
        "comment": "3-second report topic card; no voice or music",
        "duration": INTRO_SECONDS,
        "elements": [
            {"type": "image", "src": image_url, "duration": INTRO_SECONDS, "resize": "cover"},
            {
                "type": "text", "style": "001", "text": text, "duration": INTRO_SECONDS,
                "x": 65, "y": 430, "width": 734, "height": 400,
                "settings": {
                    "font-family": "Noto Sans KR", "font-size": f"{font_size}px", "font-weight": "700",
                    "color": "#FFFFFF", "text-align": "center", "line-height": "1.4",
                    "vertical-position": "center", "horizontal-position": "center",
                },
            },
        ],
    }


def prepare_intro_scene_prefix(title: str | None) -> str:
    if not storage.object_exists(TEMPLATE_KEY):
        storage.upload_bytes(TEMPLATE_KEY, TEMPLATE_PATH.read_bytes(), "image/png")
    image_url = make_files.download_url(TEMPLATE_KEY, expires_in=24 * 60 * 60)
    # Make inserts this before the scene aggregator; the comma belongs to the prefix.
    return json.dumps(build_intro_scene(title, image_url), ensure_ascii=False) + ","
