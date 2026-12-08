"""Section labels for final composition, independent of speech generation."""
import json

SECTION_LABELS = {
    "incident": "01  사건 경위",
    "action_taken": "02  당시 조치",
    "prevention": "03  재발방지",
}

# Current Make composition is 864 x 1536. Keep a separate panel with
# 40px horizontal and 20px vertical text-area insets.
LABEL_X, LABEL_Y = 56, 88
LABEL_WIDTH, LABEL_HEIGHT = 360, 104
LABEL_PADDING_X, LABEL_PADDING_Y = 40, 20
PANEL_HTML = (
    '<!doctype html><html><head><style>'
    'html,body{margin:0;width:100%;height:100%;background:transparent;overflow:hidden}'
    '.panel{box-sizing:border-box;width:100%;height:100%;'
    'background:rgba(8,30,58,0.88);border-left:6px solid #35DCE5}'
    '</style></head><body><div class="panel"></div></body></html>'
)


def _label_elements(section: str, start: float, duration: float) -> list[dict]:
    timing = {"start": start, "duration": duration,
              "fade-in": min(0.15, duration / 2), "fade-out": min(0.15, duration / 2)}
    return [
        {
            "type": "html", "html": PANEL_HTML, "wait": 0,
            "x": LABEL_X, "y": LABEL_Y, "width": LABEL_WIDTH, "height": LABEL_HEIGHT,
            **timing,
        },
        {
            "type": "text", "style": "001", "text": SECTION_LABELS[section],
            "x": LABEL_X + LABEL_PADDING_X, "y": LABEL_Y + LABEL_PADDING_Y,
            "width": LABEL_WIDTH - 2 * LABEL_PADDING_X,
            "height": LABEL_HEIGHT - 2 * LABEL_PADDING_Y, **timing,
            "settings": {
                "font-family": "Noto Sans KR", "font-size": "34px", "font-weight": "700",
                "color": "#FFFFFF", "text-align": "left", "horizontal-position": "left",
                "vertical-position": "center", "text-shadow": "none", "margin": "0px",
                "line-height": "1.2", "white-space": "pre",
            },
        },
    ]


def section_elements_by_index(clips: list[dict]) -> dict[str, str]:
    result = {}
    for clip in clips:
        ranges = []
        for segment in clip.get("narrationSegments", []):
            section = segment.get("section")
            start = segment["start"]
            end = min(start + segment["durationSec"], clip["durationSec"])
            # Older storyboards have no section: do not guess from scene order.
            if section not in SECTION_LABELS or start < 0 or end <= start:
                continue
            if ranges and ranges[-1]["section"] == section and ranges[-1]["end"] == start:
                ranges[-1]["end"] = end
            else:
                ranges.append({"section": section, "start": start, "end": end})
        elements = [element for item in ranges for element in _label_elements(
            item["section"], item["start"], item["end"] - item["start"],
        )]
        if elements:
            result[str(clip["index"])] = "," + ",".join(
                json.dumps(element, ensure_ascii=False) for element in elements
            )
    return result
