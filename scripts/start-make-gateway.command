#!/bin/zsh
set -eu
cd "${0:A:h}/.."
# macOS libpq can misparse Korean socket paths under a UTF-8 C locale.
# Keep libpq's character classification stable and Python text I/O in UTF-8.
export LC_ALL=C
export LANG=C
export PYTHONUTF8=1
export AWS_ENDPOINT_URL_S3=http://127.0.0.1:4568
export AWS_REQUEST_CHECKSUM_CALCULATION=when_required
export AWS_ACCESS_KEY_ID=S3RVER
export AWS_SECRET_ACCESS_KEY=S3RVER
export S3_BUCKET=korail-test
echo 'Make 완료 알림 수신 서버를 시작합니다. 이 창을 열어 두세요.'
.venv/bin/python - <<'PY'
from sqlalchemy import text
from app.core.database import engine

with engine.connect() as connection:
    connection.execute(text("SELECT 1"))
print("DB 연결 확인 완료")
engine.dispose()
PY
exec .venv/bin/python -m uvicorn app.make_gateway:app --host 127.0.0.1 --port 8091
