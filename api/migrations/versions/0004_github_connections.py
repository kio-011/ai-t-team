"""Personal GitHub tokens, one encrypted connection per user."""
import sqlalchemy as sa
from alembic import op

revision = "0004_github_connections"
down_revision = "0003_attachments"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "interface_github_connections",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("interface_users.id"), primary_key=True),
        sa.Column("login", sa.String(80), nullable=False),
        sa.Column("credentials", sa.Text(), nullable=False),
    )


def downgrade():
    op.drop_table("interface_github_connections")
