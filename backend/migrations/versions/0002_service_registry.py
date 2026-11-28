"""service registry: services and endpoints

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.func.now()


def upgrade() -> None:
    op.create_table(
        "services",
        sa.Column("id", UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("organization_id", UUID, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.Column("upstream_base_url", sa.String(), nullable=False),
        sa.Column("auth_config", postgresql.JSONB(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("timeout_ms", sa.Integer(), nullable=False, server_default=sa.text("5000")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("organization_id", "slug", name="uq_services_org_slug"),
        sa.UniqueConstraint("organization_id", "id", name="uq_services_org_id"),
        sa.CheckConstraint("slug ~ '^[a-z][a-z0-9-]{1,62}$'", name="ck_services_slug"),
        sa.CheckConstraint("length(name) between 1 and 100", name="ck_services_name"),
        sa.CheckConstraint("timeout_ms between 100 and 10000", name="ck_services_timeout"),
    )
    op.create_table(
        "endpoints",
        sa.Column("id", UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("organization_id", UUID, nullable=False),
        sa.Column("service_id", UUID, nullable=False),
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("method", sa.String(), nullable=False),
        sa.Column("path_template", sa.String(), nullable=False),
        sa.Column("route_signature", sa.String(), nullable=False),
        sa.Column("resource_context", postgresql.JSONB(), nullable=True),
        sa.Column("request_schema", postgresql.JSONB(), nullable=True),
        sa.Column("risk_level", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.ForeignKeyConstraint(
            ["organization_id", "service_id"], ["services.organization_id", "services.id"],
            name="fk_endpoints_service_org",
        ),
        sa.UniqueConstraint("service_id", "operation_id", name="uq_endpoints_service_operation"),
        sa.UniqueConstraint("service_id", "route_signature", name="uq_endpoints_service_route"),
        sa.CheckConstraint(
            r"operation_id ~ '^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$'", name="ck_endpoints_operation_id"
        ),
        sa.CheckConstraint("method in ('GET','POST','PUT','PATCH','DELETE')", name="ck_endpoints_method"),
        sa.CheckConstraint("risk_level in ('low','medium','high')", name="ck_endpoints_risk_level"),
    )


def downgrade() -> None:
    op.drop_table("endpoints")
    op.drop_table("services")
