"""B2B2C portal: Google sign-in accounts, client review requests and in-app notifications.

Client contracts stay private (PRIVATE_DRAFT) until the client sends a review request with
explicit consent; notifications record in-app messages and the e-mail delivery state.
"""

from alembic import op

revision = "0009_b2b2c_portal_and_google_auth"
down_revision = "0008_assessment_review_scope"
branch_labels = None
depends_on = None


def _widen_version_column() -> None:
    """This revision ID is 33 characters; Alembic's default version column holds 32. Widen it
    before Alembic records the new revision (same transaction). Kept wide on downgrade: the
    column still holds this ID while the downgrade runs, and a wider column is harmless."""
    context = op.get_context()
    table = context.version_table
    schema = context.version_table_schema
    qualified = f'"{schema}"."{table}"' if schema else f'"{table}"'
    op.execute(f"ALTER TABLE {qualified} ALTER COLUMN version_num TYPE VARCHAR(64)")


def upgrade() -> None:
    _widen_version_column()
    op.execute("""
        ALTER TABLE runtime.app_users
        ALTER COLUMN password_hash DROP NOT NULL,
        ADD COLUMN email TEXT,
        ADD COLUMN auth_provider TEXT NOT NULL DEFAULT 'local'
            CHECK (auth_provider IN ('local', 'google')),
        ADD COLUMN google_sub TEXT,
        ADD COLUMN avatar_url TEXT,
        ADD CONSTRAINT ck_app_users_password_or_google
            CHECK (auth_provider = 'google' OR password_hash IS NOT NULL)
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_app_users_email ON runtime.app_users (LOWER(email))
        WHERE email IS NOT NULL
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_app_users_google_sub ON runtime.app_users (google_sub)
        WHERE google_sub IS NOT NULL
    """)
    op.execute("""
        CREATE TABLE runtime.review_requests (
            request_id TEXT PRIMARY KEY,
            ca_id TEXT NOT NULL REFERENCES runtime.ca_danh_gia (ca_id) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL,
            requested_by TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK (status IN ('SUBMITTED', 'IN_REVIEW', 'DECLINED', 'COMPLETED')),
            client_note TEXT NOT NULL DEFAULT '',
            consent_shared BOOLEAN NOT NULL CHECK (consent_shared = TRUE),
            assigned_reviewer_id TEXT,
            conflict_check_note TEXT,
            conflict_checked_by TEXT,
            conflict_checked_at TIMESTAMPTZ,
            lawyer_summary_note TEXT,
            published_bao_cao_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("""
        CREATE INDEX ix_review_requests_queue
        ON runtime.review_requests (tenant_id, status, created_at DESC)
    """)
    op.execute("""
        CREATE INDEX ix_review_requests_case ON runtime.review_requests (ca_id, created_at DESC)
    """)
    op.execute("""
        CREATE INDEX ix_review_requests_requester
        ON runtime.review_requests (requested_by, created_at DESC)
    """)
    # One open request per case: a client cannot queue the same contract twice.
    op.execute("""
        CREATE UNIQUE INDEX uq_review_requests_open_case ON runtime.review_requests (ca_id)
        WHERE status IN ('SUBMITTED', 'IN_REVIEW')
    """)
    op.execute("""
        CREATE TABLE runtime.notifications (
            notification_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL,
            ca_id TEXT,
            bao_cao_id TEXT,
            request_id TEXT REFERENCES runtime.review_requests (request_id) ON DELETE SET NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'NEW_REVIEW_REQUEST', 'REVIEW_ACCEPTED', 'REVIEW_DECLINED', 'REPORT_PUBLISHED')),
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            read_at TIMESTAMPTZ,
            email_status TEXT NOT NULL DEFAULT 'SKIPPED'
                CHECK (email_status IN ('PENDING', 'SENT', 'SKIPPED', 'FAILED')),
            email_error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("""
        CREATE INDEX ix_notifications_user
        ON runtime.notifications (user_id, read_at, created_at DESC)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE runtime.notifications")
    op.execute("DROP TABLE runtime.review_requests")
    op.execute("DROP INDEX runtime.uq_app_users_google_sub")
    op.execute("DROP INDEX runtime.uq_app_users_email")
    # Google-only accounts have no local password and cannot exist in the older schema.
    op.execute("DELETE FROM runtime.app_users WHERE password_hash IS NULL")
    op.execute("""
        ALTER TABLE runtime.app_users
        DROP CONSTRAINT ck_app_users_password_or_google,
        DROP COLUMN avatar_url,
        DROP COLUMN google_sub,
        DROP COLUMN auth_provider,
        DROP COLUMN email,
        ALTER COLUMN password_hash SET NOT NULL
    """)
