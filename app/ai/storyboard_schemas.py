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
            "description": "보고서의 핵심 교육 메시지를 압축한 본편 장면 목록. 사건 경위·원인 → 당시 실제 조치 → 재발방지 행동 순서. 세 항목은 모두 검토하되 근거가 없는 항목은 장면 자체를 생략. 누락·제작·검수 안내를 영상에 넣지 않음. 핵심 정리는 마지막 문장에 통합하고 별도 장면을 만들지 않음. 제목·교육 안내·도입 인사는 별도 시작 장표이므로 제외. 먼저 짧은 한국어 나레이션을 작성한 뒤 이를 보여줄 장면을 구성. 본편은 30~35초, 보통 2~4장면을 우선 목표로 하되 짧은 내용을 늘리지 않음. 사건 경위는 5~9초를 우선 목표로 전달. CCTV 확인으로 같은 사건을 다시 설명하지 않음. 무음 대기·반복·연결 동작으로 분량을 채우지 않음. 서로 다른 필수 행동이 많을 때만 필요한 길이로 확장. 원문에 없는 원인·조치·대책 생성 금지.",
            "items": {
                "type": "object",
                "properties": {
                    "section": {
                        "type": "string",
                        "enum": ["incident", "action_taken", "prevention"],
                        "description": "교육 항목: 사건 경위·원인, 당시 실제 조치, 재발방지 행동. 원문에 근거가 있는 항목만 포함하고 이 순서를 유지. 없는 항목을 채우는 장면 금지. 핵심 정리는 마지막 장면에 포함하며 별도 section은 없음.",
                    },
                    "description": {
                        "type": "string",
                        "description": "한국어 나레이션/자막용 짧은 한 문장. 해당 구간에서 한 번만 읽는 나레이션. 핵심 정리는 마지막 문장 자체에 통합하며 별도 요약 문장을 추가하지 않음. 장면당 핵심 메시지 하나만 전달하며 행위 주체·핵심 행동·필수 조건은 보존. 중복·불필요한 배경 설명 금지. '보고서에 없습니다' 같은 자료 누락·제작·검수 안내 금지. 짧은 대본부터 작성하고 시간을 채우려고 말을 추가하지 않음. 공백·문장부호 포함 글자 수는 (duration_sec - 1) × 4 이하를 목표로 작성.",
                    },
                    "image_prompt": {
                        "type": "string",
                        "description": "검수용 스토리보드 한 장의 영어 프롬프트. 인물·배경·핵심 행동의 대표 순간을 단정한 복장의 3D 애니메이션으로 묘사. 실사·선정적 묘사 금지.",
                    },
                    #힉스필드에 들어가는 영상 프롬프트
                    "video_prompt": {
                        "type": "string",
                        "description": (
                            "히그스필드에 그대로 전달할 독립적인 영어 영상 프롬프트. 장소·설비·인물과 "
                            "동작의 시작→진행→끝, 카메라 구도를 명시. Image 1은 스토리보드 이미지로 "
                            "배경·설비·인물 배치와 상황을 참고하며, 설명한 행동을 자연스럽게 진행. "
                            "Image 2 이후는 characters 순서의 캐릭터시트로 각 번호와 역할을 연결. "
                            "캐릭터의 외모·복장에만 참고하고 시트 구도나 정지 자세는 재현하지 않음. "
                            "캐릭터시트가 없으면 Image 1만 참조. 정지 화면 확대만으로 동작을 대신하지 않음. "
                            "핵심 행동은 즉시 시작해 한 번만 수행하고 완료 구도는 마지막 0.5~1초만 유지. 긴 도입·무음 대기·모니터 응시·반복 동작 금지. 나레이션의 핵심 대상과 행동이 화면에 명확하게 보여야 함. "
                            "본편에 제목·교육 안내·도입 인사 장면을 넣지 않음. 마지막 핵심 정리는 완료된 행동의 결과 구도에서 후처리로 전달하며 추가 행동·별도 장표·문구 생성 지시 금지. "
                            "단정한 3D 애니메이션, 실사·선정적 묘사 금지. "
                            "대사·나레이션·배경음악·자막·설명 문구 생성 지시 금지."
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
                        "minimum": 3,
                        "maximum": 30,
                        "description": "description의 공백·문장부호 포함 글자 수 / 4 + 1초 여유를 올림한 초 단위 정수. 설명과 핵심 행동이 함께 끝나도록 구성하며 종료 여유는 0.5~1초 목표. 동작만을 위한 긴 여유를 추가하지 않음. 단순 사건 경위는 5~9초 우선 목표. 본편 합계 30~35초는 목표이며 최소 길이가 아님. 길면 대본부터 압축하고 시간 숫자만 줄이지 않음. 장면별 최대 30초는 모델 한도이며 넘으면 의미 단위로 나눔.",
                    },
                },
                "required": ["section", "description", "image_prompt", "characters", "duration_sec", "video_prompt"],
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
                "사용자의 동작 수정 요청을 반영한 독립적인 영어 영상 프롬프트. "
                "장소·설비·인물, 동작의 시작→진행→끝과 카메라 구도를 명시. "
                "Image 1은 스토리보드 이미지로 배경·설비·인물 배치와 상황을 참고. "
                "Image 2 이후는 목록 순서의 캐릭터시트로 각 번호와 역할을 연결. "
                "캐릭터시트가 없으면 Image 1만 참조. 장면의 일관성을 유지하며 행동 변화를 명확하게 표현. "
                "정지 화면 확대만으로 동작을 대신하지 않고 필요한 경우 카메라 구도를 자연스럽게 변경. "
                "핵심 행동은 즉시 시작해 한 번만 수행하고 완료 구도는 마지막 0.5~1초만 유지. 긴 도입·무음 대기·모니터 응시·반복 동작 금지. 나레이션의 핵심 대상과 행동이 화면에 명확하게 보여야 함. "
                "캐릭터 외모·복장만 참고하며 시트 구도는 재현하지 않음. "
                "단정한 3D 애니메이션, 실사·선정적 묘사 금지. "
                "대사·나레이션·배경음악·자막·설명 문구 생성 지시 금지."
            ),
        },
    },
    "required": ["video_prompt"],
    "additionalProperties": False,
}
