"""Persist rendered MP4s before acknowledging generation completion."""

from tempfile import SpooledTemporaryFile
from urllib.parse import urlsplit

import httpx

from app.core import storage

MAX_FINAL_VIDEO_BYTES = 512 * 1024 * 1024
RENDER_HOSTS = frozenset({"json2video-cdn1.s3.amazonaws.com"})


class FinalVideoMissingError(RuntimeError):
    """No stored file or render URL is available to recover the completed video."""


def ensure_final_video(generation_id: int, key: str, source_url: str | None) -> None:
    if key != f"videos/{generation_id}/final.mp4":
        raise ValueError("Unexpected final video key")
    if storage.object_exists(key):
        return  # Repeated callbacks must not redownload or overwrite a completed file.
    if not source_url:
        raise FinalVideoMissingError("Final video is not stored and the render URL is missing")

    url = urlsplit(source_url)
    if (
        url.scheme != "https" or url.hostname not in RENDER_HOSTS
        or url.port not in (None, 443) or url.username or url.password
        or not url.path.startswith("/clients/") or not url.path.endswith(".mp4")
    ):
        raise ValueError("Unsupported render URL")

    with SpooledTemporaryFile(max_size=8 * 1024 * 1024) as output:
        with httpx.stream(
            "GET", source_url, follow_redirects=False,
            timeout=httpx.Timeout(60.0, connect=10.0),
        ) as response:
            response.raise_for_status()
            declared_size = response.headers.get("content-length")
            if declared_size and int(declared_size) > MAX_FINAL_VIDEO_BYTES:
                raise ValueError("Rendered video exceeds the size limit")
            size = 0
            for chunk in response.iter_bytes(chunk_size=1024 * 1024):
                size += len(chunk)
                if size > MAX_FINAL_VIDEO_BYTES:
                    raise ValueError("Rendered video exceeds the size limit")
                output.write(chunk)
        output.seek(0)
        if size < 12 or output.read(12)[4:8] != b"ftyp":
            raise ValueError("Render result is not an MP4 file")
        if declared_size and size != int(declared_size):
            raise RuntimeError("Incomplete render download")
        output.seek(0)
        storage.upload_fileobj(key, output, "video/mp4")
    if not storage.object_exists(key):
        raise RuntimeError("Final video was not persisted")
