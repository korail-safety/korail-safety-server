# 영상 생성 개선 — 개발자 인수인계

## 기준과 범위

- 기준: `42f4c9c966d613f7299583e4d88138f464fd7f2d`.
- 최초 준비 당시 develop은 위 기준과 동일했다. 이후 develop `7475069`를 작업 브랜치에 통합하고 완료 처리 충돌을 해결했다.
- 보고서 → 분석 → 스토리보드 → 생성 클립 → 음성/장표/항목 합성 → 파일 저장 → 완료 순서.
- 현재 Make 모델 한도에 맞춰 클립당 최대 30초, 합성 규격은 864×1536(9:16).
- 프런트엔드 수정 없음. 기존 MP4와 스토리보드는 자동 변경되지 않는다.

## 적용 순서 / 커밋 경계

| 순서 | 제안 커밋 제목 | 내용 및 의존성 |
|---|---|---|
| 01 | feat: add optional local Make file gateway | config/.env.example, make_files, make_gateway, 로컬 실행 스크립트, ai/internal의 파일 URL 생성 부분, Alembic URL % 처리. 기본값 false로 기존 S3 동작 유지. |
| 02 | fix: persist final videos before marking generation complete | storage, final_video, internal의 합성 준비 확인/최종 저장 후 완료, test_final_video. 01의 URL 경로 유지. |
| 03 | feat: persist storyboard content sections | nullable section 모델/마이그레이션과 로컬 적용 스크립트. 생성 코드가 section을 저장하기 전 먼저 적용. |
| 04 | feat: compact training scripts and compose timed narration | 분석/스토리보드 프롬프트·스키마, video_plan, ai의 클립 계획/재사용/장면별 음성, video_plan 테스트와 Make 38 템플릿. 03 컬럼에 저장·수정 시 복사. |
| 05 | feat: prepend report topic intro card | intro_card, 제목 템플릿 PNG/출처, ai의 제목 전달·introScenePrefix, intro 테스트. 기존 webhook 테스트도 장표 생성을 모의 처리. |
| 06 | feat: overlay styled training section labels | section_labels, ai의 sectionElementsByIndex, section 테스트, 인수인계 문서. 03의 section을 사용. |

각 단계는 앞 단계 위에 순서대로 적용한다. 04는 03 없이 실행하면 DB 컬럼 오류가 날 수 있다. 05/06 없이도 04의 영상 생성 요청 자체는 실행 가능해야 한다. 실제 서비스 활성화는 Make 변경과 함께 묶어서 검증한다.

## 최종 동작

- 추출: 문장 수 제한 대신 원문의 서로 다른 사실·주체·조건을 보존한다. 근거 문장 표시는 기존 최대 5개.
- 본편: 30~35초가 우선 목표이며 최소 길이/강제 상한이 아니다. 보통 2~4장면, 단순 사건은 5~9초 목표.
- 사건/당시 조치/재발방지를 모두 검토하되 원문에 없는 항목은 영상 장면에서 생략한다. 누락 안내는 나레이션으로 만들지 않는다. 누락 전용 검수 UI는 추가하지 않았다.
- 첫 구성의 긴 분량/대기 시간은 1회 재작성 요청. 재작성 후 필수 내용 때문에 목표를 초과하는 구성은 허용한다. 추정 시간은 공백 포함 글자 수/4 + 1초이므로 실제 TTS 길이와 다를 수 있다.
- 장면별 나레이션과 전체 대본 음성은 둘 중 하나만 합성한다. 실제 음성 길이 측정/무음 자동 제거는 미구현.
- 스토리보드 이미지와 캐릭터 이미지는 모두 현재 생성 참조에 포함된다. 캐릭터시트만 전달하는 구조가 아니다.
- 장표: 제안 제목 → 사용자 제목 → 기본 제목 순으로 선택. 최대 30자/2줄, 도입 3초, 별도 음성 없음.
- 표시: 01 사건 경위 / 02 당시 조치 / 03 재발방지. 구분 번호는 항목별 고정이며 중간 항목이 없으면 01 다음 03이 나올 수 있다. 기존 section=NULL은 임의 추정하지 않는다.
- 표시 디자인: x56/y88, 네이비 360×104px, 좌우 40/상하 20px 텍스트 영역 여백, Noto Sans KR 34px/700, 시안 6px 선, 양끝 0.15초 페이드. 표시 때문에 길이를 추가하지 않는다.
- 완료: `videos/{generationId}/final.mp4`가 저장되어야 완료. 이미 파일이 있으면 재다운로드하지 않는다. 자동 다운로드는 지정된 JSON2Video CDN만 허용한다.

## Make 연동 계약

이 문서는 로컬 코드와 이전에 확인한 시나리오 변경 기록 기준이다. Make의 현재 배포 상태를 이 준비 작업에서 다시 조회하거나 수정하지 않았다.

| 대상 | 서버가 보내는 값 / 필요한 처리 |
|---|---|
| 생성 입력 scenes | index는 스토리보드 번호가 아닌 묶인 생성 클립 번호. needsGeneration, existingSceneVideoUrl, durationSec, videoPrompt를 사용. imageUrl은 첫 참조, characterSheetUrls는 추가 스토리보드와 캐릭터 참조를 모두 포함. 배열 순서 유지. |
| narrationSegments | 클립 내부 start/text/durationSec/section. 합성 음성은 아래 서버 제작 fragment를 사용. |
| Final 38 Text aggregator | `docs/local-testing/make-module38-after.txt` 원문 사용. voiceElementsByIndex[index]가 있으면 legacy 전체 voice를 넣지 않는다. fragment는 앞에 쉼표가 있는 JSON 요소 목록 문자열. |
| Final 38 항목 표시 | sectionElementsByIndex[index]를 video/voice 뒤에 삽입. 없으면 빈 문자열. fragment에는 배경 HTML과 text가 함께 들어가므로 단일 객체로 감싸지 않는다. |
| Final 39 scenes | `[ {{ifempty(1.introScenePrefix; emptystring)}}{{38.text}} ]`. introScenePrefix는 장면 JSON과 뒤따르는 쉼표. 본편 scenes에 별도로 중복 삽입하지 않는다. |
| 최종 완료 callback | generationId, status, videoKey, durationSec에 videoUrl(렌더 결과 원본 URL)을 추가. 파일 미저장 + videoUrl 없음이면 완료 처리하지 않음. |
| callback 실패 | 409는 장면 미준비. 파일과 videoUrl이 모두 없으면 FAILED/E-305를 저장한다. 복구 URL이 있을 때 다운로드·저장 중 일시 오류는 503으로 반환하며 완료 상태를 저장하지 않는다. 준비/저장 상태를 확인 후 재시도한다. |

Final 모듈 번호는 기존 시나리오 기록 기준(38: aggregation, 39: compose). 복제한 시나리오에서는 모듈 참조 번호를 해당 시나리오에 맞게 조정한다. 모델 duration 지원과 images 배열 전체 전달, 긴 생성 폴링 종료 조건도 실제 시나리오에서 확인한다. 이 텍스트만으로 전체 Make blueprint 백업을 대체하지 않는다.

운영 전 원본 시나리오를 복제/내보내기하고, 비밀값을 제거한 설정과 변경 모듈을 함께 리뷰한다. 실행 중인 구버전 요청이 끝난 후 전환한다. 토큰/웹훅/서명 URL은 Git에 저장하지 않는다.

## 환경 / 마이그레이션

- 일반 S3 배포: `MAKE_FILE_GATEWAY=false`. 공개 콜백 주소와 S3 권한을 운영 환경에 맞게 설정한다.
- 로컬 게이트웨이: true + 별도 수신 서버 + 기존 터널 필요. `start-make-gateway.command`는 로컬 S3rver용 설정을 사용하므로 운영 실행 명령으로 쓰지 않는다.
- 마이그레이션: `alembic upgrade head`. 새 revision은 a46d2c109b87, 부모는 2c58ad3116a2. 최신 개발자 변경을 다시 가져온 뒤 다중 head 여부 확인.
- 먼저 DB 컬럼을 추가한 뒤 section을 읽고 쓰는 앱을 재시작한다. 롤백 시 먼저 코드·Make를 이전 호환 상태로 되돌리고, 앱이 section을 사용 중인 상태에서 컬럼을 삭제하지 않는다.

## 검증 및 한계

```sh
.venv/bin/python scripts/test-offline.py
git diff --check
```

오프라인 실행기는 개인 .env를 읽지 않는 임시 작업 디렉터리, 더미 환경값, 메모리 SQLite를 사용하며 소켓/DNS 통신을 차단한다. develop `7475069` 통합 후 기능 테스트 36개 통과. 파일/복구 URL 누락 시 E-305, 파일 저장 후 재통지 시 오류 해제, 외부 실패 코드 유지, 빈 파일·미존재·접근 오류 구분을 추가 확인했다. 테스트 중 의도한 저장 실패 로그는 실패 분기 검증 결과다.

최종 합성 실검증은 별도: 새 PDF → 대본 → 영상에서 음성 1회, 도입 3초, 구간 표시·여백, 자막, 최종 라이브러리 재생 확인. 최신 360×104 디자인의 실제 외부 렌더는 아직 이 준비 작업에서 검증하지 않았다. 코드 단위 테스트 통과를 외부 전체 생성 성공으로 해석하지 않는다.

## 커밋 제외

- 개인 .env, 로그, DB/소켓, 로컬 저장소, 생성 MP4/PDF, 백업 ZIP과 과거 복구 기록.
- docs/proposals/*, docs/local-testing/make-module38-before.txt.
- docs/local-testing의 과거 경과 문서(content-duration, final-storage, intro-card, section-labels)는 옛 기준과 개인 작업 식별자가 섞여 있어 이번 커밋 묶음에서 제외하고 이 문서를 사용한다. 원본은 로컬에 보존한다.
- 예외: `docs/local-testing/make-module38-after.txt`는 현행 매핑 원문이며 테스트가 읽으므로 포함한다.
- `app/assets/intro/title-card-portrait.png`와 출처 README는 기능 의존 자산으로 포함한다.
