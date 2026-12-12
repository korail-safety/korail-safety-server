# Make 영상 합성

서버를 배포하기 전에 Make의 영상 생성 및 콜백 시나리오를 먼저 적용한다. 서버는 장면 주소와 자막·음성 타임라인을 제공하고, Make와 JSON2Video가 원본 길이 측정, 마지막 프레임 유지, 속도 조정 및 MP4 출력을 담당한다.

- 영상 생성 시나리오의 데이터 저장소 검색 뒤에 현재 영상의 `scenes/{videoId}/` 경로 및 요청된 장면 번호에 모두 해당하는 레코드만 통과시킨다.
- 텍스트 집계 모듈(38) 뒤의 Make Code(135)에서 Python으로 `scene_durations.py`를 실행한다. 입력 `scenes`에 `38.text`를 연결하고 코드 끝에 `return {'durations': json.dumps(scene_durations(input['scenes']))}`를 추가한다.
- 합성 단계(102)는 `introRenderVersion: 1`, `timedRenderVersion: 1` 및 `sourceDurations` 객체를 전달한다. 값은 `{{ifempty(135.result.durations; "{}")}}`이다. `102.data.ok`가 참일 때 렌더(39)로 진행한다. `scenes` 배열 안에 `{{102.data.introScenePrefix}}{{ifempty(102.data.timedScenes; 38.text)}}`를 넣는다. 사용자가 생성 전에 확인한 제목이 첫 3초 장면에 들어간다.
- 본편·인트로 성공 콜백에서 `renderDurationSec`에는 `8.data.movie.duration`을 반올림 없이 전달하고, `videoUrl`에는 `8.data.movie.url`을 전달한다. 기존 `durationSec` 필드도 계속 전송한다.
- 인트로 렌더(129)는 서버가 `fitScenes`를 전달한 경우 해당 장면을 사용하여 `fitted.mp4`에 저장한다. 129번은 전환 전에 시작된 작업의 호환 경로다. 새 영상은 39번에서 완성되며 저장 API는 같은 MP4를 라이브러리에 등록한다. 보정 콜백(11)은 `corrected=true` 주소에 보정 파일의 키를 전달한다.

내보낸 전체 Make 설정은 인증 정보가 포함될 수 있어 비공개 백업으로 관리한다. 복원할 때에는 서버와 두 시나리오의 버전을 맞춘다.
