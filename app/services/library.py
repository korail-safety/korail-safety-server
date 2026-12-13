"""라이브러리(완성 영상) 저장·조회·수정·삭제. 본인이 만든 COMPLETED 영상만 다룬다."""

import io
import logging
import uuid

from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core import storage
from app.core.errors import AppError
from app.models import Storyboard, Video
from app.models.enums import VideoStage
from app.schemas.library import SortOrder
from app.services import accident_type as accident_type_service
from app.services.video_files import delete_video_and_files

logger = logging.getLogger(__name__)

# 라이브러리 카드용 썸네일: 원본 장면 이미지(1536x864 PNG, 수 MB)를 줄인 JPEG (수십 KB)
THUMBNAIL_WIDTH = 480
THUMBNAIL_QUALITY = 80


def _library_query(user_id: int):
    return select(Video).where(Video.created_by == user_id, Video.stage == VideoStage.COMPLETED)


def list_videos(
    db: Session,
    user_id: int,
    keyword: str | None,
    accident_type_id: int | None,
    sort: SortOrder,
) -> tuple[list[Video], int]:
    """검색·필터·정렬한 목록과, 필터와 상관없는 전체 개수"""
    query = _library_query(user_id).options(joinedload(Video.accident_type))
    if accident_type_id is not None:
        query = query.where(Video.accident_type_id == accident_type_id)
    if keyword and keyword.strip():
        # 제목에 포함되면 검색 (대소문자 무시). %, _ 는 글자 그대로 찾도록 이스케이프
        escaped = keyword.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(Video.title.ilike(f"%{escaped}%", escape="\\"))

    order = Video.updated_at.asc() if sort == SortOrder.OLDEST else Video.updated_at.desc()
    items = list(db.scalars(query.order_by(order, Video.id)).all())

    total_count = db.scalar(select(func.count()).select_from(_library_query(user_id).subquery()))
    return items, total_count or 0


def get_video(db: Session, user_id: int, video_id: uuid.UUID) -> Video:
    """본인 라이브러리 영상 1개. 없거나 아직 완성 전이면 404, 남의 영상이면 403"""
    video = db.scalar(
        select(Video).where(Video.id == video_id).options(joinedload(Video.accident_type))
    )
    if video is None or video.stage != VideoStage.COMPLETED:
        raise AppError(404, "VIDEO_NOT_FOUND", "영상을 찾을 수 없습니다.")
    if video.created_by != user_id:
        raise AppError(403, "FORBIDDEN", "본인 영상만 접근할 수 있습니다.")
    return video


def update_info(
    db: Session, user_id: int, video_id: uuid.UUID, title: str, accident_type_name: str
) -> Video:
    video = get_video(db, user_id, video_id)
    video.title = title
    video.accident_type = accident_type_service.find_or_create(db, user_id, accident_type_name)
    db.commit()
    db.refresh(video)
    return video


def delete_video(db: Session, user_id: int, video_id: uuid.UUID) -> None:
    video = get_video(db, user_id, video_id)
    delete_video_and_files(db, video)


def _first_scene_image_key(db: Session, video_id: uuid.UUID) -> str | None:
    """썸네일로 쓸 1번 장면 이미지. 이미지가 있는 가장 최신 revision을 고른다"""
    return db.scalar(
        select(Storyboard.image_key)
        .where(
            Storyboard.video_id == video_id,
            Storyboard.scene_index == 1,
            Storyboard.image_key.is_not(None),
        )
        .order_by(Storyboard.revision.desc())
        .limit(1)
    )


def _make_thumbnail(video_id: uuid.UUID, source_key: str) -> str:
    """장면 이미지를 가로 480px JPEG로 줄여 thumbnails/{videoId}/ 아래에 올리고 그 키를 돌려준다"""
    with Image.open(io.BytesIO(storage.read_bytes(source_key))) as image:
        image = image.convert("RGB")
        height = round(image.height * THUMBNAIL_WIDTH / image.width)
        image = image.resize((THUMBNAIL_WIDTH, height), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=THUMBNAIL_QUALITY, optimize=True)
    key = f"thumbnails/{video_id}/{uuid.uuid4().hex}.jpg"
    storage.upload_bytes(key, buffer.getvalue(), "image/jpeg")
    return key


def _thumbnail_key(db: Session, video: Video) -> str | None:
    """라이브러리 썸네일 키. 이미 작은 썸네일이 있으면 그대로 쓴다 (다시 저장해도 새로 만들지 않음).
    줄이다 실패하면 원본 장면 이미지를 그대로 쓴다 (썸네일 때문에 저장이 실패하지 않게)."""
    if video.thumbnail_key and video.thumbnail_key.startswith("thumbnails/"):
        return video.thumbnail_key
    source_key = _first_scene_image_key(db, video.id)
    if source_key is None:
        return None
    try:
        return _make_thumbnail(video.id, source_key)
    except Exception:
        logger.exception("영상 %s 썸네일 생성 실패 — 원본 장면 이미지를 씁니다", video.id)
        return source_key


def save_video(
    db: Session, user_id: int, video_id: uuid.UUID, title: str, accident_type_name: str
) -> Video:
    """완성 화면의 "저장하기": 이름·사고 유형을 정해 라이브러리에 넣는다 (stage = COMPLETED).

    영상 파일(video_key)이 있어야 저장할 수 있다. 이미 저장한 영상을 다시 저장하면
    이름·유형만 바뀐다 (여러 번 눌러도 된다).
    """
    video = db.get(Video, video_id)
    if video is None:
        raise AppError(404, "VIDEO_NOT_FOUND", "영상을 찾을 수 없습니다.")
    if video.created_by != user_id:
        raise AppError(403, "FORBIDDEN", "본인 영상만 접근할 수 있습니다.")
    if video.stage not in (VideoStage.GENERATION, VideoStage.INTRO, VideoStage.COMPLETED): # ← INTRO 추가
        raise AppError(409, "INVALID_STAGE", "지금 단계에서는 저장할 수 없습니다.")
    if video.video_key is None:
        raise AppError(409, "VIDEO_NOT_READY", "아직 완성된 영상이 없습니다.")

    video.title = title
    video.accident_type = accident_type_service.find_or_create(db, user_id, accident_type_name)
    video.stage = VideoStage.COMPLETED
    video.thumbnail_key = _thumbnail_key(db, video)
    # 라이브러리 영상이 되면 임시저장 기록은 의미가 없다
    video.is_draft = False
    db.commit()
    db.refresh(video)
    return video
