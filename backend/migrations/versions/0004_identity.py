"""identity: administrators, admin sessions, agents, credentials

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.func.now()


def _id():
    return sa.Column("id", UUID, primary_key=True, server_default=sa.text("gen_random_uuid()"))


def upgrade() -> None:
    op.create_table(
        "administrators", _id(),
        sa.Column("organization_id", UUID, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("username", name="uq_administrators_username"),
        sa.UniqueConstraint("organization_id", "id", name="uq_administrators_org_id"),
        sa.CheckConstraint("username ~ '^[a-z][a-z0-9_.-]{2,31}$'", name="ck_administrators_username"),
    )
    op.create_table(
        "admin_sessions", _id(),
        sa.Column("organization_id", UUID, nullable=False),
        sa.Column("administrator_id", UUID, nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["organization_id", "administrator_id"],
                                ["administrators.organization_id", "administrators.id"], name="fk_admin_sessions_admin_org"),
        sa.UniqueConstraint("token_hash", name="uq_admin_sessions_token_hash"),
        sa.CheckConstraint("length(token_hash) = 64", name="ck_admin_sessions_hash"),
        sa.CheckConstraint("expires_at > created_at", name="ck_admin_sessions_expiry"),
    )
    op.create_index("ix_admin_sessions_administrator", "admin_sessions", ["administrator_id"])
    op.create_table(
        "agents", _id(),
        sa.Column("organization_id", UUID, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("agent_type", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default=sa.text("'active'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("organization_id", "id", name="uq_agents_org_id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_agents_org_name"),
        sa.CheckConstraint("length(name) between 1 and 100", name="ck_agents_name"),
        sa.CheckConstraint("description is null or length(description) <= 500", name="ck_agents_description"),
        sa.CheckConstraint("agent_type in ('independent','delegated')", name="ck_agents_type"),
        sa.CheckConstraint("status in ('active','suspended','revoked')", name="ck_agents_status"),
    )
    op.create_table(
        "credentials", _id(),
        sa.Column("organization_id", UUID, nullable=False),
        sa.Column("agent_id", UUID, nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["organization_id", "agent_id"], ["agents.organization_id", "agents.id"],
                                name="fk_credentials_agent_org"),
        sa.UniqueConstraint("token_hash", name="uq_credentials_token_hash"),
        sa.CheckConstraint("length(token_hash) = 64", name="ck_credentials_hash"),
        sa.CheckConstraint("label is null or length(label) <= 64", name="ck_credentials_label"),
        sa.CheckConstraint("expires_at > created_at", name="ck_credentials_expiry"),
    )
    op.create_index("ix_credentials_agent", "credentials", ["agent_id"])


def downgrade() -> None:
    op.drop_table("credentials")
    op.drop_table("agents")
    op.drop_table("admin_sessions")
    op.drop_table("administrators")
