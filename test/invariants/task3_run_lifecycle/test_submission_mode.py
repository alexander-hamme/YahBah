"""submission_mode fails closed and is snapshotted per run (contract §3, §4), from the run's user's own
settings. A run created the way POST /jobs creates one (yahbah.jobs.submit_job_for_application), with a
FakeTemporal."""
import pytest

from harness.api import FakeTemporal
from harness.contract import call_with_supported


async def _create_run(db, user_id=None):
    from yahbah.jobs import submit_job_for_application

    user_id = user_id or await db.default_user_id()
    await db.seed_profile(user_id=user_id)
    temporal = FakeTemporal()
    run_id = await call_with_supported(submit_job_for_application, "https://jobs.harness.example/acme/mode-1",
                                       temporal, user_id=user_id, origin="manual")
    return await db.run(run_id), temporal.started[0]["arg"]


@pytest.mark.parametrize("setting", [None, "yolo", "auto_reviewed"], ids=["missing", "invalid", "batch2_value"])
async def test_a_missing_or_invalid_submission_mode_creates_review_runs(db, runtime_settings, setting) -> None:
    if setting is None:
        runtime_settings.unset("submission_mode")
    else:
        runtime_settings.set(submission_mode=setting)
    row, workflow_input = await _create_run(db)
    assert row.get("submission_mode") == "review"
    assert getattr(workflow_input, "submission_mode", None) == "review"


async def test_mode_origin_and_review_window_are_snapshotted_at_creation(db, runtime_settings) -> None:
    runtime_settings.set(submission_mode="testing", review_window_hours=1.5)
    row, workflow_input = await _create_run(db)
    runtime_settings.set(submission_mode="review", review_window_hours=48)  # later changes affect new runs only
    assert (row.get("submission_mode"), row.get("origin")) == ("testing", "manual")
    assert (getattr(workflow_input, "submission_mode", None), getattr(workflow_input, "review_window_hours", None)) == (
        "testing", 1.5)
    assert (await db.run(row["id"])).get("submission_mode") == "testing"


async def test_a_new_user_starts_in_review_whatever_another_user_or_the_global_file_says(db, runtime_settings) -> None:
    runtime_settings.set(submission_mode="testing")  # the default user's own setting
    runtime_settings.path.write_text("submission_mode: testing\n")  # a stale global copy: ignored
    bob = await db.seed_user("bob", "Bob")
    row, workflow_input = await _create_run(db, bob)
    assert (row["user_id"], row.get("submission_mode")) == (bob, "review")
    assert getattr(workflow_input, "submission_mode", None) == "review"
