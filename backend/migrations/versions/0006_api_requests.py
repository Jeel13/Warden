"""api_requests: durable record of authenticated gateway requests

Revision ID: 0006
Revises: 0005
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "api_requests",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("organization_id", UUID, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("agent_id", UUID, nullable=False),
        sa.Column("credential_id", UUID, sa.ForeignKey("credentials.id"), nullable=False),
        sa.Column("service_id", UUID, nullable=True),
        sa.Column("endpoint_id", UUID, sa.ForeignKey("endpoints.id"), nullable=True),
        sa.Column("operation_id", sa.String(), nullable=True),
        sa.Column("http_method", sa.String(), nullable=False),
        sa.Column("decision", sa.String(), nullable=True),
        sa.Column("reason_code", sa.String(), nullable=True),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("evidence", postgresql.JSONB(), nullable=True),
        sa.Column("execution_status", sa.String(), nullable=False, server_default=sa.text("'not_dispatched'")),
        sa.Column("upstream_status", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["organization_id", "agent_id"], ["agents.organization_id", "agents.id"],
                                name="fk_api_requests_agent_org"),
        sa.ForeignKeyConstraint(["organization_id", "service_id"], ["services.organization_id", "services.id"],
                                name="fk_api_requests_service_org"),
        sa.CheckConstraint("decision is null or decision in ('ALLOW','DENY','REVIEW')", name="ck_api_requests_decision"),
        sa.CheckConstraint(
            "execution_status in ('not_dispatched','dispatching','confirmed_response','failed_pre_dispatch','unknown')",
            name="ck_api_requests_execution_status"),
        sa.CheckConstraint("upstream_status is null or upstream_status between 100 and 599", name="ck_api_requests_upstream_status"),
        sa.CheckConstraint("upstream_status is null or execution_status = 'confirmed_response'", name="ck_api_requests_upstream_confirmed"),
        sa.CheckConstraint("latency_ms is null or latency_ms >= 0", name="ck_api_requests_latency"),
    )
    op.create_index("ix_api_requests_org_created", "api_requests", ["organization_id", "created_at"])
    op.create_index("ix_api_requests_agent_created", "api_requests", ["agent_id", "created_at"])


def downgrade() -> None:
    op.drop_table("api_requests")
