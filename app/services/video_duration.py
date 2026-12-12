"""완성 MP4의 재생 시간을 확인하고 필요할 때 영상과 음성을 함께 맞춘다."""

import json
import math
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core import storage


def media_seconds(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
         "-select_streams", "v:0", "-show_entries", "stream=codec_type:format=duration",
         "-of", "json", str(path)],
        check=True, capture_output=True, timeout=30,
    )
    info = json.loads(result.stdout)
    seconds = float(info["format"]["duration"])
    if not info["streams"] or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("MP4 영상 재생 시간을 확인할 수 없습니다.")
    return seconds


def verify_timed_body(key: str, expected: int, limit: int) -> tuple[str, int]:
    with TemporaryDirectory(prefix="korail-verify-") as directory:
        path = Path(directory) / "body.mp4"
        storage.download_file(key, path)
        actual = media_seconds(path)
    if not 0 < expected <= limit or actual > limit or abs(actual - expected) > 1 / 25:
        raise ValueError("완성 본편의 길이가 승인된 장면 합계와 다릅니다.")
    return key, expected


def fit_render(key: str, output_key: str, limit: int) -> tuple[str, int]:
    with TemporaryDirectory(prefix="korail-duration-") as directory:
        source = Path(directory) / "source.mp4"
        storage.download_file(key, source)
        seconds = media_seconds(source)
        if seconds <= limit:
            return key, math.ceil(seconds)

        # 프레임·오디오 패킷 단위 반올림 여유를 둔다. 끝 문장까지 모두 재생한다.
        speed = seconds / (limit - 0.12)
        # atempo는 각 단계를 2배 이하로 유지해야 오디오 샘플을 건너뛰지 않는다.
        stages = max(1, math.ceil(math.log2(speed)))
        audio_filter = ",".join([f"atempo={speed ** (1 / stages):.9f}"] * stages)
        fitted = Path(directory) / "fitted.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
             "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?",
             "-vf", f"setpts=PTS/{speed:.9f}", "-af", audio_filter,
             "-fps_mode", "cfr", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
             "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(fitted)],
            check=True, capture_output=True, timeout=180,
        )
        fitted_seconds = media_seconds(fitted)
        if fitted_seconds > limit:
            raise ValueError("보정한 MP4가 재생 시간 한도를 초과합니다.")
        storage.upload_video(output_key, fitted)
        return output_key, math.ceil(fitted_seconds)
