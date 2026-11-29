"""dashboard: authorization trace, request origin, audit lookup indexes
Revision ID: 0009
Revises: 0008
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None
def upgrade() -> None:
    op.add_column("api_requests", sa.Column("trace", postgresql.JSONB(), nullable=True))
    op.create_check_constraint("ck_api_requests_trace", "api_requests", "trace is null or jsonb_typeof(trace) = 'object'")
    op.add_column("api_requests", sa.Column("origin", sa.String(), nullable=False, server_default=sa.text("'agent'")))
    op.create_check_constraint("ck_api_requests_origin", "api_requests", "origin in ('agent','approval_execution')")
    # Existing approval executions are not agent submissions.
    op.execute("update api_requests set origin = 'approval_execution' "
               "where id in (select execution_request_id from approvals where execution_request_id is not null)")
    op.create_index("ix_audit_events_org_request", "audit_events", ["organization_id", "request_id"])
    op.create_index("ix_audit_events_org_target", "audit_events", ["organization_id", "target_id"])
def downgrade() -> None:
    op.drop_index("ix_audit_events_org_target", table_name="audit_events")
    op.drop_index("ix_audit_events_org_request", table_name="audit_events")
    op.drop_constraint("ck_api_requests_origin", "api_requests", type_="check")
    op.drop_column("api_requests", "origin")
    op.drop_constraint("ck_api_requests_trace", "api_requests", type_="check")
    op.drop_column("api_requests", "trace")
