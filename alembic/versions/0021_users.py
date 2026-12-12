"""users: app_user, and every run, scheduled job, profile and submission claim belongs to one

Creates app_user with one bootstrap user, slug 'default', named after the earliest applicant_profile
(else 'Default'), and gives application_run, scheduled_job, applicant_profile and submission_claim a
NOT NULL user_id backfilled to it. A user has at most one profile: if there were several rows, the
earliest is kept and the rest deleted (runs only ever read the first). The submission claim key
becomes (user_id, posting_key) and the one-active-run index (user_id, job_posting_id): two users may
apply to the same posting (docs/wiki/contracts/run-lifecycle.md §6, §7).

Downgrade merges every user back into one applicant: the earliest profile row and, per posting, the
earliest claim are kept, the others deleted. It fails (and changes nothing) while two users each have
an active run for the same posting, since the single-column active-run index can't hold both.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-03
"""
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

ACTIVE = "('PENDING', 'RUNNING', 'AWAITING_REVIEW')"
USER_TABLES = ("application_run", "scheduled_job", "applicant_profile", "submission_claim")


def upgrade() -> None:
    op.create_table(
        "app_user",
        sa.Column("id", PG_UUID(as_uuid=True), primary_key=True),
        sa.Column("slug", sa.String, nullable=False),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("alert_emails", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("slug", name="app_user_slug_key"),
    )
    bind = op.get_bind()
    name = bind.execute(sa.text(
        "SELECT full_name FROM applicant_profile ORDER BY created_at NULLS LAST, id LIMIT 1")).scalar()
    bootstrap = uuid.uuid4()
    bind.execute(sa.text("INSERT INTO app_user (id, slug, name, created_at, updated_at) "
                         "VALUES (:id, 'default', :name, now(), now())"),
                 {"id": bootstrap, "name": (name or "").strip() or "Default"})

    for table in USER_TABLES:
        op.add_column(table, sa.Column("user_id", PG_UUID(as_uuid=True)))
        bind.execute(sa.text(f"UPDATE {table} SET user_id = :id"), {"id": bootstrap})
    op.execute("DELETE FROM applicant_profile WHERE id <> "
               "(SELECT id FROM applicant_profile ORDER BY created_at NULLS LAST, id LIMIT 1)")
    for table in USER_TABLES:
        op.alter_column(table, "user_id", nullable=False)
        op.create_foreign_key(f"{table}_user_id_fkey", table, "app_user", ["user_id"], ["id"])
    op.create_index("uq_applicant_profile_user", "applicant_profile", ["user_id"], unique=True)

    op.drop_constraint("submission_claim_pkey", "submission_claim", type_="primary")
    op.create_primary_key("submission_claim_pkey", "submission_claim", ["user_id", "posting_key"])

    op.drop_index("uq_application_run_active_posting", table_name="application_run")
    op.create_index("uq_application_run_active_posting", "application_run", ["user_id", "job_posting_id"],
                    unique=True, postgresql_where=sa.text(f"status IN {ACTIVE}"))


def downgrade() -> None:
    op.drop_index("uq_application_run_active_posting", table_name="application_run")
    op.create_index("uq_application_run_active_posting", "application_run", ["job_posting_id"], unique=True,
                    postgresql_where=sa.text(f"status IN {ACTIVE}"))

    op.drop_constraint("submission_claim_pkey", "submission_claim", type_="primary")
    op.execute("DELETE FROM submission_claim c USING submission_claim e "
               "WHERE c.posting_key = e.posting_key AND (c.claimed_at, c.user_id) > (e.claimed_at, e.user_id)")
    op.create_primary_key("submission_claim_pkey", "submission_claim", ["posting_key"])

    op.drop_index("uq_applicant_profile_user", table_name="applicant_profile")
    op.execute("DELETE FROM applicant_profile WHERE id <> "
               "(SELECT id FROM applicant_profile ORDER BY created_at NULLS LAST, id LIMIT 1)")

    for table in USER_TABLES:
        op.drop_column(table, "user_id")  # (drops its foreign key)
    op.drop_table("app_user")
