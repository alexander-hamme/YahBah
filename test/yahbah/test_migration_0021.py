"""Migration 0021 (users) up, down and up again on its own disposable database, seeded at 0020 with a
posting, a run in review, a scheduled job, its submission claim and two profiles: every row ends up the
bootstrap user's, the claim key and the active-run index become per user, and the downgrade restores the
single-user schema."""
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from harness import db as dbh
from harness.env import REPO

pytestmark = pytest.mark.db

NOW = datetime.now(timezone.utc)
USER_TABLES = ("application_run", "scheduled_job", "applicant_profile", "submission_claim")


def alembic(database, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL": dbh._checked(database.url).render_as_string(hide_password=False)}
    proc = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=REPO, env=env, capture_output=True,
                          text=True, timeout=180)
    assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}"


def q(database, sql: str, **params) -> list[dict]:
    return dbh.execute(database, sql, params)


def columns(database, table: str) -> set[str]:
    return {r["column_name"] for r in q(database, "SELECT column_name FROM information_schema.columns "
                                                  "WHERE table_name = %(t)s", t=table)}


def primary_key(database, table: str) -> str:
    return q(database, "SELECT pg_get_constraintdef(oid) AS def FROM pg_constraint "
                       "WHERE conrelid = %(t)s::regclass AND contype = 'p'", t=table)[0]["def"]


def index_def(database, name: str) -> str:
    return q(database, "SELECT indexdef FROM pg_indexes WHERE indexname = %(n)s", n=name)[0]["indexdef"]


def profile(database, name: str, created: datetime) -> uuid.UUID:
    profile_id = uuid.uuid4()
    q(database, "INSERT INTO applicant_profile (id, full_name, email, phone, location, resume_path, created_at, "
                "updated_at) VALUES (%(id)s, %(name)s, 'jane@example.test', '+1 555 0100', 'Boston, MA', "
                "'/nonexistent/resume.pdf', %(at)s, %(at)s)", id=profile_id, name=name, at=created)
    return profile_id


@pytest.fixture(scope="module")
def database():
    try:
        database = dbh.create_database_at("0020")
    except dbh.PostgresUnavailable as exc:
        pytest.skip(f"Postgres unreachable ({exc})")
    yield database
    dbh.drop_database(database)


@pytest.fixture(scope="module")
def seeded(database) -> dict:
    posting = uuid.uuid4()
    q(database, "INSERT INTO job_posting (id, url, ats_type, created_at) VALUES (%(id)s, %(url)s, 'generic', %(at)s)",
      id=posting, url="https://jobs.harness.example/acme/users", at=NOW)
    run = uuid.uuid4()
    q(database, "INSERT INTO application_run (id, job_posting_id, job_url, status, submission_mode, review_round, "
                "created_at, updated_at) VALUES (%(id)s, %(posting)s, 'https://jobs.harness.example/acme/users', "
                "'AWAITING_REVIEW', 'review', 1, %(at)s, %(at)s)", id=run, posting=posting, at=NOW)
    q(database, "INSERT INTO submission_claim (posting_key, run_id, claimed_at) VALUES (%(key)s, %(run)s, %(at)s)",
      key=str(posting), run=run, at=NOW)
    q(database, "INSERT INTO scheduled_job (job_url, source, gmail_message_id, promote_after) "
                "VALUES ('https://jobs.harness.example/acme/queued', 'other', 'm1', %(at)s)", at=NOW)
    kept = profile(database, "Jane Q Doe", NOW - timedelta(days=2))
    profile(database, "Second Row", NOW - timedelta(days=1))
    alembic(database, "upgrade", "0021")
    return {"posting": posting, "run": run, "profile": kept}


def test_one_bootstrap_user_named_after_the_earliest_profile(database, seeded) -> None:
    [user] = q(database, "SELECT slug, name, alert_emails FROM app_user")
    assert user == {"slug": "default", "name": "Jane Q Doe", "alert_emails": []}


def test_every_row_belongs_to_the_bootstrap_user_and_one_profile_is_kept(database, seeded) -> None:
    [user] = q(database, "SELECT id FROM app_user")
    for table in USER_TABLES:
        owners = q(database, f"SELECT DISTINCT user_id FROM {table}")
        assert owners == [{"user_id": user["id"]}], table
        assert q(database, "SELECT is_nullable FROM information_schema.columns "
                           "WHERE table_name = %(t)s AND column_name = 'user_id'", t=table) == [{"is_nullable": "NO"}]
    assert q(database, "SELECT id FROM applicant_profile") == [{"id": seeded["profile"]}]


def test_claims_and_active_runs_are_keyed_per_user(database, seeded) -> None:
    assert primary_key(database, "submission_claim") == "PRIMARY KEY (user_id, posting_key)"
    index = index_def(database, "uq_application_run_active_posting")
    assert "(user_id, job_posting_id)" in index and "AWAITING_REVIEW" in index
    assert "(user_id)" in index_def(database, "uq_applicant_profile_user")

    # A second user may hold an active run and a claim for the same posting; the same user may not.
    other = uuid.uuid4()
    q(database, "INSERT INTO app_user (id, slug, name, created_at, updated_at) "
                "VALUES (%(id)s, 'bob', 'Bob', %(at)s, %(at)s)", id=other, at=NOW)
    run = uuid.uuid4()
    q(database, "INSERT INTO application_run (id, job_posting_id, user_id, job_url, status, created_at, updated_at) "
                "VALUES (%(id)s, %(posting)s, %(user)s, 'u', 'PENDING', %(at)s, %(at)s)",
      id=run, posting=seeded["posting"], user=other, at=NOW)
    q(database, "INSERT INTO submission_claim (user_id, posting_key, run_id, claimed_at) "
                "VALUES (%(user)s, %(key)s, %(run)s, %(at)s)", user=other, key=str(seeded["posting"]), run=run, at=NOW)
    [default] = q(database, "SELECT id FROM app_user WHERE slug = 'default'")
    with pytest.raises(psycopg.errors.UniqueViolation):
        q(database, "INSERT INTO application_run (id, job_posting_id, user_id, job_url, status, created_at, "
                    "updated_at) VALUES (%(id)s, %(posting)s, %(user)s, 'u', 'RUNNING', %(at)s, %(at)s)",
          id=uuid.uuid4(), posting=seeded["posting"], user=default["id"], at=NOW)
    # (undo, so the downgrade below has one active run per posting)
    q(database, "DELETE FROM submission_claim WHERE user_id = %(u)s", u=other)
    q(database, "DELETE FROM application_run WHERE id = %(id)s", id=run)
    q(database, "DELETE FROM app_user WHERE id = %(id)s", id=other)


def test_downgrade_restores_the_single_user_schema_and_upgrade_runs_again(database, seeded) -> None:
    alembic(database, "downgrade", "0020")
    assert q(database, "SELECT to_regclass('public.app_user') AS t") == [{"t": None}]
    for table in USER_TABLES:
        assert "user_id" not in columns(database, table), table
    assert primary_key(database, "submission_claim") == "PRIMARY KEY (posting_key)"
    assert "(job_posting_id)" in index_def(database, "uq_application_run_active_posting")
    assert q(database, "SELECT posting_key, run_id FROM submission_claim") == [
        {"posting_key": str(seeded["posting"]), "run_id": seeded["run"]}]
    assert q(database, "SELECT status FROM application_run WHERE id = %(id)s", id=seeded["run"]) == [
        {"status": "AWAITING_REVIEW"}]

    alembic(database, "upgrade", "head")
    [user] = q(database, "SELECT id, slug FROM app_user")
    assert user["slug"] == "default"
    assert q(database, "SELECT DISTINCT user_id FROM application_run") == [{"user_id": user["id"]}]
    assert primary_key(database, "submission_claim") == "PRIMARY KEY (user_id, posting_key)"
