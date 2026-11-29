"""customer delegation, consent, task grants, endpoint controls, budget reservations, credential purposes

Revision ID: 0007
Revises: 0006
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

U = postgresql.UUID(as_uuid=True)
J = postgresql.JSONB()
NOW = sa.func.now()


def _id():
    return sa.Column("id", U, primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _org():
    return sa.Column("organization_id", U, sa.ForeignKey("organizations.id"), nullable=False)


def _ts(name, nullable=False):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, server_default=None if nullable else NOW)


def _fk(col, table, name):
    return sa.ForeignKeyConstraint(["organization_id", col], [f"{table}.organization_id", f"{table}.id"], name=name)


LIMITS = "budget_used_cents >= 0 and (budget_cents is null or (budget_cents > 0 and budget_used_cents <= budget_cents))"


def upgrade() -> None:
    op.drop_constraint("ck_audit_actor_type", "audit_events", type_="check")
    op.create_check_constraint("ck_audit_actor_type", "audit_events", "actor_type in ('admin','agent','system','anonymous','customer')")
    op.create_unique_constraint("uq_endpoints_org_id", "endpoints", ["organization_id", "id"])

    op.create_table(
        "external_users", _id(), _org(),
        sa.Column("issuer", sa.String(), nullable=False), sa.Column("subject", sa.String(), nullable=False), _ts("created_at"),
        sa.UniqueConstraint("organization_id", "issuer", "subject", name="uq_external_users_identity"),
        sa.UniqueConstraint("organization_id", "id", name="uq_external_users_org_id"),
        sa.CheckConstraint("subject ~ '^[a-z0-9_]{1,64}$'", name="ck_external_users_subject"),
    )
    op.create_table("used_assertions", sa.Column("jti", sa.String(), primary_key=True), _ts("expires_at", nullable=False))
    op.alter_column("used_assertions", "expires_at", server_default=None)

    op.create_table(
        "consent_sessions", _id(), _org(),
        sa.Column("agent_id", U, nullable=False), sa.Column("credential_id", U, sa.ForeignKey("credentials.id"), nullable=False),
        sa.Column("service_id", U, nullable=False), sa.Column("scope", J, nullable=False),
        sa.Column("scope_hash", sa.String(), nullable=False), sa.Column("requested_ttl_seconds", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("external_user_id", U, nullable=True), sa.Column("code_hash", sa.String(), nullable=True),
        sa.Column("code_expires_at", sa.DateTime(timezone=True), nullable=True), _ts("created_at"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False), sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("organization_id", "id", name="uq_consent_sessions_org_id"),
        _fk("agent_id", "agents", "fk_consent_sessions_agent_org"), _fk("service_id", "services", "fk_consent_sessions_service_org"),
        _fk("external_user_id", "external_users", "fk_consent_sessions_user_org"),
        sa.CheckConstraint("status in ('pending','approved','rejected','exchanged')", name="ck_consent_sessions_status"),
        sa.CheckConstraint("status in ('pending','rejected') or external_user_id is not null", name="ck_consent_sessions_user"),
        sa.CheckConstraint("code_hash is null or length(code_hash) = 64", name="ck_consent_sessions_code_hash"),
        sa.CheckConstraint("length(scope_hash) = 64", name="ck_consent_sessions_scope_hash"),
        sa.CheckConstraint("expires_at > created_at", name="ck_consent_sessions_expiry"),
    )
    op.create_table(
        "customer_sessions", _id(), _org(),
        sa.Column("external_user_id", U, nullable=False), sa.Column("consent_session_id", U, nullable=True),
        sa.Column("token_hash", sa.String(), nullable=False), _ts("created_at"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False), sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_customer_sessions_token_hash"),
        _fk("external_user_id", "external_users", "fk_customer_sessions_user_org"),
        _fk("consent_session_id", "consent_sessions", "fk_customer_sessions_consent_org"),
        sa.CheckConstraint("length(token_hash) = 64", name="ck_customer_sessions_hash"),
        sa.CheckConstraint("expires_at > created_at", name="ck_customer_sessions_expiry"),
    )
    op.create_table(
        "delegations", _id(), _org(),
        sa.Column("agent_id", U, nullable=False), sa.Column("service_id", U, nullable=False),
        sa.Column("external_user_id", U, nullable=False), sa.Column("consent_session_id", U, nullable=False),
        sa.Column("operations", J, nullable=False), sa.Column("resource_constraints", J, nullable=False),
        sa.Column("budget_cents", sa.Integer(), nullable=True),
        sa.Column("budget_used_cents", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_amount_cents", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default=sa.text("'active'")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False), _ts("created_at"),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True), sa.Column("revoked_by", sa.String(), nullable=True),
        sa.UniqueConstraint("organization_id", "id", name="uq_delegations_org_id"),
        sa.UniqueConstraint("consent_session_id", name="uq_delegations_consent"),
        _fk("agent_id", "agents", "fk_delegations_agent_org"), _fk("service_id", "services", "fk_delegations_service_org"),
        _fk("external_user_id", "external_users", "fk_delegations_user_org"),
        _fk("consent_session_id", "consent_sessions", "fk_delegations_consent_org"),
        sa.CheckConstraint("status in ('active','revoked')", name="ck_delegations_status"),
        sa.CheckConstraint("status = 'active' or revoked_at is not null", name="ck_delegations_revoked_at"),
        sa.CheckConstraint(LIMITS, name="ck_delegations_budget"),
        sa.CheckConstraint("max_amount_cents is null or max_amount_cents > 0", name="ck_delegations_max_amount"),
        sa.CheckConstraint("expires_at > created_at", name="ck_delegations_expiry"),
    )
    op.create_index("ix_delegations_org_created", "delegations", ["organization_id", "created_at"])
    op.create_table(
        "task_grants", _id(), _org(),
        sa.Column("agent_id", U, nullable=False), sa.Column("delegation_id", U, nullable=False), sa.Column("service_id", U, nullable=False),
        sa.Column("operations", J, nullable=False), sa.Column("resource_constraints", J, nullable=False),
        sa.Column("budget_cents", sa.Integer(), nullable=True),
        sa.Column("budget_used_cents", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_amount_cents", sa.Integer(), nullable=True),
        sa.Column("max_budget_operations", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("budget_operations_used", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("status", sa.String(), nullable=False, server_default=sa.text("'active'")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False), _ts("created_at"),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True), sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("organization_id", "id", name="uq_task_grants_org_id"),
        _fk("agent_id", "agents", "fk_task_grants_agent_org"), _fk("delegation_id", "delegations", "fk_task_grants_delegation_org"),
        _fk("service_id", "services", "fk_task_grants_service_org"),
        sa.CheckConstraint("status in ('active','completed','revoked')", name="ck_task_grants_status"),
        sa.CheckConstraint(LIMITS, name="ck_task_grants_budget"),
        sa.CheckConstraint("max_amount_cents is null or max_amount_cents > 0", name="ck_task_grants_max_amount"),
        sa.CheckConstraint("budget_operations_used >= 0 and budget_operations_used <= max_budget_operations", name="ck_task_grants_operations"),
        sa.CheckConstraint("expires_at > created_at", name="ck_task_grants_expiry"),
    )
    op.create_index("ix_task_grants_delegation", "task_grants", ["delegation_id"])
    op.create_table(
        "endpoint_controls", _id(), _org(),
        sa.Column("endpoint_id", U, nullable=False),
        sa.Column("requires_task", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("budget_field", sa.String(), nullable=True),
        sa.Column("no_effect_statuses", J, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.UniqueConstraint("endpoint_id", name="uq_endpoint_controls_endpoint"),
        _fk("endpoint_id", "endpoints", "fk_endpoint_controls_endpoint_org"),
        sa.CheckConstraint("budget_field is null or budget_field ~ '^[a-z][a-z0-9_]{0,31}$'", name="ck_endpoint_controls_field"),
    )
    op.create_table(
        "budget_reservations", _id(), _org(),
        sa.Column("api_request_id", U, sa.ForeignKey("api_requests.id"), nullable=False),
        sa.Column("delegation_id", U, nullable=False), sa.Column("task_grant_id", U, nullable=True),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("idempotency_scope", sa.String(), nullable=False), sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default=sa.text("'reserved'")), _ts("created_at"),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("idempotency_scope", name="uq_budget_reservations_scope"),
        sa.UniqueConstraint("api_request_id", name="uq_budget_reservations_request"),
        _fk("delegation_id", "delegations", "fk_budget_reservations_delegation_org"),
        _fk("task_grant_id", "task_grants", "fk_budget_reservations_task_org"),
        sa.CheckConstraint("amount_cents > 0", name="ck_budget_reservations_amount"),
        sa.CheckConstraint("status in ('reserved','consumed','released','unknown')", name="ck_budget_reservations_status"),
        sa.CheckConstraint("length(idempotency_scope) = 64 and length(request_hash) = 64", name="ck_budget_reservations_hashes"),
    )

    # Credential purposes. Existing credentials keep their behavior: independent agents' credentials stay
    # business credentials; delegated agents' credentials become bootstrap credentials (no business access).
    op.add_column("credentials", sa.Column("purpose", sa.String(), nullable=True))
    op.add_column("credentials", sa.Column("delegation_id", U, nullable=True))
    op.add_column("credentials", sa.Column("task_grant_id", U, nullable=True))
    op.execute("""
        UPDATE credentials c SET purpose = CASE a.agent_type WHEN 'independent' THEN 'independent' ELSE 'bootstrap' END
        FROM agents a WHERE a.id = c.agent_id AND a.organization_id = c.organization_id
    """)
    op.alter_column("credentials", "purpose", nullable=False)
    op.create_check_constraint("ck_credentials_purpose", "credentials", "purpose in ('independent','bootstrap','delegated','task')")
    op.create_check_constraint(
        "ck_credentials_binding", "credentials",
        "(purpose in ('independent','bootstrap') and delegation_id is null and task_grant_id is null)"
        " or (purpose = 'delegated' and delegation_id is not null and task_grant_id is null)"
        " or (purpose = 'task' and delegation_id is not null and task_grant_id is not null)")
    op.create_foreign_key("fk_credentials_delegation_org", "credentials", "delegations",
                          ["organization_id", "delegation_id"], ["organization_id", "id"])
    op.create_foreign_key("fk_credentials_task_org", "credentials", "task_grants",
                          ["organization_id", "task_grant_id"], ["organization_id", "id"])

    op.add_column("api_requests", sa.Column("delegation_id", U, nullable=True))
    op.add_column("api_requests", sa.Column("task_grant_id", U, nullable=True))
    op.create_foreign_key("fk_api_requests_delegation_org", "api_requests", "delegations",
                          ["organization_id", "delegation_id"], ["organization_id", "id"])
    op.create_foreign_key("fk_api_requests_task_org", "api_requests", "task_grants",
                          ["organization_id", "task_grant_id"], ["organization_id", "id"])


def downgrade() -> None:
    op.drop_constraint("fk_api_requests_task_org", "api_requests", type_="foreignkey")
    op.drop_constraint("fk_api_requests_delegation_org", "api_requests", type_="foreignkey")
    op.drop_column("api_requests", "task_grant_id")
    op.drop_column("api_requests", "delegation_id")
    op.drop_table("budget_reservations")
    op.drop_constraint("fk_credentials_task_org", "credentials", type_="foreignkey")
    op.drop_constraint("fk_credentials_delegation_org", "credentials", type_="foreignkey")
    op.drop_constraint("ck_credentials_binding", "credentials", type_="check")
    op.drop_constraint("ck_credentials_purpose", "credentials", type_="check")
    # Delegated and task credentials cannot exist without their parents. Downgrading discards them and the
    # gateway request records made with them (a destructive, development-only operation).
    op.execute("DELETE FROM api_requests WHERE credential_id IN (SELECT id FROM credentials WHERE purpose IN ('delegated', 'task'))")
    op.execute("DELETE FROM credentials WHERE purpose IN ('delegated', 'task')")
    op.drop_column("credentials", "task_grant_id")
    op.drop_column("credentials", "delegation_id")
    op.drop_column("credentials", "purpose")
    op.drop_table("endpoint_controls")
    op.drop_table("task_grants")
    op.drop_table("delegations")
    op.drop_table("customer_sessions")
    op.drop_table("consent_sessions")
    op.drop_table("used_assertions")
    op.drop_table("external_users")
    op.drop_constraint("uq_endpoints_org_id", "endpoints", type_="unique")
    op.execute("UPDATE audit_events SET actor_type = 'anonymous' WHERE actor_type = 'customer'")
    op.drop_constraint("ck_audit_actor_type", "audit_events", type_="check")
    op.create_check_constraint("ck_audit_actor_type", "audit_events", "actor_type in ('admin','agent','system','anonymous')")
