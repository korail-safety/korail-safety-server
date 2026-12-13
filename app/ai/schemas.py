from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel



class CamelModel(BaseModel):
    """응답 필드를 camelCase로 내보내기 위한 공통 베이스."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class AnalyzeStartResponse(CamelModel):
    job_id: int
    status: str


class AnalyzeStatusResponse(CamelModel):  # GET/videos/{video_id}/analysis에서 응답받을 때
    status: str
    step: str | None = None
    error_code: str | None = None



class GenerationStatusResponse(CamelModel):  # GET /videos/{video_id}/generation에서 응답받을 때
    status: str
    intro_title: str | None = None
    # Make가 보고한 진행 단계(GENERATE_SCENES / ADD_NARRATION / MERGE_VIDEO)와 진행률(0~100).
    # 아직 보고 전이면 null. 여기 필드가 없으면 값을 넘겨도 응답에서 조용히 빠진다
    step: str | None = None
    progress: int | None = None
    error_code: str | None = None


class PreviewNarration(CamelModel):
    text: str
    audio_url: str
    start: float
    seconds: float
    heading: str | None = None


class PreviewScene(CamelModel):
    index: int
    video_url: str
    description: str
    duration_sec: float | None = None
    section_heading: str | None = None
    narration: list[PreviewNarration]


class GenerationResultResponse(CamelModel):  # GET /videos/{video_id}/result에서 응답받을 때
    video_url: str | None = None
    browser_intro: bool = False
    preview_generation_id: int | None = None
    scenes: list[PreviewScene] = Field(default_factory=list)
    save_status: str | None = None
    save_error_code: str | None = None
    accident_type_name: str | None = None
    duration_sec: int | None = None
    requires_intro_generation: bool = False
    suggested_file_name: str | None = None

class SourceRect(CamelModel):
    x: float
    y: float
    width: float
    height: float

class ExtractedSource(CamelModel):
    """근거 하나 (페이지, 원문 일부, 박스 좌표)"""

    page: int
    text: str 
    rects: list[SourceRect] | None = None

class ExtractedItemResponse(CamelModel):
    field_key: str
    content: str
    ai_content: str
    # 구버전 프론트 호환용 — sources[0]과 동일한 값
    source_page: int | None = None
    source_text: str | None = None
    source_rects: list[SourceRect] | None = None
    sources: list[ExtractedSource] = []
    edited_at: datetime | None = None

class AnalysisResultResponse(CamelModel):
    # 보고서 전체 페이지 수 (원문 뷰어 페이지 이동용)
    total_pages: int
    items: list[ExtractedItemResponse]


class ReportPageResponse(CamelModel):
    page_no: int
    text: str
    image_url: str | None = None


class UpdateItemRequest(BaseModel):  # 요청 바디라 camelCase 불필요
    # 스토리보드 생성 프롬프트로 들어가므로 길이를 제한한다 (AI 추출 결과는 200자 안팎, 프론트도 500자)
    content: str = Field(max_length=500)


# OpenAI Structured Outputs용 JSON 스키마 — extracted_items.field_key 4종류에 맞춤
def _field_schema(description: str) -> dict:
    return {
        "type": "object",
        "description": description,
        "properties": {
            "content": {"type": "string"},
            "sources": {
                "type": "array",
                "description": "이 내용의 근거가 되는 원문 위치 목록. 근거를 찾을 수 없으면 빈 배열.",
                "items": {
                    "type": "object",
                    "properties": {
                        "source_page": {
                            "type": "integer",
                            "description": "근거 페이지 번호(1부터 시작)",
                        },
                        "source_text": {
                            "type": "string",
                            "description": "근거가 되는 원문 일부",
                        },
                    },
                    "required": ["source_page", "source_text"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["content", "sources"],
        "additionalProperties": False,
    }


EXTRACTED_FIELDS_SCHEMA = {
    "type": "object",
    "properties": {
        "accident_overview": _field_schema("사고 개요"),
        "accident_cause": _field_schema("사고 원인"),
        "action_taken": _field_schema("조치 사항"),
        "prevention": _field_schema("재발 방지 대책"),
        "suggested_title": {
            "type": "string",
            "description": (
                "보고서 내용을 바탕으로 한 영상 제목 추천. 한국어로, "
                "사고 유형과 핵심 상황이 드러나게 간결히 (예: '선로 작업 중 안전모 미착용 사고'). "
                "30자 이내."
            ),
        },
    },
    "required": [
        "accident_overview",
        "accident_cause",
        "action_taken",
        "prevention",
        "suggested_title",
    ],
    "additionalProperties": False,
}
