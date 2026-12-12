"""각 장면에 상단 교육 구간 제목을 입힌 뒤 합성기에 전달한다."""

import hashlib
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFont

from app.core import storage


def korean_font(size: int):
    fonts = (
        ("/System/Library/Fonts/AppleSDGothicNeo.ttc", 6),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 1),
        ("/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf", 0),
    )
    for path, index in fonts:
        if Path(path).exists():
            return ImageFont.truetype(path, size, index=index)
    raise RuntimeError("구간 제목을 표시할 한글 글꼴을 찾지 못했습니다.")


def _heading_image(text: str, width: int, output: Path) -> None:
    size = max(12, round(width * 0.044))
    font = korean_font(size)

    padding = round(size * 0.6)
    panel_width = round(font.getlength(text)) + 2 * padding
    panel_height = round(size * 1.85)
    panel = Image.new("RGBA", (panel_width, panel_height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(panel)
    draw.rounded_rectangle((0, 0, panel_width - 1, panel_height - 1), radius=round(size * 0.22),
                           fill=(11, 32, 58, 235))
    draw.text((padding, panel_height / 2), text, font=font, anchor="lm", fill="white")
    panel.save(output)


def overlay_sections(source: Path, output: Path, changes: list[tuple[float, str]]) -> None:
    """초 단위 구간 시작 시각. 첫 시작 전(예: 인트로)에는 원래 화면을 표시한다."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-f", "mov", "-protocol_whitelist", "file",
         "-select_streams", "v:0", "-show_entries", "stream=width", "-of", "csv=p=0", str(source)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    width = int(probe.stdout.strip())
    with TemporaryDirectory(prefix="korail-headings-") as directory:
        args = ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-i", str(source)]
        filters = []
        previous = "0:v:0"
        for i, (start, heading) in enumerate(changes, start=1):
            panel = Path(directory) / f"{i}.png"
            _heading_image(heading, width, panel)
            args += ["-i", str(panel)]
            when = f"gte(t,{start})"
            if i < len(changes):
                when += f"*lt(t,{changes[i][0]})"
            filters.append(f"[{previous}][{i}:v]overlay=x=main_w*0.06:y=main_h*0.06:enable='{when}'[v{i}]")
            previous = f"v{i}"
        subprocess.run(
            args + ["-filter_complex", ";".join(filters), "-map", f"[{previous}]", "-map", "0:a?",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p",
                    "-c:a", "copy", "-movflags", "+faststart", str(output)],
            capture_output=True, check=True, timeout=180,
        )


def labeled_scene_key(source_key: str, heading: str) -> str:
    etag = storage.object_etag(source_key)
    version = hashlib.sha256(f"v1/{etag}/{heading}".encode()).hexdigest()[:20]
    output_key = f"{source_key[:-4]}.section-{version}.mp4"
    if not storage.exists(output_key):
        with TemporaryDirectory(prefix="korail-section-") as directory:
            source = Path(directory) / "source.mp4"
            output = Path(directory) / "labeled.mp4"
            storage.download_file(source_key, source)
            overlay_sections(source, output, [(0, heading)])
            storage.upload_video(output_key, output)
    return output_key
