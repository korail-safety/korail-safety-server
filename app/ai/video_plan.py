"""Content-driven timing and contiguous clip planning, independent of external APIs."""

import hashlib
import json
import re
from math import ceil

CHARS_PER_SECOND = 4  # Estimate including spaces; actual TTS duration may differ.
MAX_CLIP_SECONDS = 30  # Current Make model: alibaba/wan-3.0/reference-to-video.
PREFERRED_TOTAL_SECONDS = 35  # Editorial target, not the provider's clip limit.
SECTION_ORDER = ("incident", "action_taken", "prevention")
_IMAGE_REFERENCE = re.compile(r"\bimage\s*(\d+)\b", re.IGNORECASE)
_MISSING_SOURCE_NOTICE = re.compile(
    r"(?:보고서|원문|자료).{0,50}(?:없|누락|미기재|기재되지|명시되지|확인.{0,5}필요)"
    r"|(?:조치|대책|원인).{0,15}(?:미기재|기재되지|명시되지)"
)


def estimate_duration(description: str, action_seconds: int = 0) -> int:
    """Never shorten narration or the time already allocated to an action."""
    return max(3, ceil(len(description.strip()) / CHARS_PER_SECOND + 1), action_seconds)


def validate_storyboard_plan(scenes: list[dict], *, prefer_compact: bool = False) -> list[dict]:
    sections = [scene.get("section") for scene in scenes]
    if "incident" not in sections:
        raise ValueError("원문에 근거한 사건 경위를 포함해야 합니다.")
    if any(section not in SECTION_ORDER for section in sections):
        raise ValueError("알 수 없는 교육 항목입니다.")
    if sections != sorted(sections, key=SECTION_ORDER.index):
        raise ValueError("사건 경위 → 당시 조치 → 재발방지 순서를 지켜야 합니다.")
    result = []
    for scene in scenes:
        if not scene["description"].strip():
            raise ValueError("나레이션은 원문에 근거한 교육 내용으로 작성하세요. 근거 없는 항목은 장면 자체를 생략하세요.")
        if _MISSING_SOURCE_NOTICE.search(scene["description"]):
            raise ValueError("자료 누락·검수 안내를 나레이션에 넣지 마세요. 없는 항목의 장면은 생략하고 확인된 사실만 전달하세요.")
        duration = estimate_duration(scene["description"], scene["duration_sec"])
        if duration > MAX_CLIP_SECONDS:
            raise ValueError("한 장면이 30초를 넘습니다. 내용을 삭제하지 말고 의미 단위로 나누세요.")
        result.append({**scene, "duration_sec": duration})
    descriptions = [re.sub(r"\W+", "", scene["description"]) for scene in result]
    if len(descriptions) != len(set(descriptions)):
        raise ValueError("동일한 나레이션이 반복됩니다. 중복 장면을 통합하세요.")
    total = sum(scene["duration_sec"] for scene in result)
    if prefer_compact and total > PREFERRED_TOTAL_SECONDS:
        raise ValueError(
            f"현재 {len(result)}장면, 총 {total}초로 우선 목표 30~35초보다 깁니다. "
            "원문에 근거한 사건·조치·재발방지는 유지하면서 같은 사건의 배경/이동/원인을 묶고, "
            "없는 항목은 생략하고 의미가 겹치는 재발방지를 통합해 보통 2~4장면으로 다시 기획하세요. "
            "나레이션부터 짧게 재작성한 뒤 동작과 함께 시간을 다시 계산하세요. "
            "숫자만 줄이거나 배속을 올리지 마세요. 서로 다른 필수 행동·조건은 보존하세요. "
            "압축 후에도 원문에 근거한 필수 행동이 많아 35초를 넘는 경우에만 필요한 길이를 사용하세요."
        )
    if prefer_compact and any(
        (scene["section"] == "incident" and scene["duration_sec"] > 10)
        or scene["duration_sec"] > estimate_duration(scene["description"]) + 1
        for scene in result
    ):
        raise ValueError(
            "사건 경위나 설명 뒤 여유가 깁니다. 단순 사건은 5~9초를 우선 목표로 "
            "대본부터 압축하고 나레이션과 핵심 행동이 함께 끝나게 구성하세요. "
            "무음 대기·모니터 응시·완료 자세 유지로 시간을 채우지 마세요. "
            "숫자만 줄이지 말고 원문의 필수 사실과 조건은 보존하세요."
        )
    return result


def build_generation_clips(storyboards) -> list[dict]:
    """Pack in order, at storyboard boundaries, with no total-duration cap.

    Every storyboard and character reference is kept. Make still accepts a single
    first image plus an array of remaining images, regardless of their role.
    """
    groups = []
    group = []
    total = 0
    for sb in storyboards:
        if not sb.image_key or not sb.video_prompt or not (sb.description or "").strip():
            raise ValueError("이미지·영상 프롬프트·나레이션이 없는 장면을 먼저 다시 만들어 주세요.")
        duration = estimate_duration(sb.description, sb.duration_sec or 0)
        if duration > MAX_CLIP_SECONDS:
            raise ValueError(
                f"{sb.scene_index}번 장면의 나레이션/동작이 30초를 넘습니다. "
                "스토리보드를 다시 구성하거나 해당 장면의 나레이션을 수정해 주세요."
            )
        if group and total + duration > MAX_CLIP_SECONDS:
            groups.append(group)
            group, total = [], 0
        group.append((sb, duration))
        total += duration
    if group:
        groups.append(group)

    clips = []
    for index, group in enumerate(groups, start=1):
        image_keys = list(dict.fromkeys(sb.image_key for sb, _ in group))
        for sb, _ in group:
            for key in sb.character_keys or []:
                if key not in image_keys:
                    image_keys.append(key)
        reference_number = {key: i for i, key in enumerate(image_keys, start=1)}
        duration = sum(seconds for _, seconds in group)
        prompt = [
            f"Generate ONE continuous {duration}-second safety-training video with the "
            "following timed shots in order. Times are relative to this clip. "
            "Use clean professional 3D animation, fully clothed work uniforms; "
            "no photorealism, sexualization, speech, narration, music, text or subtitles. "
            "Start each essential action promptly and perform it once, never loop or restart it. "
            "Finish the action near the shot boundary; hold the completed pose for at most one second. "
            "Do not pad shots with idle waiting, prolonged monitor watching or slow filler movement. "
            "Use natural shot changes "
            "at the listed boundaries and preserve character identity across shots. "
            "Storyboard images show the situation of each shot, not frozen poses to hold. "
            "Character sheets guide appearance only; never show a sheet or collage. "
            "The global Image numbers below override any earlier per-shot numbering."
        ]
        start = 0
        segments = []
        identities = []
        for sb, seconds in group:
            local_keys = [sb.image_key, *(sb.character_keys or [])]

            def renumber(match):
                local_index = int(match.group(1)) - 1
                if not 0 <= local_index < len(local_keys):
                    raise ValueError(f"{sb.scene_index}번 영상 프롬프트의 이미지 번호를 확인해 주세요.")
                return f"Image {reference_number[local_keys[local_index]]}"

            shot_prompt = _IMAGE_REFERENCE.sub(renumber, sb.video_prompt)
            character_refs = ", ".join(
                f"Image {reference_number[key]} ({key.rsplit('/', 1)[-1]})"
                for key in sb.character_keys or []
            ) or "none"
            prompt.append(
                f"\n[{start}–{start + seconds}s] Shot {sb.scene_index}. "
                f"Storyboard reference: Image {reference_number[sb.image_key]}. "
                f"Character references: {character_refs}.\n{shot_prompt}"
            )
            segments.append({"start": start, "text": sb.description, "durationSec": seconds,
                             "section": getattr(sb, "section", None)})
            identities.append({
                "storyboardId": sb.id, "duration": seconds,
                "prompt": sb.video_prompt, "description": sb.description,
                "references": local_keys,
            })
            start += seconds
        fingerprint = hashlib.sha256(json.dumps(
            {"version": 1, "shots": identities}, ensure_ascii=False, sort_keys=True,
        ).encode()).hexdigest()
        clips.append({
            "index": index, "durationSec": duration,
            "description": " ".join(sb.description for sb, _ in group),
            "videoPrompt": "\n".join(prompt), "imageKeys": image_keys,
            "imagePrompt": group[0][0].prompt,
            "storyboardIds": [sb.id for sb, _ in group],
            "narrationSegments": segments, "planFingerprint": fingerprint,
        })
    return clips


def voice_elements_by_index(clips: list[dict]) -> dict[str, str]:
    """Comma-prefixed voice fragments appended directly after Make's video.

    Make selects this fragment OR its legacy voice fallback, never both. Do not
    append it after a legacy voice with a renderer-side condition: that leaves
    two narration sources in the request. JSON encoding protects quotes/newlines.
    """
    result = {}
    for clip in clips:
        voices = [{
            "type": "voice", "model": "elevenlabs-v4",
            "voice": "fHzGR8qcnsDR2uaj9r16", "start": segment["start"],
            "text": segment["text"], "speed": 1, "volume": 1,
        } for segment in clip.get("narrationSegments", [])]
        if voices:
            result[str(clip["index"])] = "," + ",".join(
                json.dumps(voice, ensure_ascii=False) for voice in voices
            )
    return result
