"""allow INTRO in stage/type checks and backfill body_video_key

Revision ID: c2109b537bf9
Revises: c4f8e4410255
Create Date: 2026-12-08 14:00:00+09:00

- videos.stage / jobs.type 는 VARCHAR + CHECK(허용값 목록)라서,
  코드에 INTRO를 추가해도 DB가 거부한다 → CHECK를 INTRO가 들어간 목록으로 다시 만든다.
- body_video_key 는 이 기능 이후 생성된 영상에만 채워지므로,
  이미 만들어진 영상(아직 인트로가 붙은 적 없음)은 video_key 를 그대로 복사한다.
"""
from typing import Sequence, Union

from alembic import op


revision: str = "c2109b537bf9"
down_revision: Union[str, Sequence[str], None] = "c4f8e4410255"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_STAGES = ("UPLOADED", "ANALYSIS", "STORYBOARD", "GENERATION", "COMPLETED")
NEW_STAGES = ("UPLOADED", "ANALYSIS", "STORYBOARD", "GENERATION", "INTRO", "COMPLETED")
OLD_TYPES = ("ANALYSIS", "STORYBOARD", "GENERATION")
NEW_TYPES = ("ANALYSIS", "STORYBOARD", "GENERATION", "INTRO")


def _in_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _replace_check(table: str, column: str, values: tuple[str, ...]) -> None:
    # 처음 테이블을 만들 때 생긴 이 컬럼의 CHECK 제약을 이름에 상관없이 찾아서 지운 뒤 다시 만든다
    op.execute(
        f"""
        DO $$
        DECLARE c record;
        BEGIN
            FOR c IN
                SELECT con.conname
                FROM pg_constraint con
                JOIN pg_class rel ON rel.oid = con.conrelid
                WHERE rel.relname = '{table}'
                  AND con.contype = 'c'
                  AND pg_get_constraintdef(con.oid) LIKE '%({column})::text%'
            LOOP
                EXECUTE format('ALTER TABLE {table} DROP CONSTRAINT %I', c.conname);
            END LOOP;
        END $$;
        """
    )
    op.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_{column} "
        f"CHECK ({column} IN ({_in_list(values)}))"
    )


def upgrade() -> None:
    _replace_check("videos", "stage", NEW_STAGES)
    _replace_check("jobs", "type", NEW_TYPES)
    op.execute(
        "UPDATE videos SET body_video_key = video_key "
        "WHERE body_video_key IS NULL AND video_key IS NOT NULL"
    )


def downgrade() -> None:
    # INTRO 값이 남아 있으면 예전 CHECK를 걸 수 없으므로 먼저 정리한다
    op.execute("UPDATE videos SET stage = 'GENERATION' WHERE stage = 'INTRO'")
    op.execute("DELETE FROM jobs WHERE type = 'INTRO'")
    _replace_check("videos", "stage", OLD_STAGES)
    _replace_check("jobs", "type", OLD_TYPES)
