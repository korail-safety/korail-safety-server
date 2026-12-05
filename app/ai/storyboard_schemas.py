# app/ai/storyboard_schemas.py
from pydantic import Field

from app.ai.schemas import CamelModel


class StoryboardScene(CamelModel):
    index: int
    image_url: str | None = None
    description: str | None = None
    duration_sec: int | None = None
    status: str
    error_code: str | None = None

class StoryboardResponse(CamelModel):
    status: str
    scenes: list[StoryboardScene]
    error_code: str | None = None

class StoryboardRevisionRequest(CamelModel):
    scene_index: int
    # 비어 있으면 원래 내용 그대로 다시 만든다. 너무 긴 요청(비용·품질)은 막는다 (프론트도 500자)
    prompt: str = Field(max_length=500)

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
                        "enum": ["engineer", "station_master", "controller"],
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
                            "enum": ["engineer", "station_master", "controller"],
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