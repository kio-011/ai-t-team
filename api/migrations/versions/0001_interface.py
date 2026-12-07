"""Participant 4 interface tables. Shared queue/history tables belong to participant 3."""
import sqlalchemy as sa
from alembic import op

revision = "0001_interface"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("interface_users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(80), unique=True, nullable=False),
        sa.Column("password_hash", sa.Text, nullable=False),
        sa.Column("timezone", sa.String(80), nullable=False))
    op.create_table("interface_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("interface_users.id"), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("expires", sa.Integer, nullable=False))
    op.create_table("interface_pair_codes",
        sa.Column("code_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("interface_users.id"), nullable=False),
        sa.Column("expires", sa.Integer, nullable=False))
    op.create_table("interface_oauth_states",
        sa.Column("state_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("interface_users.id"), nullable=False),
        sa.Column("session_hash", sa.String(64), nullable=False),
        sa.Column("verifier", sa.Text, nullable=False),
        sa.Column("expires", sa.Integer, nullable=False))
    op.create_table("interface_calendar_connections",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("interface_users.id"), primary_key=True),
        sa.Column("credentials", sa.Text, nullable=False))
    op.create_table("interface_reminders",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("interface_users.id"), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("due_at", sa.Integer, nullable=False),
        sa.Column("timezone", sa.String(80), nullable=False),
        sa.Column("recurrence", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False))
    op.create_index("ix_interface_reminders_user_id", "interface_reminders", ["user_id"])
    op.create_index("ix_interface_reminders_due_at", "interface_reminders", ["due_at"])
    op.create_table("interface_notifications",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("interface_users.id"), nullable=False),
        sa.Column("reminder_id", sa.String(36), sa.ForeignKey("interface_reminders.id"), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("due_at", sa.Integer, nullable=False),
        sa.UniqueConstraint("reminder_id", "due_at"))
    op.create_index("ix_interface_notifications_user_id", "interface_notifications", ["user_id"])


def downgrade():
    for table in ("interface_notifications", "interface_reminders", "interface_calendar_connections",
                  "interface_oauth_states", "interface_pair_codes", "interface_sessions", "interface_users"):
        op.drop_table(table)
