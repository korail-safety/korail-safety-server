"""Keep the approved intro title with its generation."""
from alembic import op
import sqlalchemy as sa

revision = "ea99849a217c"
down_revision = "bf3e917ad528"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("jobs", sa.Column("intro_title", sa.String(100), nullable=True))


def downgrade():
    op.drop_column("jobs", "intro_title")
