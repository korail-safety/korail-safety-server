"""Assemble measured shots with the recordings used to approve the storyboard."""
import subprocess
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw
from app.core import storage
from app.core.video_sections import section_headings
from app.core.video_timing import BODY_SECONDS
from app.services.narration import SAMPLE_RATE
from app.services.section_overlay import korean_font
from app.services.video_duration import media_seconds

WIDTH, HEIGHT, FPS = 864, 1536, 25


def _overlay_panel(text, heading, path):
    image = Image.new("RGBA", (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(image)
    font = korean_font(38)
    x, y = 52, 92
    draw.rounded_rectangle((x, y, x + font.getlength(heading) + 44, y + 68), radius=10, fill=(11, 32, 58, 235))
    draw.text((x + 22, y + 34), heading, font=font, anchor="lm", fill="white")
    words = text.split()
    lines = [""]
    for word in words:
        candidate = (lines[-1] + " " + word).strip()
        if lines[-1] and font.getlength(candidate) > WIDTH * .83:
            lines.append(word)
        else:
            lines[-1] = candidate
    text = "\n".join(lines)
    box = draw.multiline_textbbox((0, 0), text, font=font, align="center", spacing=9, anchor="ma")
    y = int(HEIGHT * .88) - box[3]
    draw.rounded_rectangle((WIDTH/2 + box[0]-18, y+box[1]-12, WIDTH/2+box[2]+18, y+box[3]+12),
                           radius=10, fill=(9, 17, 29, 220))
    draw.multiline_text((WIDTH/2,y), text, fill="white", font=font, align="center", spacing=9, anchor="ma")
    image.save(path)


def _ffmpeg(args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], check=True, capture_output=True, timeout=240)


def render_narrated_body(rows, output_key):
    total = sum(row["durationSec"] for row in rows)
    if not 0 < total <= BODY_SECONDS:
        raise ValueError("스토리보드 본편 시간 초과")
    headings = iter(section_headings([cue["section"] for row in rows for cue in row["narrationCues"]]))
    audio = bytearray(total * SAMPLE_RATE * 2)
    with TemporaryDirectory(prefix="korail-measured-") as temp:
        work = Path(temp)
        elapsed = 0
        for index, row in enumerate(rows):
            source = work / f"source{index}.mp4"
            storage.download_file(row["sceneSourceKey"], source)
            duration = row["durationSec"]
            # A short generated video holds its last frame; preserve the end action of a long one.
            scale_time = min(1, duration / media_seconds(source))
            filters = [f"[0:v]setpts=(PTS-STARTPTS)*{scale_time:.9f},fps={FPS},"
                       f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,"
                       f"setsar=1,tpad=stop_mode=clone:stop_duration={duration}[v0]"]
            args = ["-protocol_whitelist","file","-f","mov","-i",str(source)]
            cues = row["narrationCues"]
            for n, cue in enumerate(cues):
                panel = work / f"panel{index}-{n}.png"
                _overlay_panel(cue["text"], next(headings), panel)
                args += ["-i", str(panel)]
                start = cue["start"]
                end = cues[n+1]["start"] if n+1 < len(cues) else duration
                filters.append(f"[v{n}][{n+1}:v]overlay=enable='gte(t,{start})*lt(t,{end})'[v{n+1}]")
                wav = work / "cue.wav"
                storage.download_file(cue["audio_key"], wav)
                with wave.open(str(wav), "rb") as voice:
                    if (voice.getframerate(), voice.getsampwidth(), voice.getnchannels()) != (SAMPLE_RATE, 2, 1):
                        raise ValueError("음성 파일 형식이 변경됐습니다.")
                    pcm = voice.readframes(voice.getnframes())
                offset = round((elapsed + start) * SAMPLE_RATE) * 2
                if offset + len(pcm) > round((elapsed + end) * SAMPLE_RATE) * 2:
                    raise ValueError("대본 음성이 다음 구간을 침범합니다.")
                audio[offset:offset+len(pcm)] = pcm
            _ffmpeg([*args, "-filter_complex", ";".join(filters), "-map", f"[v{len(cues)}]",
                     "-frames:v", str(duration * FPS), "-an", "-c:v", "libx264", "-preset", "veryfast",
                     "-crf", "18", "-pix_fmt", "yuv420p", str(work / f"shot{index}.mp4")])
            elapsed += duration
        concat = work / "clips.txt"
        concat.write_text("".join(f"file 'shot{i}.mp4'\n" for i in range(len(rows))))
        voice_path = work / "voice.wav"
        with wave.open(str(voice_path), "wb") as voice:
            voice.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            voice.writeframes(audio)
        body = work / "body.mp4"
        _ffmpeg(["-f", "concat", "-safe", "1", "-i", str(concat), "-i", str(voice_path),
                 "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
                 "-movflags", "+faststart", str(body)])
        if abs(media_seconds(body) - total) > 1/FPS:
            raise ValueError("합성 재생 시간이 대본과 일치하지 않습니다.")
        storage.upload_video(output_key, body)
    return output_key, total
