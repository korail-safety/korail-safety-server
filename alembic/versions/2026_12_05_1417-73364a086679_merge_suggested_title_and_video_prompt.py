"""merge suggested_title and video_prompt

Revision ID: 73364a086679
Revises: 25bf3ba3e591, 62f28616fcdc
Create Date: 2026-12-05 14:17:07.158209+09:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '73364a086679'
down_revision: Union[str, Sequence[str], None] = ('25bf3ba3e591', '62f28616fcdc')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
