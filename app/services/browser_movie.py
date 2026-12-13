"""Validate the browser's MP4 against the body that was approved for this video."""
import hashlib
import math
import struct

from app.core.video_timing import BODY_SECONDS, INTRO_SECONDS


def _boxes(data: memoryview):
    pos = 0
    while pos < len(data):
        if len(data) - pos < 8:
            raise ValueError("Incomplete MP4 box")
        size, kind = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            header = 16
        elif size == 0:
            size = len(data) - pos
        if size < header or pos + size > len(data):
            raise ValueError("Invalid MP4 size")
        yield kind, data[pos + header:pos + size]
        pos += size


def _movie_info(data: bytes):
    duration = None
    media = []
    for kind, payload in _boxes(memoryview(data)):
        if kind == b"mdat":
            media.append(hashlib.sha256(payload).digest())
        elif kind == b"moov":
            for box, child in _boxes(payload):
                if box == b"mvhd":
                    version = child[0]
                    if version == 0:
                        scale, ticks = struct.unpack_from(">II", child, 12)
                    elif version == 1:
                        scale, ticks = struct.unpack_from(">IQ", child, 20)
                    else:
                        raise ValueError("Unknown movie header version")
                    if scale:
                        duration = ticks / scale
    if duration is None or duration <= 0 or not media:
        raise ValueError("Invalid movie")
    return duration, media


def final_duration(body: bytes, movie: bytes) -> int:
    try:
        body_seconds, original = _movie_info(body)
        seconds, media = _movie_info(movie)
        if (media[1:] == original and 0 < body_seconds <= BODY_SECONDS
                and abs(seconds - body_seconds - INTRO_SECONDS) < 0.001):
            return math.ceil(seconds)
    except (IndexError, ValueError, struct.error):
        pass
    raise ValueError("미리 본 본편과 3초 인트로가 포함된 MP4를 확인해 주세요.")
