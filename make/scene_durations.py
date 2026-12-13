import json
import re
from urllib.parse import unquote, urlsplit

import requests


def mp4_seconds(url):
    # Read atom headers only. Skip the media payload even when moov is at EOF.
    start, data, length = -1, b'', None
    def read(pos, count):
        nonlocal start, data, length
        if not (start <= pos and pos + count <= start + len(data)):
            with requests.get(url, headers={'Range': f'bytes={pos}-{pos + 4095}'},
                              timeout=5, allow_redirects=False, stream=True) as r:
                if r.status_code != 206:
                    raise ValueError('Expected a byte range from the scene object')
                length = int(r.headers['Content-Range'].rsplit('/', 1)[1])
                data, start = r.raw.read(4096), pos
        chunk = data[pos-start:pos-start+count]
        if len(chunk) != count:
            raise ValueError('Incomplete MP4 header')
        return chunk

    pos, container_end, in_movie = 0, None, False
    for _ in range(128):
        head = read(pos, 16)
        size, kind, header = int.from_bytes(head[:4], 'big'), head[4:8], 8
        if size == 1:
            size, header = int.from_bytes(head[8:16], 'big'), 16
        end = container_end or length
        if size == 0:
            size = end - pos
        if size < header or pos + size > end:
            break
        if not in_movie and kind == b'moov':
            container_end, in_movie, pos = pos + size, True, pos + header
        elif in_movie and kind == b'mvhd':
            version = read(pos + header, 1)[0]
            if version not in (0, 1):
                break
            offset, width = (12, 4) if version == 0 else (20, 8)
            if header + offset + 4 + width > size:
                break
            timing = read(pos + header + offset, 4 + width)
            scale, ticks = int.from_bytes(timing[:4], 'big'), int.from_bytes(timing[4:], 'big')
            if scale and 0 < ticks < 2**(8*width)-1:
                return ticks / scale
            break
        else:
            pos += size
        if pos >= (container_end or length):
            break
    raise ValueError('Missing scene duration in MP4')


def scene_durations(scene_list):
    scenes = json.loads('[' + scene_list + ']')
    result = {}
    for scene in scenes:
        url = next(e['src'] for e in scene['elements'] if e['type'] == 'video')
        target = urlsplit(url)
        key = re.search(r'(?:^|/)(scenes/[0-9a-f-]{36}/[0-9]+/[0-9]+[.]mp4)$', unquote(target.path))
        if target.scheme != 'https' or not (target.hostname or '').endswith('.amazonaws.com') or not key:
            continue
        try:
            result[key[1]] = mp4_seconds(url)
        except (ValueError, KeyError, OSError, requests.RequestException):
            continue
    return result
