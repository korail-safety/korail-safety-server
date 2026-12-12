# app/ai/storyboard_schemas.py
from pydantic import Field, model_validator
from typing import Self
from app.ai.schemas import CamelModel
from app.core.video_sections import SECTIONS

CHARACTER_LABELS = {"engineer": "train operator", "station_master": "station master", "controller": "rail traffic controller"}
CHARACTER_ROLES = list(CHARACTER_LABELS)
VIDEO_PROMPT_DESCRIPTION = (
    "장면 이미지에서 시작하는 영어 연출 한 문단. 대상과 판단 근거, 핵심 동작 또는 상태, "
    "끝에 보이는 결과를 명시한다. 이미지 번호 매핑은 서버에서 앞에 붙인다."
)

class StoryboardScene(CamelModel):
    index: int
    image_url: str | None = None
    description: str | None = None
    duration_sec: int | None = None
    status: str
    error_code: str | None = None
    # 이 장면에 마지막으로 입력한 영상 동작 요청 원문 (화면에 "지금 반영된 동작"으로 보여준다). 없으면 null
    motion_instruction: str | None = None

class StoryboardResponse(CamelModel):
    suggested_title: str | None = None
    status: str
    scenes: list[StoryboardScene]
    error_code: str | None = None

class StoryboardRevisionRequest(CamelModel):
    scene_index: int
    image_instruction: str | None = Field(default=None, max_length=500)
    motion_instruction: str | None = Field(default=None, max_length=500)
    narration: str | None = Field(default=None, max_length=500)
    # 실패한 장면 "다시 만들기": 수정 요청 없이 원래 프롬프트로 이미지를 다시 그린다
    regenerate: bool = False

    @model_validator(mode="after")
    def normalize_and_check(self) -> Self:
        if self.image_instruction is not None:
            self.image_instruction = self.image_instruction.strip() or None
        if self.motion_instruction is not None:
            self.motion_instruction = self.motion_instruction.strip() or None
        if self.narration is not None:
            self.narration = self.narration.strip() or None
        if (
            not self.image_instruction
            and not self.motion_instruction
            and not self.narration
            and not self.regenerate
        ):
            raise ValueError("이미지, 영상 동작, 대사 중 하나는 입력해야 합니다.")
        return self

NARRATION_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["lines"],
    "properties": {"lines": {"type": "array", "minItems": 1, "items": {
        "type": "object", "additionalProperties": False, "required": ["section", "text"],
        "properties": {
            "section": {"type": "string", "enum": list(SECTIONS)},
            "text": {"type": "string", "description": "소리 내어 읽을 완결된 한국어 문장. 종결어미와 문장 부호까지 쓴다."},
        },
    }}},
}

# OpenAI Structured Outputs용 JSON 스키마 — 장면 구성(시나리오) 생성용
SCENE_BREAKDOWN_SCHEMA = {
    "type": "object",
    "properties": {
        "characters": {
            "type": "array",
            "description": (
                "이 영상에 등장하는 인물(역할) 목록 — 실제 장면에 쓰이는 역할만 포함. "
                "key는 정해진 목록 중에서만 고르고, description은 그 인물의 외모·복장을 "
                "일관되게 유지하기 위한 레퍼런스 설명(영어)."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "enum": CHARACTER_ROLES,
                    },
                    "description": {"type": "string"},
                },
                "required": ["key", "description"],
                "additionalProperties": False,
            },
        },
        "scenes": {
            "type": "array",
            "description": "안전교육 숏폼 영상에 들어갈 장면 목록. 장면 1개 = 핵심 행동/상황 1개.",
            "items": {
                "type": "object",
                "properties": {
                    "last_line": {
                        "type": "integer",
                        "description": "이 화면에 포함할 마지막 대본 줄 번호(1부터 시작). 직전 컷 다음 줄부터 포함.",
                    },
                    "image_prompt": {
                        "type": "string",
                        "description": "9:16 세로형 3D 교육 영상의 첫 스토리보드 한 장. 대상과 판단 근거가 보이는 한 순간을 영어로 묘사.",
                    },
                    #힉스필드에 들어가는 영상 프롬프트
                    "video_prompt": {
                        "type": "string",
                        "description": VIDEO_PROMPT_DESCRIPTION,
                    },
                    "characters": {
                        "type": "array",
                        "description": "화면에 등장하며 시트를 사용할 등록 역할의 key만 참조 순서대로 나열. 해당 없으면 빈 배열.",
                        "items": {
                            "type": "string",
                            "enum": CHARACTER_ROLES,
                        },
                    },
                },
                "required": ["last_line", "image_prompt", "characters", "video_prompt"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["characters", "scenes"],
    "additionalProperties": False,
}

# OpenAI Structured Outputs용 JSON 스키마 — 영상 동작 수정 시 video_prompt만 재생성할 때 사용
VIDEO_PROMPT_SCHEMA = {
    "type": "object",
    "properties": {
        "video_prompt": {
            "type": "string",
            "description": VIDEO_PROMPT_DESCRIPTION,
        },
    },
    "required": ["video_prompt"],
    "additionalProperties": False,
}
