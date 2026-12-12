"""Keep the exact recordings and their offsets with each storyboard revision."""
from alembic import op
import sqlalchemy as sa

revision = "bf3e917ad528"
down_revision = "e12c9a8b761f"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("storyboards", sa.Column("narration_cues", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("storyboards", "narration_cues")
