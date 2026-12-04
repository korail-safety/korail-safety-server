from datetime import datetime
from enum import StrEnum

from app.schemas.base import CamelModel


class DraftStep(StrEnum):
    """임시저장 작업이 멈춘 단계 (프론트 DRAFT_STEP과 같은 값).

    GENERATION: 영상 생성을 시작한 작업 (생성 중·실패·완성 후 저장 전).
    이어서 작업하면 생성 진행 화면으로 간다.
    """

    ANALYSIS = "ANALYSIS"
    STORYBOARD = "STORYBOARD"
    GENERATION = "GENERATION"


class DraftVideo(CamelModel):
    id: str
    # 보고서 제목 (분석 전이면 보고서 파일명)
    title: str
    updated_at: datetime
    step: DraftStep
    # 그 단계 작업(분석·스토리보드 생성)이 실패했는지 → 화면에 "오류 발생"
    failed: bool
    # 그 단계 작업이 아직 진행 중인지 (예: 분석 중에 뒤로가기로 나간 작업) → 진행 화면으로 이어서 보기
    in_progress: bool = False


class DraftsResponse(CamelModel):
    items: list[DraftVideo]
