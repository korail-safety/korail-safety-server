"""Store the editorial section chosen for each storyboard revision."""

import sqlalchemy as sa
from alembic import op

revision = "e12c9a8b761f"
down_revision = "c2109b537bf9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("storyboards", sa.Column("section", sa.String(30), nullable=True))


def downgrade() -> None:
    op.drop_column("storyboards", "section")
