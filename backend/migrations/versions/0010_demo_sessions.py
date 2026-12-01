"""hosted judge demonstration: exclusive visitor sessions
Revision ID: 0010
Revises: 0009
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None
U = postgresql.UUID(as_uuid=True)
J = postgresql.JSONB()
STATUSES = "('provisioning','active','ending','ended','failed')"
def upgrade() -> None:
    op.create_table(
        "demo_sessions",
        sa.Column("id", U, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("organization_id", U, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=True, unique=True),  # wiped when the session ends
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("process_epoch", U, nullable=True),
        sa.Column("fixture_prefix", sa.String(9), nullable=False, unique=True),
        sa.Column("fixtures", J, nullable=True),
        sa.Column("credential_ids", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("delegation_id", U, nullable=True),
        sa.Column("approval_ids", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("request_ids", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("steps", J, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("warden_cleanup_done", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("hub_cleanup_done", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.String(32), nullable=True),
        sa.CheckConstraint(f"status in {STATUSES}", name="ck_demo_sessions_status"),
        sa.CheckConstraint("fixture_prefix ~ '^d[0-9a-f]{8}$'", name="ck_demo_sessions_prefix"),
        sa.CheckConstraint("status <> 'active' or (token_hash is not null and process_epoch is not null)", name="ck_demo_sessions_active"),
    )
    # At most one session may hold the slot (provisioning or active).
    op.create_index("uq_demo_sessions_live", "demo_sessions", [sa.text("(true)")], unique=True,
                    postgresql_where=sa.text("status in ('provisioning','active')"))
    op.create_index("ix_demo_sessions_cleanup", "demo_sessions", ["status"],
                    postgresql_where=sa.text("not (warden_cleanup_done and hub_cleanup_done)"))
    op.create_table(
        "demo_control",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("access_code_hash", sa.String(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("id = 1", name="ck_demo_control_single_row"),
    )
    op.execute("insert into demo_control (id) values (1)")  # the row also serializes acquisitions (FOR UPDATE)
def downgrade() -> None:
    op.drop_table("demo_control")
    op.drop_index("ix_demo_sessions_cleanup", table_name="demo_sessions")
    op.drop_index("uq_demo_sessions_live", table_name="demo_sessions")
    op.drop_table("demo_sessions")
