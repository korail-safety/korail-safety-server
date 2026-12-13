import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    ForeignKey,
    Identity,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin


class Storyboard(CreatedAtMixin, Base):
    """스토리보드. 수정 요청할 때마다 revision을 올려 새 행을 추가한다."""

    __tablename__ = "storyboards"
    __table_args__ = (UniqueConstraint("video_id", "scene_index", "revision"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    video_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    scene_index = mapped_column(Integer, nullable=False)  # 1부터 시작
    revision: Mapped[int] = mapped_column(Integer)
    section: Mapped[str | None] = mapped_column(String(30))
    narration_cues: Mapped[list[dict] | None] = mapped_column(JSON)
    # 현재 장면의 영어 이미지 프롬프트
    prompt: Mapped[str | None] = mapped_column(Text)
    image_key: Mapped[str | None] = mapped_column(String(500))
    description = mapped_column(Text, nullable=True)  # 장면 설명(시나리오)
    video_prompt: Mapped[str | None] = mapped_column(Text)
    character_keys: Mapped[list[str] | None] = mapped_column(JSON)  # 이 장면의 캐릭터시트 S3 key 목록
    duration_sec = mapped_column(Integer, nullable=True)  # 예상 길이(초)
    image_revision_request: Mapped[str | None] = mapped_column(Text, nullable=True)  # 사용자 이미지 수정 요청 원문
    motion_revision_request: Mapped[str | None] = mapped_column(Text, nullable=True)  # 사용자 요청(힉스필드 영상 프롬프트) 원문
