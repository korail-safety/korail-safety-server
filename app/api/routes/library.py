import logging
from datetime import UTC, datetime
import httpx
from app.ai.schemas import GenerationStatusResponse
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.errors import AppError
from app.models.enums import JobStatus, JobType, VideoStage
from app.models.job import Job
from app.services import accident_type as accident_type_service
logger = logging.getLogger(__name__)
from sqlalchemy import select


import uuid
from pathlib import PurePath
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Query, Response, status

from app.api.deps import CurrentUser, DbSession
from app.core import storage
from app.models import Video
from app.schemas.accident_type import AccidentTypeResponse
from app.schemas.library import (
    LibraryVideo,
    LibraryVideoDetail,
    LibraryVideosResponse,
    SortOrder,
    UpdateVideoInfoRequest,
)
from app.services import library as library_service

router = APIRouter(prefix="/library/videos", tags=["library"])
# 완성 화면에서 라이브러리로 저장 (/videos/{id}/save)
save_router = APIRouter(prefix="/videos", tags=["library"])


def _to_item(video: Video) -> LibraryVideo:
    return LibraryVideo(
        id=str(video.id),
        title=video.title or "",
        thumbnail_url=storage.presigned_url(video.thumbnail_key) if video.thumbnail_key else None,
        updated_at=video.updated_at,
        accident_type=(
            AccidentTypeResponse.model_validate(video.accident_type)
            if video.accident_type
            else None
        ),
    )


def _to_detail(video: Video) -> LibraryVideoDetail:
    video_url = download_url = None
    if video.video_key:
        video_url = storage.presigned_url(video.video_key)
        extension = PurePath(video.video_key).suffix or ".mp4"
        download_url = storage.presigned_url(
            video.video_key, download_filename=f"{video.title or 'video'}{extension}"
        )
    return LibraryVideoDetail(
        **_to_item(video).model_dump(),
        video_url=video_url,
        download_url=download_url,
        duration_sec=video.duration_sec or 0,
        report_file_name=video.report.original_file_name if video.report else None,
    )


@router.get("", response_model=LibraryVideosResponse)
def list_library_videos(
    user: CurrentUser,
    db: DbSession,
    keyword: str | None = None,
    # 프론트가 camelCase(accidentTypeId)로 보낸다
    accident_type_id: Annotated[int | None, Query(alias="accidentTypeId")] = None,
    sort: SortOrder = SortOrder.LATEST,
) -> LibraryVideosResponse:
    """본인 완성 영상 목록. keyword(제목 검색), accidentTypeId(유형 필터), sort(LATEST|OLDEST)"""
    items, total_count = library_service.list_videos(db, user.id, keyword, accident_type_id, sort)
    return LibraryVideosResponse(items=[_to_item(v) for v in items], total_count=total_count)


@router.get("/{video_id}", response_model=LibraryVideoDetail)
def get_library_video(video_id: uuid.UUID, user: CurrentUser, db: DbSession) -> LibraryVideoDetail:
    """완성 영상 상세 (재생 주소 videoUrl, 다운로드 주소 downloadUrl 포함)"""
    return _to_detail(library_service.get_video(db, user.id, video_id))


@router.patch("/{video_id}", response_model=LibraryVideo)
def update_library_video(
    video_id: uuid.UUID, body: UpdateVideoInfoRequest, user: CurrentUser, db: DbSession
) -> LibraryVideo:
    """영상 이름·사고 유형 수정 (없는 유형 이름이면 새로 만든다)"""
    video = library_service.update_info(
        db, user.id, video_id, body.file_name, body.accident_type_name
    )
    return _to_item(video)


@router.delete("/{video_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_library_video(video_id: uuid.UUID, user: CurrentUser, db: DbSession) -> Response:
    """영상 삭제 (DB + S3 파일, 복구 불가)"""
    library_service.delete_video(db, user.id, video_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)

MAX_TITLE_LINE_CHARS = 13  # 인트로 제목 텍스트박스 기준(864px, Noto Sans KR 700 66px) 1차 추정치

def wrap_title(title: str, max_chars: int) -> str:
    """제목이 max_chars를 넘으면 공백(단어 경계) 중 앞/뒤 줄 글자수 차이가
    가장 적은 지점을 '\n'으로 바꿔 두 줄로 만든다. 공백이 없으면 그대로 둔다."""
    if len(title) <= max_chars:
        return title
    space_positions = [i for i, ch in enumerate(title) if ch == " "]
    if not space_positions:
        return title
    best_pos = min(space_positions, key=lambda i: abs(2 * i - len(title) + 1))
    return title[:best_pos] + "\n" + title[best_pos + 1:]

def _send_intro_webhook(job_id: int, video_id: uuid.UUID, title: str, body_video_url: str, background_image_url: str) -> None:
    try:
        response = httpx.post(
            settings.make_generation_webhook_url,
            json={
                "type": "introMerge",
                "generationId": job_id,
                "videoId": str(video_id),
                "title": title,
                "bodyVideoUrl": body_video_url,
                "backgroundImageUrl": background_image_url,
                "finalCallbackUrl": f"{settings.public_base_url}/internal/intro/callback",
                "internalToken": settings.internal_api_token,
            },
            headers={"X-Internal-Token": settings.internal_api_token},
            timeout=10,
        )
        response.raise_for_status()
    except httpx.HTTPError:
        logger.exception("인트로 웹훅 전송 실패 (job %s)", job_id)
        db = SessionLocal()
        try:
            job = db.get(Job, job_id)
            if job is not None:
                job.status = JobStatus.FAILED
                job.error_code = "E-301"
                job.finished_at = datetime.now(UTC)
                db.commit()
        finally:
            db.close()

@save_router.post("/{video_id}/save")
def save_video(
    video_id: uuid.UUID,
    body: UpdateVideoInfoRequest,
    background_tasks: BackgroundTasks,
    user: CurrentUser,
    db: DbSession,
):
    """완성 화면의 "저장하기": 제목·유형 확정 → 인트로 합치기 시작 (완료는 콜백에서 처리됨)"""
    video = db.get(Video, video_id)
    if video is None:
        raise AppError(404, "VIDEO_NOT_FOUND", "영상을 찾을 수 없습니다.")
    if video.created_by != user.id:
        raise AppError(403, "FORBIDDEN", "본인 영상만 접근할 수 있습니다.")
    if video.stage not in (VideoStage.GENERATION, VideoStage.COMPLETED):
        raise AppError(409, "INVALID_STAGE", "지금 단계에서는 저장할 수 없습니다.")
    if video.body_video_key is None:
        raise AppError(409, "VIDEO_NOT_READY", "아직 완성된 본편 영상이 없습니다.")

    in_progress = db.scalar(
        select(Job).where(
            Job.video_id == video_id, Job.type == JobType.INTRO, Job.status == JobStatus.IN_PROGRESS
        )
    )
    if in_progress is not None:
        raise AppError(409, "INTRO_IN_PROGRESS", "이미 처리 중입니다.")

    video.title = body.file_name
    video.accident_type = accident_type_service.find_or_create(db, user.id, body.accident_type_name)
    # stage는 그대로 둔다 (GENERATION이면 임시저장 목록, COMPLETED면 라이브러리에 계속 보이게).
    # INTRO로 바꾸면 인트로를 붙이는 동안·실패했을 때 어느 목록에도 안 보인다.
    # 진행 상태는 INTRO Job으로 확인하고, 완료 콜백에서 save_video()가 COMPLETED로 바꾼다.

    job = Job(video_id=video_id, type=JobType.INTRO, status=JobStatus.IN_PROGRESS)
    db.add(job)
    db.commit()
    db.refresh(job)

    body_video_url = storage.presigned_url(video.body_video_key)
    background_image_url = storage.presigned_url("assets/intro/template_vertical.png")
    background_tasks.add_task(
        _send_intro_webhook, job.id, video_id, wrap_title(video.title, MAX_TITLE_LINE_CHARS),
        body_video_url, background_image_url
    )
    return {"status": "PROCESSING"}


@save_router.get("/{video_id}/save", response_model=GenerationStatusResponse)
def get_save_status(video_id: uuid.UUID, user: CurrentUser, db: DbSession):
    """저장(인트로 합치기) 진행 상태 폴링용"""
    video = db.get(Video, video_id)
    if video is None:
        raise AppError(404, "VIDEO_NOT_FOUND", "영상을 찾을 수 없습니다.")
    if video.created_by != user.id:
        raise AppError(403, "FORBIDDEN", "본인 영상만 접근할 수 있습니다.")

    job = db.scalar(
        select(Job)
        .where(Job.video_id == video_id, Job.type == JobType.INTRO)
        .order_by(Job.started_at.desc())
    )
    if job is None:
        raise AppError(404, "JOB_NOT_FOUND", "저장 작업이 없습니다.")
    return GenerationStatusResponse(status=job.status, step=job.step, progress=job.progress, error_code=job.error_code)
