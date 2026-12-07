"""Keep uploaded file references with queued and completed messages."""
import sqlalchemy as sa
from alembic import op

revision = "0003_attachments"
down_revision = "p3_0003_tool_call_id_text"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tasks", sa.Column("attachments", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    op.drop_column("tasks", "attachments")
