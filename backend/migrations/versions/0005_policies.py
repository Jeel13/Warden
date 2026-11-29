"""policies and audit event details

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "policies",
        sa.Column("id", UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("organization_id", UUID, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("service_id", UUID, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("target", postgresql.JSONB(), nullable=False),
        sa.Column("rules", postgresql.JSONB(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("organization_id", "id", name="uq_policies_org_id"),
        sa.UniqueConstraint("organization_id", "service_id", "name", name="uq_policies_org_service_name"),
        sa.ForeignKeyConstraint(["organization_id", "service_id"], ["services.organization_id", "services.id"],
                                name="fk_policies_service_org"),
        sa.ForeignKeyConstraint(["organization_id", "created_by"], ["administrators.organization_id", "administrators.id"],
                                name="fk_policies_creator_org"),
        sa.CheckConstraint("length(name) between 1 and 100", name="ck_policies_name"),
        sa.CheckConstraint("description is null or length(description) <= 500", name="ck_policies_description"),
        sa.CheckConstraint("version >= 1", name="ck_policies_version"),
    )
    op.create_index("ix_policies_org_service", "policies", ["organization_id", "service_id"])
    op.add_column("audit_events", sa.Column("details", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("audit_events", "details")
    op.drop_table("policies")
