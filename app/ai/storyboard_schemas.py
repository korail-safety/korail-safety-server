# app/ai/storyboard_schemas.py
from pydantic import Field, model_validator
from typing import Self
from app.ai.schemas import CamelModel

CHARACTER_ROLES = ["engineer", "station_master", "controller"]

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
                    "description": {
                        "type": "string",
                        "description": "이 장면의 나레이션/자막용 설명(한국어, 1~2문장)",
                    },
                    "image_prompt": {
                        "type": "string",
                        "description": "이미지 생성 AI에 넘길 프롬프트(영어, 인물·행동·배경 구체 묘사)",
                    },
                    #힉스필드에 들어가는 영상 프롬프트
                    "video_prompt": {
                        "type": "string",
                        "description": (
                            "영상 생성 AI에 넘길 프롬프트(영어). image_prompt와 달리 정적 구도가 아니라 "
                            "동작의 시작→진행→끝과 카메라 움직임을 묘사. 레퍼런스 이미지들을 "
                            "'Image 1'(장면 구도), 'Image 2'/'Image 3'(등장인물 캐릭터시트, 순서는 "
                            "characters 배열 순서와 동일) 식으로 지칭해서 작성."
                        ),
                    },
                    "characters": {
                        "type": "array",
                        "description": "이 장면에 등장하는 인물의 key 목록(해당하는 것만, 없으면 빈 배열)",
                        "items": {
                            "type": "string",
                            "enum": CHARACTER_ROLES,
                        },
                    },
                    "duration_sec": {
                        "type": "integer",
                        "description": "이 장면의 description(나레이션)을 한국어로 자연스럽게 소리 내어 읽었을 때 걸리는 시간(초), 보통 3~10초 범위의 정수",
                    },
                },
                "required": ["description", "image_prompt", "characters", "duration_sec", "video_prompt"],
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
            "description": (
                "영상 생성 AI에 넘길 프롬프트(영어). 정적 구도가 아니라 동작의 시작→진행→끝과 "
                "카메라 움직임을 묘사. 레퍼런스 이미지들을 'Image 1'(장면 구도), "
                "'Image 2' 이후(등장인물 캐릭터시트)로 지칭해서 작성."
            ),
        },
    },
    "required": ["video_prompt"],
    "additionalProperties": False,
}