import uuid
from pathlib import PurePath
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Form, Query, Response, UploadFile, status
from sqlalchemy import select

from app.ai.schemas import GenerationStatusResponse
from app.api.deps import CurrentUser, DbSession
from app.core import storage
from app.core.errors import AppError
from app.models import Video
from app.models.enums import JobStatus, JobType, VideoStage
from app.models.job import Job
from app.schemas.accident_type import AccidentTypeResponse
from app.schemas.library import (
    LibraryVideo,
    LibraryVideoDetail,
    LibraryVideosResponse,
    SortOrder,
    SaveVideoRequest,
    UpdateVideoInfoRequest,
)
from app.services.browser_movie import final_duration
from app.services import library as library_service
from app.services import accident_type as accident_types
from app.services import scene_preview as preview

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


@save_router.post("/{video_id}/save")
def save_video(
    video_id: uuid.UUID,
    body: SaveVideoRequest,
    user: CurrentUser,
    db: DbSession,
    background_tasks: BackgroundTasks,
):
    video = db.get(Video, video_id, with_for_update=True)
    if video is None:
        raise AppError(404, "VIDEO_NOT_FOUND", "영상을 찾을 수 없습니다.")
    if video.created_by != user.id:
        raise AppError(403, "FORBIDDEN", "본인 영상만 접근할 수 있습니다.")
    if video.stage not in (VideoStage.GENERATION, VideoStage.COMPLETED):
        raise AppError(409, "INVALID_STAGE", "지금 단계에서는 저장할 수 없습니다.")
    generation = None
    if video.stage == VideoStage.GENERATION or body.preview_generation_id is not None:
        generation = preview.latest_generation(db, video_id)
    if generation and preview.is_rendered_body(generation) and video.stage != VideoStage.COMPLETED:
        raise AppError(409, "BROWSER_INTRO_REQUIRED", "미리 본 본편에 제목 인트로를 붙여 저장해 주세요.")
    if body.preview_generation_id is not None:
        if generation is None or body.preview_generation_id != generation.id:
            raise AppError(409, "PREVIEW_CHANGED", "장면이 바뀌었습니다. 다시 확인해 주세요.")
        if video.stage == VideoStage.COMPLETED:
            final = preview.latest_final(db, generation)
            rendered_title = (final.intro_title if final and final.status == JobStatus.COMPLETED
                              else generation.intro_title)
            if rendered_title != body.file_name:
                raise AppError(409, "ALREADY_SAVED", "이 영상은 다른 제목으로 이미 저장되었습니다.")
            return {"status": "COMPLETED"}
    if generation and generation.status != JobStatus.COMPLETED:
        raise AppError(409, "VIDEO_NOT_READY", "장면을 준비하고 있습니다.")
    if generation:
        final = preview.latest_final(db, generation)
        if final and final.status == JobStatus.IN_PROGRESS:
            if (final.intro_title != body.file_name or not video.accident_type
                    or video.accident_type.name != body.accident_type_name):
                raise AppError(409, "SAVE_IN_PROGRESS", "이미 요청한 제목으로 영상을 완성하고 있습니다.")
            return {"status": "IN_PROGRESS"}
        rows = preview.preview_rows(db, generation)
        # A preview created with the previous release may already contain this exact title.
        if rows and not (video.video_key and generation.intro_title == body.file_name):
            final = Job(video_id=video_id, type=JobType.INTRO, status=JobStatus.IN_PROGRESS,
                        intro_title=body.file_name, scene_results=rows)
            video.title = body.file_name
            video.accident_type = accident_types.find_or_create(db, user.id, body.accident_type_name)
            db.add(final)
            db.commit()
            background_tasks.add_task(preview.send_generation_webhook, final.id, video_id, preview.reused_scenes(rows))
            return {"status": "IN_PROGRESS"}
    if video.stage == VideoStage.GENERATION and video.body_video_key:
        raise AppError(409, "INTRO_TITLE_REQUIRED", "스토리보드에서 장면을 준비한 뒤 제목을 입력해 주세요.")
    library_service.save_video(db, user.id, video_id, body.file_name, body.accident_type_name)
    return {"status": "COMPLETED"}


@save_router.get("/{video_id}/save", response_model=GenerationStatusResponse)
def get_save_status(video_id: uuid.UUID, user: CurrentUser, db: DbSession):
    """기존 클라이언트 및 전환 전에 시작된 저장 작업의 상태 조회."""
    video = db.get(Video, video_id)
    if video is None:
        raise AppError(404, "VIDEO_NOT_FOUND", "영상을 찾을 수 없습니다.")
    if video.created_by != user.id:
        raise AppError(403, "FORBIDDEN", "본인 영상만 접근할 수 있습니다.")

    if video.stage == VideoStage.COMPLETED:
        return GenerationStatusResponse(status="COMPLETED", progress=100)

    job = db.scalar(
        select(Job)
        .where(Job.video_id == video_id, Job.type == JobType.INTRO)
        .order_by(Job.started_at.desc())
    )
    if job is None:
        raise AppError(404, "JOB_NOT_FOUND", "저장 작업이 없습니다.")
    return GenerationStatusResponse(status=job.status, step=job.step, progress=job.progress, error_code=job.error_code)


@save_router.get("/{video_id}/body-assets/{asset}")
def body_asset(video_id: uuid.UUID, asset: str, generation_id: int, user: CurrentUser, db: DbSession):
    video = db.get(Video, video_id)
    if video is None or video.created_by != user.id:
        raise AppError(404, "VIDEO_NOT_FOUND")
    job = preview.latest_generation(db, video_id)
    if (not job or job.id != generation_id or job.status != JobStatus.COMPLETED
            or not preview.is_rendered_body(job) or not video.body_video_key):
        raise AppError(409, "PREVIEW_CHANGED")
    if asset == "intro":
        return Response(storage.read_bytes("assets/intro/template_vertical.png"), media_type="image/png")
    if asset == "body":
        return Response(storage.read_bytes(video.body_video_key), media_type="video/mp4")
    raise AppError(404, "NOT_FOUND")


@save_router.post("/{video_id}/save-with-intro")
def save_with_intro(video_id: uuid.UUID, movie: UploadFile, user: CurrentUser, db: DbSession,
                    file_name: Annotated[str, Form(alias="fileName", min_length=1, max_length=100)],
                    accident_type_name: Annotated[str, Form(alias="accidentTypeName", min_length=1, max_length=30)],
                    generation_id: Annotated[int, Form(alias="previewGenerationId")]):
    video = db.get(Video, video_id, with_for_update=True)
    if video is None or video.created_by != user.id:
        raise AppError(404, "VIDEO_NOT_FOUND")
    generation = preview.latest_generation(db, video_id)
    if (not generation or generation.id != generation_id or generation.status != JobStatus.COMPLETED
            or not preview.is_rendered_body(generation) or not video.body_video_key):
        raise AppError(409, "PREVIEW_CHANGED")
    title, accident = file_name.strip(), accident_type_name.strip()
    if not title or not accident:
        raise AppError(400, "INVALID_INPUT")
    if video.stage == VideoStage.COMPLETED:
        if video.title == title and video.accident_type and video.accident_type.name == accident:
            return {"status": "COMPLETED"}
        raise AppError(409, "ALREADY_SAVED")
    if video.stage != VideoStage.GENERATION:
        raise AppError(409, "INVALID_STAGE")
    body = storage.read_bytes(video.body_video_key)
    # The original bytes are retained. Only a static H.264 picture and MP4 metadata are added.
    max_bytes = len(body) + 8 * 1024 * 1024
    if movie.size is not None and movie.size > max_bytes:
        raise AppError(413, "FILE_TOO_LARGE")
    data = movie.file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise AppError(413, "FILE_TOO_LARGE")
    try:
        seconds = final_duration(body, data)
    except ValueError as exc:
        raise AppError(400, "INVALID_VIDEO", str(exc)) from exc
    key = f"videos/{video.id}/{generation.id}/titled-{uuid.uuid4().hex}.mp4"
    storage.upload_bytes(key, data, "video/mp4")
    video.video_key, video.duration_sec = key, seconds
    library_service.save_video(db, user.id, video.id, title, accident)
    return {"status": "COMPLETED"}
