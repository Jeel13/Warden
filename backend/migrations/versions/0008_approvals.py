"""human approvals

Revision ID: 0008
Revises: 0007
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

U = postgresql.UUID(as_uuid=True)
J = postgresql.JSONB()


def _fk(col, table, name):
    return sa.ForeignKeyConstraint(["organization_id", col], [f"{table}.organization_id", f"{table}.id"], name=name)


def upgrade() -> None:
    op.create_table(
        "approvals",
        sa.Column("id", U, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("organization_id", U, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("api_request_id", U, sa.ForeignKey("api_requests.id"), nullable=False),
        sa.Column("agent_id", U, nullable=False),
        sa.Column("credential_id", U, sa.ForeignKey("credentials.id"), nullable=False),
        sa.Column("service_id", U, nullable=False), sa.Column("endpoint_id", U, nullable=False),
        sa.Column("delegation_id", U, nullable=True), sa.Column("task_grant_id", U, nullable=True),
        sa.Column("operation_id", sa.String(), nullable=False), sa.Column("http_method", sa.String(), nullable=False),
        sa.Column("request", J, nullable=False), sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("policy_snapshot", J, nullable=False), sa.Column("review_requirements", J, nullable=False),
        sa.Column("idempotency_scope", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("status_reason", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", U, nullable=True), sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.String(), nullable=True),
        sa.Column("execution_request_id", U, sa.ForeignKey("api_requests.id"), nullable=True),
        sa.Column("upstream_status", sa.Integer(), nullable=True),
        sa.UniqueConstraint("api_request_id", name="uq_approvals_request"),
        sa.UniqueConstraint("execution_request_id", name="uq_approvals_execution_request"),
        sa.UniqueConstraint("organization_id", "id", name="uq_approvals_org_id"),
        _fk("agent_id", "agents", "fk_approvals_agent_org"), _fk("service_id", "services", "fk_approvals_service_org"),
        _fk("endpoint_id", "endpoints", "fk_approvals_endpoint_org"), _fk("delegation_id", "delegations", "fk_approvals_delegation_org"),
        _fk("task_grant_id", "task_grants", "fk_approvals_task_org"), _fk("decided_by", "administrators", "fk_approvals_decider_org"),
        sa.CheckConstraint("status in ('pending','rejected','expired','invalidated','executing','executed','failed','unknown')", name="ck_approvals_status"),
        sa.CheckConstraint("expires_at > created_at", name="ck_approvals_expiry"),
        sa.CheckConstraint("length(request_hash) = 64", name="ck_approvals_hash"),
        sa.CheckConstraint("idempotency_scope is null or length(idempotency_scope) = 64", name="ck_approvals_scope"),
        sa.CheckConstraint("decision_note is null or length(decision_note) <= 500", name="ck_approvals_note"),
        sa.CheckConstraint("(status in ('executing','executed','failed','unknown')) = (execution_request_id is not null)", name="ck_approvals_execution"),
        sa.CheckConstraint("status in ('pending','expired','invalidated') or decided_at is not null", name="ck_approvals_decided"),
    )
    op.create_index("ix_approvals_org_status", "approvals", ["organization_id", "status", "created_at"])
    op.create_index("uq_approvals_blocking_scope", "approvals", ["idempotency_scope"], unique=True,
                    postgresql_where=sa.text("idempotency_scope is not null and status in ('pending','executing','executed','unknown')"))


def downgrade() -> None:
    op.drop_table("approvals")
