"""generate_email_alias(): one alias per run of a job, never one a run already holds."""
import pytest

from yahbah.credentials import generate_email_alias

pytestmark = pytest.mark.db

URL = "https://job-boards.greenhouse.io/acme/jobs/8214706"


async def seed_alias(db, email: str) -> None:
    await db.seed_run(status="FAILED", account_email=email)


async def test_each_run_of_a_job_gets_a_longer_prefix(db) -> None:
    first = await generate_email_alias("jane@example.test", URL)
    tag = first.split("+job-")[1].split("@")[0]
    assert len(tag) == 4
    await seed_alias(db, first)
    second = await generate_email_alias("jane@example.test", URL)
    assert second.startswith(f"jane+job-{tag}") and second != first


async def test_a_sixth_run_never_reuses_the_full_prefix_and_a_duplicate_does_not_break_the_seventh(db) -> None:
    taken = []
    for _ in range(5):
        alias = await generate_email_alias("jane@example.test", URL)
        assert alias not in taken
        taken.append(alias)
        await seed_alias(db, alias)
    full = taken[-1]
    assert len(full.split("+job-")[1].split("@")[0]) == 8

    sixth = await generate_email_alias("jane@example.test", URL)
    assert sixth not in taken and sixth.startswith(full.split("@")[0])

    # The old fallback handed the 8-char alias out twice; such rows exist in real databases.
    await seed_alias(db, full)
    seventh = await generate_email_alias("jane@example.test", URL)
    assert seventh not in taken
