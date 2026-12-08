import base64
import io
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from sqlalchemy import select
from app.ai.storyboard_schemas import SCENE_BREAKDOWN_SCHEMA, VIDEO_PROMPT_SCHEMA
from app.ai.openai_client import get_openai_client
from app.ai.video_plan import CHARS_PER_SECOND, validate_storyboard_plan
from app.core import storage
from app.core.config import settings
from app.core.database import SessionLocal
from app.models.enums import ExtractedField, JobStatus, JobType
from app.models.extracted_item import ExtractedItem
from app.models.job import Job
from app.models.storyboard import Storyboard

logger = logging.getLogger(__name__)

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

def generate_storyboard(video_id, job_id: int) -> None:
    """장면 구성(시나리오) 생성 + 장면별 Storyboard/Job 행 생성.
    실제 이미지 생성은 장면마다 regenerate_scene_image로 위임한다."""
    db = SessionLocal()
    scene_refs: list[tuple[int, int, int, list[str]]] = []  # (scene_index, storyboard_id, job_id)
    try:
        job = db.get(Job, job_id)
        try:
            client = get_openai_client()

            items = db.scalars(
                select(ExtractedItem).where(ExtractedItem.video_id == video_id)
            ).all()
            content_by_field = {item.field_key: item.content for item in items}
            prompt_text = (
                f"사고 개요: {content_by_field.get(ExtractedField.ACCIDENT_OVERVIEW, '')}\n"
                f"사고 원인: {content_by_field.get(ExtractedField.ACCIDENT_CAUSE, '')}\n"
                f"조치 사항: {content_by_field.get(ExtractedField.ACTION_TAKEN, '')}\n"
                f"재발 방지 대책: {content_by_field.get(ExtractedField.PREVENTION, '')}"
            )

            try:
                request = dict(
                    model=TEXT_MODEL,
                    input=[
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_text",
                                    "text": (
                                        "아래 철도 사고 분석 내용을 바탕으로 직원 대상 안전교육 숏폼을 구성해줘. "
                                        "보고서에 명시된 사실만 사용하고, 없는 사고 원인·조치·작업 절차를 만들어내지 마. "
                                        "본편은 사건 경위·원인 → 당시 실제 조치 → 재발방지 행동 → 핵심 정리 순서로 구성해줘. "
                                        "제목·교육 안내·도입 인사는 별도 시작 장표에서 처리하므로 본편의 description, image_prompt, video_prompt에는 넣지 마. "
                                        "사건 경위·원인은 보고서에 명시된 발생 상황·잘못된 행동·결과를 짧게 연결해줘. "
                                        "당시 실제 조치는 보고서에 명시된 확인·대응 행동만 설명하고, 향후 대책을 당시 시행한 것처럼 묘사하지 마. "
                                        "재발방지는 보고서의 대책을 바탕으로 직원이 같은 상황에서 실천할 핵심 행동과 필수 조건을 구체적으로 보여줘. "
                                        "핵심 정리는 마지막 재발방지 문장 자체에 통합해 가장 중요한 행동을 강조하고, 이미 설명한 행동을 별도 문장으로 다시 읽지 마. 새로운 내용이나 원문에 없는 대책은 추가하지 마. "
                                        "핵심 정리는 마지막 재발방지 장면의 description 마무리에 포함해. 별도 정리 장면·타이틀 카드·section을 만들거나 네 단계마다 장면을 하나씩 강제로 배정하지 마. "
                                        "사건·당시 조치·재발방지 세 항목을 모두 검토하되 원문에 근거가 있는 항목만 영상에 포함해. section은 incident, action_taken, prevention 순서를 유지해. "
                                        "한 항목은 내용 분량에 따라 여러 장면으로 구성할 수 있어. 당시 조치와 향후 대책을 구분해. "
                                        "원문에 없는 항목은 장면 자체를 생략해. 없는 조치를 만들거나 향후 대책으로 당시 조치를 채우지 마. "
                                        "'보고서에 없습니다', '기재되지 않았습니다', '확인이 필요합니다' 같은 자료 누락·제작·검수 안내는 description, image_prompt, video_prompt 어디에도 넣지 마. 누락을 설명하는 대기 화면도 만들지 마. "
                                        "CCTV·로그로 확인한 사건 경위는 사고 당시 대응 행동과 구분해. 같은 사건을 조사 화면으로 다시 설명하지 마. 인사·행정 조치의 나열보다 교육 주제와 직접 관련된 원문 사실을 우선해. "
                                        "PDF에서 추출하고 사용자가 검수한 아래 내용을 교육용 핵심 메시지로 압축해줘. 보고서의 모든 문장을 영상화하지 마. "
                                        "전체 길이는 내용 분량에 따라 달라지되, 일반적인 단일 사고사례의 본편은 30~35초를 우선 목표로 해. 별도 시작 장표 3초는 제외해. "
                                        "이는 목표 범위이며 짧은 내용을 30초까지 늘리지 마. 서로 다른 필수 행동·조건이 많으면 중복을 제거한 뒤 필요한 만큼만 초과할 수 있어. "
                                        "페이지 수에 비례해 기계적으로 늘리지 말고, 서로 다른 사건·조치·대책과 필수 조건을 전달하는 데 필요한 만큼만 구성해줘. "
                                        "먼저 사건 경위·당시 조치·재발방지를 담은 짧은 한국어 나레이션을 작성한 뒤, 그 내용을 보여주는 장면을 구성해. 장면을 먼저 많이 나누고 장면마다 설명을 추가하지 마. "
                                        "보통 2~4장면이면 충분하고 항목 수를 맞추려고 장면을 추가하지 마. 한 문장마다 장면을 만들지 말고, 같은 교육 메시지의 연속 행동은 한 장면 안에서 자연스러운 컷 전환으로 보여줘. "
                                        "사건 경위는 핵심 상황과 결과부터 짧게 전달해. 단순 사건은 5~9초를 우선 목표로 하고, 한 장면이 10초를 넘으면 불필요한 설명을 줄여. 원인 설명이 별도로 필요하면 반복 없이 핵심 원인만 이어 보여줘. "
                                        "한 장면에 경위·원인·조치를 몰아넣지 마. 나레이션의 핵심 대상과 화면의 핵심 대상을 일치시켜. 설비 상태 차이가 원인이면 그 차이가 보이는 구도를, 점검을 설명하면 해당 점검 행동을 보여줘. "
                                        "하차·이동 같은 연결 동작이나 별도의 교육 의미가 없는 배경 설명은 독립 장면으로 만들지 마. 날짜·열차번호·상세 장소 등 교육 행동을 이해하는 데 불필요한 정보는 생략해. "
                                        "같은 사건의 경위와 원인은 함께 설명할 수 있고, 당시 조치와 결과도 함께 설명할 수 있어. 서로 다른 필수 작업 절차만 분리해줘. "
                                        "같은 재발방지 대책의 상세 설명을 다른 표현으로 두 번 말하지 마. '상호확인으로 조기 발견'과 '상호확인이 늦지 않게 하기'는 하나의 메시지야. "
                                        "마지막 핵심 정리는 짧은 행동 강조만 허용하며, 앞선 경위·조치·대책 전체를 다시 요약하지 마. "
                                        "각 장면의 section, description, image_prompt, video_prompt, characters, duration_sec를 함께 작성해줘. "
                                        "description은 실제 화면과 일치하는 한국어 나레이션/자막용으로, 장면당 핵심 메시지 하나를 짧은 한 문장으로 작성해줘. 각 description은 해당 구간에서 한 번만 읽을 나레이션이야. 마지막 재발방지 문장에 핵심 정리를 통합해. "
                                        "보고서 문장을 그대로 길게 옮기지 마. 이미 전달한 내용을 다른 표현으로 반복하지 마. 행위 주체·핵심 행동·필수 조건은 보존해줘. "
                                        "마지막 장면의 낭독 시간과 duration_sec에는 핵심 정리 문장도 포함해. 정리 문장을 위해 별도 장면이나 반복 동작을 추가하지 마. "
                                        f"나레이션 예상 낭독 시간은 공백과 문장부호를 포함한 description 글자 수를 {CHARS_PER_SECOND}로 나눈 값으로 추정해줘. "
                                        "duration_sec는 예상 낭독 시간에 1초 여유를 더해 올림한 초 단위 정수로 정해. 핵심 행동이 더 오래 필요하면 대본과 행동 구성을 함께 조정하고, 단지 움직임을 보여주려고 시간을 늘리지 마. "
                                        "나레이션은 장면 시작부터 핵심 행동과 함께 진행하고, 마지막 말과 행동이 거의 동시에 끝나도록 구성해. 설명 뒤 여운은 0.5~1초를 목표로 해. 무음 대기·모니터 응시·느린 이동·완료 자세 유지·반복 동작으로 남는 시간을 채우지 마. "
                                        "예를 들어 description이 공백 포함 24자이면 최소 7초, 29자이면 최소 9초로 배정해줘. "
                                        "한 장면은 이해에 필요한 길이를 배정하고, 모델의 1회 한도인 30초를 초과할 경우 내용을 삭제하지 말고 의미 단위로 나눠줘. "
                                        "이 30초는 전체 영상의 상한이 아니야. 전체 길이는 모든 장면의 duration_sec 합계로 산정해줘. "
                                        "작성 후 전체 나레이션을 이어 읽으며 의미상 중복을 제거하고, 30~35초 안에서 핵심 내용이 전달되는지 검수해. "
                                        "필수 안전 행동·조건·당시 조치와 재발방지의 구분은 생략하지 마. 길면 대본의 중복·불필요한 배경 설명부터 줄여. duration_sec 숫자만 줄이거나 말하기 속도를 높이거나 행동을 반복해서 분량을 맞추지 마. "
                                        "image_prompt는 검수용 스토리보드 한 장의 정지 화면을 위한 영어 프롬프트야. "
                                        "인물·배경·설비·핵심 동작의 대표 순간을 묘사하되 여러 순간을 콜라주로 합치지 마. "
                                        "video_prompt는 힉스필드에 그대로 전달할 완결된 영어 영상 프롬프트야. "
                                        "Image 1은 스토리보드 이미지이며 배경·설비·인물 배치와 장면 상황을 참고해줘. "
                                        "해당 장면의 일관성을 유지하면서 아래에 설명한 행동을 시작부터 끝까지 자연스럽게 진행하도록 작성해줘. "
                                        "video_prompt 자체에 장소·설비·인물의 위치와 관계·핵심 행동을 명확하게 설명해줘. "
                                        "동작의 시작 상태 → 실제로 눈에 보이는 행동 변화 → 종료 상태를 시간 순서대로 묘사해줘. "
                                        "핵심 행동은 한 번만 수행하며, 완료 구도는 마지막 0.5~1초만 보여주고 다음 장면으로 전환해. video_prompt에 긴 도입 대기·동작 후 오래 멈추기·반복 동작·시작 상태로 되돌아가는 연출을 넣지 마. "
                                        "마지막 재발방지 장면의 핵심 정리는 완료된 행동의 결과를 보여주는 구도에서 후처리 나레이션으로 전달해. video_prompt에는 정리용 추가 행동·별도 장표·문구 생성을 지시하지 마. "
                                        "정지 화면을 확대하거나 인물이 가만히 서 있는 묘사만으로 동작을 대신하지 마. "
                                        "카메라는 행동을 이해하는 데 필요한 구도와 움직임만 사용하고, 고정 촬영도 허용해. "
                                        "Image 2 이후는 characters 배열 순서의 캐릭터시트야. 이미지 번호와 인물 역할을 정확하게 연결해줘. "
                                        "캐릭터시트는 인물의 외모·복장·3D 스타일 유지에만 사용하고, 시트의 다중 뷰·흰 배경·정지 자세를 재현하지 마. "
                                        "characters가 빈 배열이면 Image 1만 참조하고, 제공되지 않는 캐릭터시트를 지칭하지 마. "
                                        "image_prompt와 video_prompt 각각에 깔끔한 3D 애니메이션 렌더링 스타일, 전문적이고 단정한 복장, "
                                        "실사 금지, 선정적이거나 신체를 강조하는 묘사 금지를 명시해줘. "
                                        "나레이션과 자막은 후처리로 추가하므로 영상에 대사·나레이션·배경음악·자막·설명 문구를 생성하라는 지시를 넣지 마. "
                                        "모든 설명과 프롬프트에서 실제 인물 이름·역명·노선명·열차 번호·날짜 등 사건 식별 정보는 "
                                        "기관사·역장·관제사·한 철도역·사고 당일처럼 일반화해줘.\n\n" + prompt_text
                                    ),
                                }
                            ],
                        }
                    ],
                    text={
                        "format": {
                            "type": "json_schema",
                            "name": "scene_breakdown",
                            "schema": SCENE_BREAKDOWN_SCHEMA,
                            "strict": True,
                        }
                    },
                )
                # Retry an invalid plan before any paid image generation or DB writes.
                for attempt in range(2):
                    response = client.with_options(timeout=180.0, max_retries=1).responses.create(**request)
                    result = json.loads(response.output_text)
                    try:
                        scenes = validate_storyboard_plan(result["scenes"], prefer_compact=attempt == 0)
                        characters = result["characters"]
                        break
                    except ValueError as exc:
                        if attempt:
                            raise
                        request["input"].extend([
                            {"role": "assistant", "content": response.output_text},
                            {"role": "user", "content": f"구성 검증 오류: {exc} 전체 구성을 다시 작성해줘. 필수 내용은 삭제하지 마."},
                        ])
            except Exception:
                job.error_code = "E-201"
                raise

            if not scenes:
                job.error_code = "E-201"
                raise RuntimeError("생성된 장면이 없습니다.")
            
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
                storyboard = Storyboard(
                    video_id=video_id,
                    scene_index=i,
                    revision=1,
                    section=scene["section"],
                    prompt=scene["image_prompt"],
                    video_prompt=scene["video_prompt"],
                    description=scene["description"],
                    duration_sec=scene["duration_sec"],
                    character_keys=[                              # 추가 — 이미 계산해둔 걸 저장만 하면 됨
                    character_sheet_keys[key] for key in scene["characters"] if key in character_sheet_keys
                    ],
                )
                db.add(storyboard)
                scene_job = Job(
                    video_id=video_id, type=JobType.STORYBOARD, scene_index=i,
                    status=JobStatus.IN_PROGRESS,
                )
                db.add(scene_job)
                db.flush()  # storyboard.id / scene_job.id 확보
                scene_character_keys = [
                    character_sheet_keys[key] for key in scene["characters"] if key in character_sheet_keys
                ]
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
                #########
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

                    if storyboard.motion_revision_request:
                        video_prompt_response = client.responses.create(
                            model=TEXT_MODEL,
                            input=[
                                {
                                    "role": "user",
                                    "content": [
                                        {
                                            "type": "input_text",
                                            "text": (
                                                "기존 안전교육 영상 장면과 사용자의 동작 수정 요청을 바탕으로 video_prompt만 영어로 다시 작성해줘. "
                                                "변경 요청 외의 사건 사실·인물 역할·스타일은 유지하고, 없는 조치나 작업 절차를 만들어내지 마. "
                                                "Image 1은 스토리보드 이미지이며 배경·설비·인물 배치와 장면 상황을 참고해줘. "
                                                "Image 2 이후는 아래 목록 순서의 캐릭터시트이며 각 번호와 인물 역할을 정확하게 연결해줘. "
                                                "캐릭터시트는 외모·복장·3D 스타일에만 참고하고, 다중 뷰·흰 배경·정지 자세를 재현하지 마. "
                                                "캐릭터시트 목록이 비어 있으면 Image 1만 참조하고, 제공되지 않는 이미지를 지칭하지 마. "
                                                "장소·설비·인물의 위치와 관계·시작 상태·눈에 보이는 행동 변화·종료 상태를 독립적으로 묘사해줘. "
                                                "장면 길이 안에서 가능한 핵심 행동과 이를 이해하기 쉬운 카메라 구도를 사용해줘. "
                                                "핵심 행동은 한 번만 수행하고 완료된 안정적인 구도로 마무리해줘. 반복 동작이나 시작 상태로 되돌아가는 연출은 넣지 마. "
                                                "참조 장면의 일관성을 유지하며 인물과 사물의 행동 변화를 명확하게 표현해줘. "
                                                "정지 화면의 확대만으로 동작을 대신하지 말고, 필요한 경우 카메라 구도도 자연스럽게 변화시켜줘. "
                                                "깔끔한 3D 애니메이션 렌더링, 단정한 업무 복장, 실사 금지, 선정적이거나 신체를 강조하는 묘사 금지를 명시해줘. "
                                                "대사·나레이션·배경음악·자막·설명 문구 생성 지시는 넣지 마. 사건 식별 정보는 일반화해줘.\n\n"
                                                f"기존 장면 설명: {storyboard.prompt}\n"
                                                f"나레이션: {storyboard.description}\n"
                                                f"장면 길이(초): {storyboard.duration_sec}\n"
                                                f"캐릭터시트 순서(저장 키): {storyboard.character_keys or []}\n"
                                                f"기존 video_prompt: {storyboard.video_prompt}\n"
                                                f"영상 동작 수정 요청: {storyboard.motion_revision_request}"
                                            ),
                                        }
                                    ],
                                }
                            ],
                            text={
                                "format": {
                                    "type": "json_schema",
                                    "name": "video_prompt_update",
                                    "schema": VIDEO_PROMPT_SCHEMA,
                                    "strict": True,
                                }
                            },
                        )
                        storyboard.video_prompt = json.loads(video_prompt_response.output_text)["video_prompt"]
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
