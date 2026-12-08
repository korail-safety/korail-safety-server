#!/bin/zsh
set -eu
cd "${0:A:h}/.."
export LC_ALL=C LANG=C PYTHONUTF8=1
echo '영상 순서 표기용 DB 업데이트를 적용합니다.'
.venv/bin/python - <<'PY'
from sqlalchemy import text
from app.core.database import engine
with engine.connect() as connection:
    active = connection.execute(text("SELECT count(*) FROM jobs WHERE status = 'IN_PROGRESS' AND type IN ('ANALYSIS', 'STORYBOARD')")).scalar_one()
    if active:
        raise SystemExit('분석 또는 스토리보드 생성 중입니다. 완료된 뒤 이 파일을 다시 실행하세요.')
engine.dispose()
PY
.venv/bin/python -m alembic upgrade a46d2c109b87
# The existing local API watches .env for reload; keep its contents unchanged.
touch .env
echo 'DB 업데이트 완료. 실행 중인 로컬 API의 재시작을 요청했습니다.'
echo 'API 창에 Application startup complete가 표시되면 새 PDF로 테스트하세요.'
