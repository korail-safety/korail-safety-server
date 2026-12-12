import base64
import io
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from app.ai.storyboard_schemas import CHARACTER_LABELS, NARRATION_SCHEMA, SCENE_BREAKDOWN_SCHEMA, VIDEO_PROMPT_SCHEMA
from app.ai.openai_client import get_openai_client
from app.core import storage
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.video_timing import BODY_SECONDS
from app.core.video_sections import SECTIONS
from app.services.narration import MAX_LINE_SECONDS, MAX_SPEECH_SECONDS, complete_line, fits_speech_budget, record_line, time_shot
from app.models.enums import JobStatus, JobType
from app.models.extracted_item import ExtractedItem
from app.models.job import Job
from app.models.storyboard import Storyboard

logger = logging.getLogger(__name__)

VIDEO_DIRECTION = Path(__file__).with_name("video_direction.ko.txt").read_text(encoding="utf-8")

# 9:16 세로형. 848x480은 OpenAI 최소 픽셀 기준 미달로 400 에러 (Invalid size) → 864x1536 (16의 배수, 약 130만 픽셀)
IMAGE_SIZE = "864x1536"
IMAGE_QUALITY = "low" if settings.app_env != "production" else "auto"
CHARACTER_SHEET_PREFIX = "assets/characters/"
TEXT_MODEL = "gpt-5.6-luna"  # analysis_service.py의 MODEL과 동일
IMAGE_MODEL = "gpt-image-2.6-flare"

SAFETY_GUIDELINES = (
    "This image is for an official workplace safety-training video for a Korean "
    "public railway corporation. Depict people in professional, fully clothed "
    "work attire (uniforms, safety vests) only. Do not include any sexual, "
    "suggestive, revealing clothing, nudity, or exaggerated body emphasis. "
    "Style must be a clean, professional safety-training illustration suitable "
    "for all audiences, including minors."
)

STYLE_GUIDELINES = (
    "Render in a clean 3D animated/rendered illustration style, like a modern "
    "3D animated short film. Do not use photorealistic or live-action photography style."
)

def get_or_create_character_sheet(client, key: str, description: str) -> str:
    """해당 역할의 캐릭터시트가 저장소에 있으면 그대로 쓰고, 없으면 새로 생성해서 저장한다."""
    s3_key = f"{CHARACTER_SHEET_PREFIX}{key}.png"
    try:
        storage.read_bytes(s3_key)
        return s3_key
    except Exception:
        pass

    character_prompt = (
        "A character reference sheet for an animated safety-training video. "
        "Show the same character in three views on a plain neutral background: "
        "full-body front view, full-body back view, and a close-up face portrait. "
        f"Character: {description}\n\n{STYLE_GUIDELINES}\n\n{SAFETY_GUIDELINES}"
    )
    result = client.images.generate(model=IMAGE_MODEL, prompt=character_prompt, quality=IMAGE_QUALITY, size=IMAGE_SIZE)
    image_bytes = base64.b64decode(result.data[0].b64_json)
    storage.upload_bytes(s3_key, image_bytes, "image/png")
    return s3_key

def with_image_references(direction: str, character_keys: list[str]) -> str:
    references = ["Use Image 1 for the scene layout, equipment, visual style and starting state."]
    for number, key in enumerate(character_keys, start=2):
        role = CHARACTER_LABELS.get(Path(key).stem, "matching character")
        references.append(f"Use Image {number} for the {role}'s appearance and uniform.")
    prefix = " ".join(references)
    return f"{prefix} {direction.strip().removeprefix(prefix).strip()}".rstrip()


def report_context(db, video_id):
    items = db.scalars(select(ExtractedItem).where(ExtractedItem.video_id == video_id))
    return {
        item.field_key.value: {"분석": item.content, "보고서 발췌": item.source_text}
        for item in items
    }


def _plan_json(client, name, schema, request):
    result = client.with_options(timeout=180, max_retries=1).responses.create(
        model=TEXT_MODEL, instructions=VIDEO_DIRECTION, input=json.dumps(request, ensure_ascii=False),
        text={"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
    )
    return json.loads(result.output_text)


def _validate_script(lines):
    order = [SECTIONS.index(line["section"]) for line in lines]
    texts = [line["text"].strip() for line in lines]
    if not order or order[0] != 0 or order != sorted(order):
        raise ValueError("사건개요부터 교육 순서에 맞게 대본을 구성하세요.")
    if not all(complete_line(text) for text in texts) or len(set(texts)) != len(texts):
        raise ValueError("잘리거나 반복된 대사를 제거하고 각 줄을 완결된 문장으로 쓰세요.")
    review = " ".join(text for text, line in zip(texts, lines) if line["section"] == "학습 확인")
    if review and ("?" not in review or review.endswith("?")):
        raise ValueError("학습 확인에는 질문과 근거 있는 답이 모두 필요합니다.")


def _assign_lines(shots, lines):
    last = 0
    for shot in shots:
        end = shot["last_line"]
        if not last < end <= len(lines):
            raise ValueError("대본의 모든 줄을 원래 순서대로 화면에 한 번씩 배정하세요.")
        cues, seconds = time_shot(lines[last:end], len(shots))
        shot.update(narration_cues=cues, section=cues[0]["section"], duration_sec=seconds,
                    description=" ".join(cue["text"] for cue in cues))
        last = end
    if last != len(lines):
        raise ValueError("누락한 마지막 문장을 같은 화면에 배정하세요.")
    if any(shot["duration_sec"] > 15 for shot in shots) or sum(s["duration_sec"] for s in shots) > BODY_SECONDS:
        raise ValueError("관찰 시간을 포함한 컷은 각각 15초, 본편은 27초 안에 들어야 합니다.")


def _plan_visuals(client, report, recorded):
    direction = {
        "작업": "확정된 대본을 순서대로 보일 수 있는 최소한의 화면으로 묶는다. 보통 3~4컷이고 "
                "같은 장소·판단 단서 또는 질문과 답은 한 화면에 둔다. 문장이나 구간명이 바뀌어도 "
                "이미지는 공유한다. 다른 역할이나 장소, 동시에 보여줄 수 없는 필수 행동은 새 컷으로 만든다. "
                "공간이 같아도 확인 대상의 위치나 관찰 각도가 달라 한 구도에서 판독하기 어렵다면 나눈다. "
                "서로 다른 설비를 실제와 다른 위치에 배치하거나 직원이 현장을 벗어나게 해서 한 화면에 몰아넣지 않는다. "
                "같은 단서의 질문과 답, 같은 상태의 결과 설명은 한 화면에 둔다. "
                "구간명은 합성기가 음성 시점에 표시한다. 컷에는 포함하는 마지막 줄 번호를 쓴다.",
        "대본": [{"번호": i, "구간": line["section"], "대사": line["text"], "실측 초": round(line["seconds"], 2)}
               for i, line in enumerate(recorded, 1)],
        "보고서 분석": report,
    }
    for _ in range(2):
        plan = _plan_json(client, "scene_breakdown", SCENE_BREAKDOWN_SCHEMA, direction)
        shots = plan["scenes"]
        try:
            _assign_lines(shots, recorded)
            return shots, plan["characters"]
        except ValueError as exc:
            direction["직전 구성 수정"] = f"{[s['last_line'] for s in shots]}: {exc}"
    raise ValueError("화면 묶음의 시간을 초과했습니다. 덜 중요한 설명을 줄이세요.")


def _timing_feedback(recorded):
    corrections = []
    if not fits_speech_budget(recorded):
        total = sum(line["seconds"] for line in recorded)
        characters = sum(len(line["text"]) for line in recorded)
        target = max(1, int(characters * 20 / total))
        corrections.append(
            f"전체 낭독 {total:.2f}초가 한도 {MAX_SPEECH_SECONDS:g}초를 넘었습니다. "
            f"실제 발화 속도 기준으로 약 20초, 전체 {target}자 이내를 목표로 대본을 압축하세요. "
            "반복되는 설명, 선택적인 질문·답, 부수 사건부터 덜어내고 사건·판단 단서·필수 안전 조건을 보존하세요."
        )
    for index, line in enumerate(recorded, 1):
        if line["seconds"] > MAX_LINE_SECONDS:
            corrections.append(
                f"{index}번 문장의 낭독은 {line['seconds']:.2f}초입니다. "
                f"이 문장을 {MAX_LINE_SECONDS}초 이내로 간결하게 쓰세요."
            )
    return " ".join(corrections)


def plan_storyboard(client, report, video_id):
    script_request = {
        "작업": "교육 목표 하나를 고르고 내레이션 대본만 쓴다. 이미지 수는 정하지 않는다. "
                "단일 사고는 보통 3~4개의 완결된 문장으로 사건과 영향, 놓친 단서, 적용할 행동을 설명한다. "
                "사고 당시 잘못된 후속 행동을 모범 조치로 구분하지 않는다. 같은 뜻의 질문과 결론을 반복하지 않는다. "
                "정상 절차와 실제 사고를 구별하고 행동의 시점과 확인 대상이 명확해야 한다. "
                "확인 장비 약어는 쉬운 우리말로 풀어 읽는다. 각 줄은 한 문장이다. 질문을 넣으면 다음 줄에 답한다.",
        "시간": f"보통 3문장 합계 70~85자, 전체 낭독 18~22초를 목표로 한다. 대사 합계 한도는 {MAX_SPEECH_SECONDS:g}초, "
                f"한 문장 한도는 {MAX_LINE_SECONDS}초다. 사건, 판단 단서, 예방 행동을 먼저 담고 반복되는 학습 질문은 생략한다.",
        "보고서 분석": report,
    }
    draft = _plan_json(client, "narration_script", NARRATION_SCHEMA, script_request)["lines"]
    review = {
        "작업": "철도 안전교육 검수자로서 대본 각 문장을 보고서와 대조하고 완성 대본만 반환한다. "
                "사건에서 서로 다른 두 대상이나 신호·실물 상태의 차이가 핵심이면 각각의 대상과 "
                "관찰된 상태를 명시한다. 첫 문장만 들어도 실제 이상 상태와 영향이 드러나야 한다. "
                "예방 행동에 실제로 무엇을, 어느 시점에, 어떤 단서로 확인할지 명시한다. "
                "위치 확인과 작동 상태 확인 등 서로 다른 절차를 하나로 대체하지 않는다. "
                "보고서 단계와 다른 시간으로 옮긴 행동은 바로잡는다. 핵심 단서와 예방 행동이 이어지게 한다. "
                "위험 사건의 다음 행동을 예방 문장에 이어 붙이지 않는다. 중간 안전 조건을 생략한 채 "
                "‘확인한 뒤 다음 단계로 진행합니다’라고 쓰지 않는다. 예방 문장은 해당 시점의 확인 행동에서 끝낸다. "
                "문장마다 한 판단만 쓴다. 약어는 청취자가 이해할 짧은 한국어 명칭으로 풀어 읽는다. "
                "이미 정확한 문장은 유지한다. 추상어·반복·부수 사건을 덜고 전체 분량은 늘리지 않는다.",
        "시간": script_request["시간"], "보고서 분석": report, "대본": draft,
    }
    for _ in range(3):
        lines = _plan_json(client, "reviewed_narration", NARRATION_SCHEMA, review)["lines"]
        try:
            _validate_script(lines)
            with ThreadPoolExecutor(max_workers=3) as executor:
                recordings = [executor.submit(record_line, client, video_id, line["section"], line["text"])
                              for line in lines]
                recorded = [recording.result() for recording in recordings]
            feedback = _timing_feedback(recorded)
            if feedback:
                raise ValueError(feedback)
            return _plan_visuals(client, report, recorded)
        except ValueError as exc:
            review = {**review, "대본": lines, "수정할 사항": str(exc)}
    raise ValueError(f"교육영상 대본 검증 실패: {review['수정할 사항']}")


def generate_storyboard(video_id, job_id: int) -> None:
    """장면 구성(시나리오) 생성 + 장면별 Storyboard/Job 행 생성.
    실제 이미지 생성은 장면마다 regenerate_scene_image로 위임한다."""
    db = SessionLocal()
    scene_refs: list[tuple[int, int, int, list[str]]] = []  # (scene_index, storyboard_id, job_id)
    try:
        job = db.get(Job, job_id)
        try:
            client = get_openai_client()

            report = report_context(db, video_id)
            try:
                scenes, characters = plan_storyboard(client, report, video_id)
            except Exception:
                job.error_code = "E-201"
                raise

            try:
                character_sheet_keys: dict[str, str] = {}
                for character in characters:
                    character_sheet_keys[character["key"]] = get_or_create_character_sheet(
                        client, character["key"], character["description"]
                    )
            except Exception:
                job.error_code = "E-201"
                raise
                
            for i, scene in enumerate(scenes, start=1):
                scene_character_keys = [
                    character_sheet_keys[key] for key in scene["characters"] if key in character_sheet_keys
                ]
                storyboard = Storyboard(
                    video_id=video_id,
                    scene_index=i,
                    section=scene["section"],
                    narration_cues=scene["narration_cues"],
                    revision=1,
                    prompt=scene["image_prompt"],
                    video_prompt=with_image_references(scene["video_prompt"], scene_character_keys),
                    description=scene["description"],
                    duration_sec=scene["duration_sec"],
                    character_keys=scene_character_keys,
                )
                db.add(storyboard)
                scene_job = Job(
                    video_id=video_id, type=JobType.STORYBOARD, scene_index=i,
                    status=JobStatus.IN_PROGRESS,
                )
                db.add(scene_job)
                db.flush()  # storyboard.id / scene_job.id 확보
                scene_refs.append((i, storyboard.id, scene_job.id, scene_character_keys))

            db.commit()
            job.status = JobStatus.COMPLETED

        except Exception:
            error_code = job.error_code
            db.rollback()
            job.error_code = error_code
            job.status = JobStatus.FAILED
            raise
        finally:
            job.finished_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()

    # 장면 구성 성공 후, 장면별 이미지 생성은 동시에 처리
    # (순차 처리 시 장면 수만큼 오래 걸림 — 13개면 7~8분, 병렬이면 1~2분대로 단축)
    with ThreadPoolExecutor(max_workers=4) as executor:
        for scene_index, storyboard_id, scene_job_id, character_keys in scene_refs:
            executor.submit(
                regenerate_scene_image, video_id, scene_index, storyboard_id, scene_job_id, None, character_keys
            )

def regenerate_scene_image(
        video_id, scene_index: int, storyboard_id: int, job_id: int, 
        source_image_key: str | None = None, 
        character_reference_keys: list[str] | None = None) -> None:
    """백그라운드에서 실행되는 함수라 요청용 DB 세션을 그대로 쓰면 안 되고, 새 세션을 직접 연다."""
    db = SessionLocal()
    try:
        storyboard = db.get(Storyboard, storyboard_id)
        job = db.get(Job, job_id)

        try:
            client = get_openai_client()

            try:
                if source_image_key:
                    if storyboard.image_revision_request:
                        full_prompt = (
                            f"Original scene: {storyboard.prompt}\n"
                            f"Requested change: {storyboard.image_revision_request}\n\n"
                            f"{STYLE_GUIDELINES}\n\n{SAFETY_GUIDELINES}"
                        )
                        source_bytes = storage.read_bytes(source_image_key)
                        source_file = io.BytesIO(source_bytes)
                        source_file.name = "source.png"
                        result = client.images.edit(model=IMAGE_MODEL, image=source_file, prompt=full_prompt, quality=IMAGE_QUALITY, size=IMAGE_SIZE)
                        image_bytes = base64.b64decode(result.data[0].b64_json)
                        image_key = f"storyboards/{video_id}/{scene_index}/{storyboard.revision}.png"
                        storage.upload_bytes(image_key, image_bytes, "image/png")
                        storyboard.image_key = image_key
                        db.commit()

                elif character_reference_keys:
                    full_prompt = f"{storyboard.prompt}\n\n{STYLE_GUIDELINES}\n\n{SAFETY_GUIDELINES}"
                    image_files = []
                    for ref_key in character_reference_keys:
                        ref_bytes = storage.read_bytes(ref_key)
                        ref_file = io.BytesIO(ref_bytes)
                        ref_file.name = "character.png"
                        image_files.append(ref_file)
                    result = client.images.edit(model=IMAGE_MODEL, image=image_files, prompt=full_prompt, quality=IMAGE_QUALITY, size=IMAGE_SIZE)
                    image_bytes = base64.b64decode(result.data[0].b64_json)
                    image_key = f"storyboards/{video_id}/{scene_index}/{storyboard.revision}.png"
                    storage.upload_bytes(image_key, image_bytes, "image/png")
                    storyboard.image_key = image_key
                    db.commit()
                else:
                    full_prompt = f"{storyboard.prompt}\n\n{STYLE_GUIDELINES}\n\n{SAFETY_GUIDELINES}"
                    result = client.images.generate(model=IMAGE_MODEL, prompt=full_prompt, quality=IMAGE_QUALITY, size=IMAGE_SIZE)
                    image_bytes = base64.b64decode(result.data[0].b64_json)
                    image_key = f"storyboards/{video_id}/{scene_index}/{storyboard.revision}.png"
                    storage.upload_bytes(image_key, image_bytes, "image/png")
                    storyboard.image_key = image_key
                    db.commit()
            
                if storyboard.motion_revision_request:
                    motion = client.responses.create(
                        model=TEXT_MODEL,
                        instructions=VIDEO_DIRECTION,
                        input=json.dumps(
                            {
                                "작업": "사용자가 요청한 동작 수정을 반영해 이 장면의 video_prompt만 다시 작성한다.",
                                "보고서 분석": report_context(db, video_id),
                                "장면 이미지 설명": storyboard.prompt,
                                "이미지 변경 요청": storyboard.image_revision_request,
                                "내레이션": storyboard.description,
                                "장면 길이(초)": storyboard.duration_sec,
                                "캐릭터시트 수": len(character_reference_keys or []),
                                "기존 영상 프롬프트": storyboard.video_prompt,
                                "동작 수정 요청": storyboard.motion_revision_request,
                            },
                            ensure_ascii=False,
                        ),
                        text={
                            "format": {
                                "type": "json_schema",
                                "name": "video_prompt_update",
                                "schema": VIDEO_PROMPT_SCHEMA,
                                "strict": True,
                            }
                        },
                    )
                    direction = json.loads(motion.output_text)["video_prompt"]
                    storyboard.video_prompt = with_image_references(direction, character_reference_keys or [])
                    db.commit()

            except Exception:
                job.error_code = "E-201"
                raise

            job.status = JobStatus.COMPLETED


        except Exception:
            # 장면 이미지는 스레드풀에서 돌아서 예외가 로그에 안 남는다 → 직접 남긴다
            logger.exception("장면 %s 이미지 생성 실패 (video %s)", scene_index, video_id)
            error_code = job.error_code
            db.rollback()
            job.error_code = error_code
            job.status = JobStatus.FAILED
            raise
        finally:
            job.finished_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()
