"""/users through the real app on the test database: create (with the user's config/users/<slug>/ starter
file), switch the active user, edit, delete, and the silo every other route keeps (another user's runs and
scheduled jobs are 404 and absent from lists; settings, profile and facts are the active user's). Synthetic
data only; users_dir and the settings files are the runtime_settings fixture's temp paths."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from harness.api import FakeTemporal, api_client
from yahbah.config import personal_path, user_settings_path

NOW = datetime.now(timezone.utc)
STARTER = ("# YahBah personal data for Bob Example: profile, facts and the cover-letter prompt.\n"
           "# Edit it on the Profile page or by hand. Never commit this file.\n"
           "facts: []\n")


def assert_error(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == code and detail["message"], detail
    return detail


async def create_bob(client, **body):
    resp = await client.post("/users", json={"name": "Bob Example", "alert_emails": ["Bob@Example.test"], **body})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def switch(client, user_id: str) -> dict:
    resp = await client.put("/users/active", json={"user_id": user_id})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ── create, list, edit ────────────────────────────────────────────────────────

async def test_create_writes_the_starter_file_and_lists_the_user(db, runtime_settings) -> None:
    async with api_client() as client:
        bob = await create_bob(client, alert_emails=["Bob@Example.test", "bob@example.test", " bob+x@example.test "])
        listed = (await client.get("/users")).json()
    assert (bob["slug"], bob["name"], bob["alert_emails"]) == (
        "bob-example", "Bob Example", ["bob@example.test", "bob+x@example.test"])
    assert set(bob) == {"id", "slug", "name", "alert_emails", "created_at"}
    assert personal_path("bob-example").read_text() == STARTER
    default = await db.default_user_id()
    assert [u["slug"] for u in listed["users"]] == ["default", "bob-example"]
    assert listed["active_user_id"] == str(default)  # creating doesn't switch


async def test_an_existing_personal_yaml_is_kept(db, runtime_settings) -> None:
    path = personal_path("bob-example")
    path.parent.mkdir(parents=True)
    path.write_text("facts: []\nprofile: {full_name: Bob}\n")
    async with api_client() as client:
        await create_bob(client)
    assert path.read_text() == "facts: []\nprofile: {full_name: Bob}\n"


async def test_create_refuses_a_taken_slug_and_invalid_bodies(db, runtime_settings) -> None:
    async with api_client() as client:
        await create_bob(client)
        assert_error(await client.post("/users", json={"name": "Bob  Example!"}), 409, "user_exists")  # same slug
        assert_error(await client.post("/users", json={"name": "   "}), 422, "invalid_user")
        assert_error(await client.post("/users", json={"name": "x" * 81}), 422, "invalid_user")
        assert_error(await client.post("/users", json={"name": "!!!"}), 422, "invalid_user")  # empty slug
        assert_error(await client.post("/users", json={"name": "Al", "slug": "Al_1"}), 422, "invalid_user")
        assert_error(await client.post("/users", json={"name": "Al", "alert_emails": ["not-an-address"]}), 422,
                     "invalid_user")
        assert_error(await client.post("/users", json={"name": "Al", "alert_emails": [f"a{i}@x.test" for i in range(11)]}),
                     422, "invalid_user")
    assert await db.fetchone("SELECT slug FROM app_user WHERE slug = 'al'") is None


async def test_a_user_can_be_renamed_and_given_other_emails(db, runtime_settings) -> None:
    async with api_client() as client:
        bob = await create_bob(client)
        resp = await client.put(f"/users/{bob['id']}", json={"name": "Robert", "alert_emails": ["R@x.test"]})
        assert resp.status_code == 200, resp.text
        assert (resp.json()["name"], resp.json()["alert_emails"], resp.json()["slug"]) == (
            "Robert", ["r@x.test"], "bob-example")
        assert_error(await client.put(f"/users/{bob['id']}", json={"alert_emails": ["nope"]}), 422, "invalid_user")
        assert_error(await client.put(f"/users/{uuid.uuid4()}", json={"name": "X"}), 404, "user_not_found")
        assert_error(await client.put("/users/not-a-uuid", json={"name": "X"}), 404, "user_not_found")


async def test_an_active_slug_without_a_row_is_no_active_user(db, runtime_settings) -> None:
    runtime_settings.set(active_user="ghost")
    async with api_client() as client:
        assert_error(await client.get("/users"), 409, "no_active_user")
        assert_error(await client.get("/applications"), 409, "no_active_user")


# ── switching ─────────────────────────────────────────────────────────────────

async def test_switching_changes_the_settings_every_route_reads(db, runtime_settings) -> None:
    async with api_client() as client:
        bob = await create_bob(client)
        assert_error(await client.put("/users/active", json={"user_id": str(uuid.uuid4())}), 404, "user_not_found")
        assert (await client.get("/settings")).json()["submission_mode"] == "testing"  # the default user's
        switched = await switch(client, bob["id"])
        assert switched["active_user_id"] == bob["id"]
        settings = (await client.get("/settings")).json()
        assert (settings["active_user"], settings["submission_mode"]) == ("bob-example", "review")  # fail closed
        resp = await client.put("/settings/submission_mode", json={"value": "testing"})
        assert resp.json()["submission_mode"] == "testing"
    assert yaml.safe_load(user_settings_path("bob-example").read_text()) == {"submission_mode": "testing"}
    assert yaml.safe_load(runtime_settings.path.read_text())["active_user"] == "bob-example"
    assert "submission_mode" not in yaml.safe_load(runtime_settings.path.read_text())


async def test_the_profile_and_facts_are_the_active_users(db, runtime_settings) -> None:
    async with api_client() as client:
        bob = await create_bob(client)
        assert (await client.get("/facts")).json()["facts"]  # the default user's synthetic facts
        await switch(client, bob["id"])
        assert (await client.get("/facts")).json() == {"facts": [], "placeholders": []}
        assert (await client.get("/profile")).json() == {"profile": None, "cover_letter_prompt": "",
                                                          "db_in_sync": False}


# ── the silo ──────────────────────────────────────────────────────────────────

async def test_another_users_runs_and_scheduled_jobs_are_not_found(db, runtime_settings) -> None:
    run_id = await db.seed_run(status="FAILED", failure_reason="form_not_found")
    job_id = (await db.insert("scheduled_job", id=uuid.uuid4(), job_url="https://jobs.harness.example/acme/q",
                              source="other", gmail_message_id="m", status="SCHEDULED", hold=False,
                              promote_after=NOW + timedelta(hours=1), created_at=NOW, updated_at=NOW))["id"]
    async with api_client(FakeTemporal()) as client:
        bob = await create_bob(client)
        assert (await client.get("/applications")).json()["total"] == 1
        await switch(client, bob["id"])
        assert (await client.get("/applications")).json()["total"] == 0
        assert (await client.get("/applications/stats")).json()["total"] == 0
        assert (await client.get("/scheduled")).json()["total"] == 0
        assert (await client.get("/scheduled/stats")).json()["total"] == 0
        for path in (f"/runs/{run_id}", f"/runs/{run_id}/steps", f"/runs/{run_id}/artifacts",
                     f"/runs/{run_id}/status-updates"):
            assert_error(await client.get(path), 404, "run_not_found")
        assert_error(await client.post(f"/runs/{run_id}/retry"), 404, "run_not_found")
        assert_error(await client.delete(f"/runs/{run_id}"), 404, "run_not_found")
        resp = await client.post("/runs/bulk-delete", json={"run_ids": [str(run_id)]})
        assert resp.json()["deleted"] == 0
        assert_error(await client.get(f"/scheduled/{job_id}"), 404, "scheduled_not_found")
        assert_error(await client.delete(f"/scheduled/{job_id}"), 404, "scheduled_not_found")

        await switch(client, str(await db.default_user_id()))
        assert (await client.get(f"/runs/{run_id}")).status_code == 200
        assert (await client.get(f"/scheduled/{job_id}")).status_code == 200
    assert (await db.run(run_id))["status"] == "FAILED"


async def test_a_user_without_a_profile_cannot_start_a_run(db, runtime_settings, monkeypatch) -> None:
    import yahbah.api.routes.jobs as jobs_route

    async def unchanged(url: str) -> str:
        return url

    monkeypatch.setattr(jobs_route, "normalize_job_url", unchanged)  # redirect-following fetch: offline here
    temporal = FakeTemporal()
    async with api_client(temporal) as client:
        bob = await create_bob(client)
        await switch(client, bob["id"])
        detail = assert_error(await client.post("/jobs", json={"job_url": "https://jobs.harness.example/acme/1"}),
                              409, "profile_missing")
    assert "Bob Example" in detail["message"]
    assert temporal.started == [] and await db.runs() == []


async def test_two_users_may_each_apply_to_the_same_posting(db, runtime_settings, monkeypatch) -> None:
    import yahbah.api.routes.jobs as jobs_route

    async def unchanged(url: str) -> str:
        return url

    monkeypatch.setattr(jobs_route, "normalize_job_url", unchanged)
    url = "https://jobs.harness.example/acme/shared"
    await db.seed_profile()
    temporal = FakeTemporal()
    async with api_client(temporal) as client:
        bob = await create_bob(client)
        await db.seed_profile(user_id=uuid.UUID(bob["id"]))
        assert (await client.post("/jobs", json={"job_url": url})).status_code == 201
        assert_error(await client.post("/jobs", json={"job_url": url}), 409, "run_in_flight")
        await switch(client, bob["id"])
        assert (await client.post("/jobs", json={"job_url": url})).status_code == 201
    runs = await db.runs()
    assert len({r["job_posting_id"] for r in runs}) == 1
    assert {r["user_id"] for r in runs} == {await db.default_user_id(), uuid.UUID(bob["id"])}


# ── delete ────────────────────────────────────────────────────────────────────

async def test_delete_refuses_the_active_user_and_a_user_with_data(db, runtime_settings) -> None:
    default = await db.default_user_id()
    await db.seed_run(status="FAILED")
    async with api_client() as client:
        bob = await create_bob(client)
        assert_error(await client.delete(f"/users/{default}"), 409, "user_active")
        await switch(client, bob["id"])
        assert_error(await client.delete(f"/users/{default}"), 409, "user_has_data")
        assert_error(await client.delete(f"/users/{uuid.uuid4()}"), 404, "user_not_found")
    assert await db.fetchone("SELECT id FROM app_user WHERE id = :id", id=default) is not None


@pytest.mark.parametrize("data", ["scheduled_job", "submission_claim"])
async def test_a_queued_job_or_a_claim_is_data_too(db, runtime_settings, data) -> None:
    async with api_client() as client:
        bob = await create_bob(client)
        bob_id = uuid.UUID(bob["id"])
        if data == "scheduled_job":
            await db.insert("scheduled_job", id=uuid.uuid4(), user_id=bob_id, job_url="u", source="other",
                            gmail_message_id="m", promote_after=NOW, created_at=NOW, updated_at=NOW)
        else:
            await db.insert("submission_claim", user_id=bob_id, posting_key=str(uuid.uuid4()), claimed_at=NOW)
        assert_error(await client.delete(f"/users/{bob['id']}"), 409, "user_has_data")


async def test_delete_removes_the_user_and_their_profile_but_not_their_files(db, runtime_settings) -> None:
    async with api_client() as client:
        bob = await create_bob(client)
        await db.seed_profile(user_id=uuid.UUID(bob["id"]))
        resp = await client.delete(f"/users/{bob['id']}")
        assert resp.status_code == 204, resp.text
        assert [u["slug"] for u in (await client.get("/users")).json()["users"]] == ["default"]
    assert await db.fetchall("SELECT id FROM applicant_profile WHERE user_id = :id", id=uuid.UUID(bob["id"])) == []
    assert personal_path("bob-example").exists()
