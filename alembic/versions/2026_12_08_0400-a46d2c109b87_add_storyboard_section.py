"""Preserve report sections for composition labels; existing rows stay unlabeled."""
from alembic import op
import sqlalchemy as sa

revision = "a46d2c109b87"
down_revision = "2c58ad3116a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("storyboards", sa.Column("section", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("storyboards", "section")
