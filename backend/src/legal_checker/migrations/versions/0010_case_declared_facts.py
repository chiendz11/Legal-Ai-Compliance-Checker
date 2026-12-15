"""Facts the uploader declares about the deal, kept apart from what the contract says."""

from alembic import op

revision = "0010_case_declared_facts"
down_revision = "0009_b2b2c_portal_and_google_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE runtime.ca_danh_gia
        ADD COLUMN declared_facts JSONB NOT NULL DEFAULT '{}'::jsonb
            CHECK (jsonb_typeof(declared_facts) = 'object')
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE runtime.ca_danh_gia DROP COLUMN declared_facts")
