"""Lawyer-verified transition facts on cases and structured client intake on review requests."""

from alembic import op

revision = "0011_triage_and_intake"
down_revision = "0010_case_declared_facts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE runtime.ca_danh_gia
        ADD COLUMN IF NOT EXISTS verified_transitions JSONB NOT NULL DEFAULT '{}'::jsonb
            CHECK (jsonb_typeof(verified_transitions) = 'object')
    """)
    op.execute("""
        ALTER TABLE runtime.review_requests
        ADD COLUMN IF NOT EXISTS client_intake JSONB NOT NULL DEFAULT '{}'::jsonb
            CHECK (jsonb_typeof(client_intake) = 'object')
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE runtime.review_requests DROP COLUMN IF EXISTS client_intake")
    op.execute("ALTER TABLE runtime.ca_danh_gia DROP COLUMN IF EXISTS verified_transitions")
