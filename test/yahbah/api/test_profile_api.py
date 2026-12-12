"""GET/PUT /profile through the real app (harness.api) on the test database: personal.yaml's profile: section
and prompts.cover_letter (the applicant_facts fixture's temp file), written to the file first and then to the
applicant_profile row runs read; yahbah.db.profile's upsert shared with scripts/seed_profile.py. Every error is
the §8 body {"detail":{"code","message"}}. Synthetic data only; every test uses the `db` fixture so the real
database is never touched."""
import asyncio
import importlib.util
from pathlib import Path

import pytest
import yaml

import yahbah.db.profile as profile_db
from harness.api import api_client
from harness.profile import SYNTHETIC_FACTS, personal_file
from yahbah.config import PROJECT_ROOT, load_personal_config, settings
from yahbah.db.profile import PROFILE_COLUMNS, get_profile, upsert_profile

SECRET = "Secret-4711"
EXAMPLE = (PROJECT_ROOT / "config" / "personal.example.yaml").read_text()
PROMPT = "Write a short cover letter.\nName the company in the first line.\n"
DB_FAILED = ("config/users/default/personal.yaml was updated but the database copy wasn't: save again or run "
             "scripts/seed_profile.py --user default.")
CONTRACT_COLUMNS = ("full_name", "email", "phone", "location", "linkedin_url", "github_url", "portfolio_url",
                    "resume_path", "years_of_experience", "skills", "work_experience", "education", "bio")
PROFILE_FIELDS = CONTRACT_COLUMNS + ("cover_letter_filename",)


@pytest.fixture
def resume(tmp_path) -> Path:
    path = tmp_path / "resume.pdf"
    path.write_bytes(b"%PDF-1.4\n% synthetic resume\n")
    return path


def update(resume: Path, **kw) -> dict:
    """A complete, valid ProfileUpdate body."""
    return {
        "full_name": "Jane Q Doe", "email": "jane.doe@example.test", "phone": "+1 617 555 0100",
        "location": "Boston, MA", "linkedin_url": "https://www.linkedin.com/in/jane-doe-example",
        "github_url": "https://github.com/jane-doe-example", "portfolio_url": None, "resume_path": str(resume),
        "years_of_experience": 7, "skills": ["Python", "Kafka", "PostgreSQL"],
        "work_experience": [
            {"title": "Software Engineer", "company": "Acme Data", "location": "Boston, MA",
             "duration": "2019 - now", "use_in_custom_prompts": True,
             "summary": "Built a Kafka ingestion service.\nLed the move to Airflow.\n"},
            {"title": "Intern", "company": "Beta Labs", "location": "", "duration": "Summer 2018",
             "use_in_custom_prompts": False, "summary": ""},
        ],
        "education": [{"school": "Example State University", "degree_type": "Bachelor of Science",
                       "discipline": "Computer Science", "start_month": "September", "start_year": "2013",
                       "end_month": "May", "end_year": "2017", "gpa": "3.7"}],
        "bio": "Data engineer who likes queues.",
        "cover_letter_filename": "Jane Q Doe Cover Letter.pdf",
        "cover_letter_prompt": PROMPT,
        **kw,
    }


def profile_of(body: dict) -> dict:
    return {k: v for k, v in body.items() if k != "cover_letter_prompt"}


async def get():
    async with api_client() as client:
        return await client.get("/profile")


async def put(payload: dict):
    async with api_client() as client:
        return await client.put("/profile", json=payload)


def assert_error(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    data = resp.json()
    assert set(data) == {"detail"} and set(data["detail"]) == {"code", "message"}, data
    assert data["detail"]["code"] == code, data
    assert isinstance(data["detail"]["message"], str) and data["detail"]["message"], data
    return data["detail"]


def yaml_data(applicant_facts) -> dict:
    return yaml.safe_load(applicant_facts.path.read_text())


async def rows(db) -> list[dict]:
    return await db.fetchall("SELECT * FROM applicant_profile")


def columns(row: dict) -> dict:
    return {c: row[c] for c in CONTRACT_COLUMNS}


def write_yaml(applicant_facts, data: dict) -> None:
    applicant_facts.path.write_text(yaml.safe_dump(data, sort_keys=False))
    load_personal_config.cache_clear()


# ── GET ───────────────────────────────────────────────────────────────────────

async def test_get_without_a_profile_section_is_null_and_out_of_sync(db, applicant_facts) -> None:
    write_yaml(applicant_facts, {"facts": SYNTHETIC_FACTS})
    resp = await get()
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"profile": None, "cover_letter_prompt": "", "db_in_sync": False}


async def test_get_of_an_incomplete_profile_defaults_the_missing_fields(db, applicant_facts) -> None:
    write_yaml(applicant_facts, {"facts": SYNTHETIC_FACTS,
                                 "profile": {"full_name": "Jane Q Doe", "skills": ["Python"]}})
    resp = await get()
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert (data["cover_letter_prompt"], data["db_in_sync"]) == ("", False)
    profile = data["profile"]
    assert set(profile) == set(PROFILE_FIELDS), profile
    assert (profile["full_name"], profile["skills"]) == ("Jane Q Doe", ["Python"])
    assert {k: profile[k] for k in ("email", "phone", "location", "resume_path")} == dict.fromkeys(
        ("email", "phone", "location", "resume_path"), "")
    assert (profile["years_of_experience"], profile["work_experience"], profile["education"]) == (0, [], [])
    assert profile["cover_letter_filename"] == "cover_letter.pdf"
    for key in ("linkedin_url", "github_url", "portfolio_url", "bio"):
        assert profile[key] in (None, ""), (key, profile[key])


async def test_a_hand_written_profile_with_unquoted_years_reads_as_text_and_saves_back(db, applicant_facts,
                                                                                         resume) -> None:
    """The harness file (like a hand-edited personal.yaml) has `start_year: 2013` unquoted: an int to PyYAML.
    GET returns the Profile shape (text), and what GET returns, PUT accepts once the blanks are filled."""
    resp = await get()
    assert resp.status_code == 200, resp.text
    data = resp.json()
    [education] = data["profile"]["education"]
    assert (education["school"], education["start_year"], education["end_year"]) == (
        "Example State University", "2013", "2017")
    body = {**update(resume), "education": data["profile"]["education"]}
    resp = await put(body)
    assert resp.status_code == 200, resp.text
    assert resp.json()["profile"]["education"][0]["start_year"] == "2013"


async def test_get_after_a_seed_from_the_same_yaml_is_in_sync(db, applicant_facts) -> None:
    applicant_facts.path.write_text(EXAMPLE)
    example = yaml.safe_load(EXAMPLE)
    async with db.session() as session:
        await upsert_profile(session, await db.default_user_id(), example["profile"])
        await session.commit()
    resp = await get()
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data == {"profile": example["profile"], "cover_letter_prompt": example["prompts"]["cover_letter"],
                    "db_in_sync": True}


async def test_a_hand_edit_of_the_yaml_puts_the_db_out_of_sync_until_the_next_save(db, applicant_facts,
                                                                                    resume) -> None:
    assert (await put(update(resume))).status_code == 200
    text = applicant_facts.path.read_text()
    line = '  full_name: "Jane Q Doe"\n'
    assert text.count(line) == 1, text
    applicant_facts.path.write_text(text.replace(line, line.replace("Jane Q Doe", "Jane Quinn Doe")))
    data = (await get()).json()
    assert (data["profile"]["full_name"], data["db_in_sync"]) == ("Jane Quinn Doe", False)

    resp = await put({**data["profile"], "cover_letter_prompt": data["cover_letter_prompt"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["db_in_sync"] is True
    assert [r["full_name"] for r in await rows(db)] == ["Jane Quinn Doe"]


async def test_an_out_of_band_db_change_is_out_of_sync(db, applicant_facts, resume) -> None:
    assert (await put(update(resume))).status_code == 200
    await db.execute("UPDATE applicant_profile SET years_of_experience = 99")
    assert (await get()).json()["db_in_sync"] is False


@pytest.mark.parametrize("text,status,code", [
    (None, 409, "facts_file_missing"),
    (f'facts:\n  - id: x\n    value: "{SECRET}\n    kind: k\n', 409, "facts_file_invalid"),
    ("profile: Jane Q Doe\n", 409, "facts_file_invalid"),
    ("profile:\n  - Jane Q Doe\n", 409, "facts_file_invalid"),
], ids=["missing", "invalid_yaml", "scalar_profile", "list_profile"])
async def test_get_of_an_unusable_file_is_refused_without_its_content(db, applicant_facts, text, status,
                                                                      code) -> None:
    if text is None:
        applicant_facts.path.unlink()
    else:
        applicant_facts.path.write_text(text)
    resp = await get()
    assert_error(resp, status, code)
    assert SECRET not in resp.text and "Jane" not in resp.text
    if text is None:
        assert not applicant_facts.path.exists()


# ── PUT ───────────────────────────────────────────────────────────────────────

async def test_put_writes_the_yaml_and_the_db_row(db, applicant_facts, resume) -> None:
    body = update(resume)
    resp = await put(body)
    assert resp.status_code == 200, resp.text
    expected = {"profile": profile_of(body), "cover_letter_prompt": PROMPT, "db_in_sync": True}
    assert resp.json() == expected

    data = yaml_data(applicant_facts)
    assert data["profile"] == profile_of(body)
    assert data["prompts"] == {"cover_letter": PROMPT}
    assert data["facts"] == SYNTHETIC_FACTS
    [row] = await rows(db)
    assert columns(row) == {c: body[c] for c in CONTRACT_COLUMNS}
    config = load_personal_config(personal_file())  # what runs read
    assert (config["profile"], config["prompts"]["cover_letter"]) == (profile_of(body), PROMPT)

    assert (await get()).json() == expected


async def test_put_updates_the_existing_row(db, applicant_facts, resume) -> None:
    row_id = await db.seed_profile()
    body = update(resume)
    assert (await put(body)).status_code == 200
    [row] = await rows(db)
    assert row["id"] == row_id
    assert columns(row) == {c: body[c] for c in CONTRACT_COLUMNS}


async def test_put_normalises_blanks_and_whitespace(db, applicant_facts, resume) -> None:
    body = update(resume, full_name="  Jane Q Doe  ", linkedin_url="", github_url="", portfolio_url="", bio="",
                  skills=[" Python ", "Kafka"])
    resp = await put(body)
    assert resp.status_code == 200, resp.text
    profile = resp.json()["profile"]
    assert profile["full_name"] == "Jane Q Doe" and profile["skills"] == ["Python", "Kafka"]
    assert [profile[k] for k in ("linkedin_url", "github_url", "portfolio_url", "bio")] == [None] * 4
    assert yaml_data(applicant_facts)["profile"] == profile
    [row] = await rows(db)
    assert columns(row) == {c: profile[c] for c in CONTRACT_COLUMNS}


async def test_a_missing_cover_letter_filename_defaults(db, applicant_facts, resume) -> None:
    body = {k: v for k, v in update(resume).items() if k != "cover_letter_filename"}
    resp = await put(body)
    assert resp.status_code == 200, resp.text
    assert yaml_data(applicant_facts)["profile"]["cover_letter_filename"] == "cover_letter.pdf"


async def test_an_empty_prompt_brings_back_the_shipped_default(db, applicant_facts, resume) -> None:
    assert (await put(update(resume))).status_code == 200
    resp = await put(update(resume, cover_letter_prompt=""))
    assert resp.status_code == 200, resp.text
    assert resp.json()["cover_letter_prompt"] == ""
    assert "cover_letter" not in (yaml_data(applicant_facts).get("prompts") or {})
    shipped = yaml.safe_load(Path(settings.prompts_path).read_text())["prompts"]["cover_letter"]
    assert load_personal_config(personal_file())["prompts"]["cover_letter"] == shipped


async def test_values_yaml_would_misread_come_back_exactly(db, applicant_facts, resume) -> None:
    body = update(resume, full_name="Yes", phone="010", location="2026-01-15", skills=["on", "null", "~", "1e3"],
                  bio="Two lines\nof bio")
    resp = await put(body)
    assert resp.status_code == 200, resp.text
    assert resp.json()["profile"] == profile_of(body) and resp.json()["db_in_sync"] is True
    assert yaml_data(applicant_facts)["profile"] == profile_of(body)


async def test_values_at_every_limit_are_accepted(db, applicant_facts, resume) -> None:
    long_text = ("lorem ipsum " * 400)[:3999] + "x"  # wraps when dumped: must still read back the same
    body = update(
        resume, full_name="F" * 200, years_of_experience=80,
        skills=[f"{i:03d}" + "s" * 97 for i in range(100)],
        work_experience=[{"title": "T" * 200, "company": f"Company {i}", "location": "L" * 200, "duration": "D" * 100,
                          "use_in_custom_prompts": i % 2 == 0, "summary": long_text} for i in range(30)],
        education=[{"school": f"School {i}", "degree_type": "d" * 100, "discipline": "", "start_month": "",
                    "start_year": "", "end_month": "", "end_year": "", "gpa": "g" * 100} for i in range(20)],
        bio=long_text, cover_letter_filename="c" * 196 + ".pdf",
        cover_letter_prompt="p" * 7999 + "\n")
    resp = await put(body)
    assert resp.status_code == 200, resp.text
    assert yaml_data(applicant_facts)["profile"] == profile_of(body)
    assert resp.json()["db_in_sync"] is True


@pytest.mark.parametrize("name,where", [
    ("missing", lambda tmp: str(tmp / "missing.pdf")),
    ("directory", lambda tmp: str(tmp)),
    ("relative", lambda tmp: "README.md"),  # exists relative to the repo root, but is not absolute
])
async def test_a_resume_path_that_is_not_an_absolute_file_is_invalid_profile(db, applicant_facts, tmp_path, name,
                                                                            where) -> None:
    before = applicant_facts.path.read_text()
    path = where(tmp_path)
    resp = await put(update(Path(path)))
    detail = assert_error(resp, 422, "invalid_profile")
    assert "resume_path" in detail["message"]
    assert path not in resp.text and str(tmp_path) not in resp.text
    assert applicant_facts.path.read_text() == before
    assert await rows(db) == []


def _without(key: str):
    return lambda body: {k: v for k, v in body.items() if k != key}


def _set(**kw):
    return lambda body: {**body, **kw}


def _first_role(**kw):
    return lambda body: {**body, "work_experience": [{**body["work_experience"][0], **kw}]}


def _first_school(**kw):
    return lambda body: {**body, "education": [{**body["education"][0], **kw}]}


@pytest.mark.parametrize("change", [
    _set(source="yaml"), _set(id="profile"), _first_role(employer="Acme"), _first_school(country="US"),
    _without("full_name"), _without("resume_path"),
    _set(full_name=""), _set(full_name="   "), _set(full_name="Jane\nDoe"), _set(full_name="F" * 201),
    _set(phone=""), _set(location="Boston\tMA"),
    _set(email="jane.doe.example.test"), _set(email=""),
    _set(linkedin_url="linkedin.com/in/jane"), _set(github_url="javascript:alert(1)"), _set(portfolio_url="ftp://x"),
    _set(resume_path=""), _set(resume_path="/" + "r" * 1000),
    _set(years_of_experience=-1), _set(years_of_experience=81), _set(years_of_experience="seven"),
    _set(skills=["Python", "Python"]), _set(skills=[""]), _set(skills=["s" * 101]),
    _set(skills=[f"skill {i}" for i in range(101)]), _set(skills="Python"),
    _first_role(title=""), _first_role(company="C" * 201), _first_role(duration=""), _first_role(summary="s" * 4001),
    _first_role(title="Line\nbreak"),
    _set(work_experience=[{"title": "T", "company": "C", "duration": "D"}] * 31),
    _first_school(school=""), _first_school(gpa="g" * 101),
    _set(education=[{"school": "S"}] * 21),
    _set(bio="b" * 4001),
    _set(cover_letter_filename="letter.docx"), _set(cover_letter_filename="../letter.pdf"),
    _set(cover_letter_filename="dir/letter.pdf"), _set(cover_letter_filename="dir\\letter.pdf"),
    _set(cover_letter_filename=""), _set(cover_letter_filename="c" * 197 + ".pdf"),
    _set(cover_letter_filename="Cover\nletter.pdf"),
    _set(cover_letter_prompt="p" * 8001),
], ids=["unknown_key", "unknown_id", "unknown_role_key", "unknown_school_key",
        "no_full_name", "no_resume_path",
        "empty_name", "blank_name", "multiline_name", "long_name",
        "empty_phone", "tab_location",
        "email_without_at", "empty_email",
        "url_without_scheme", "javascript_url", "ftp_url",
        "empty_resume_path", "long_resume_path",
        "negative_years", "too_many_years", "years_not_a_number",
        "duplicate_skill", "empty_skill", "long_skill", "too_many_skills", "skills_not_a_list",
        "empty_title", "long_company", "empty_duration", "long_summary", "multiline_title",
        "too_many_roles",
        "empty_school", "long_gpa", "too_many_schools",
        "long_bio",
        "docx", "parent_dir", "slash", "backslash", "empty_filename", "long_filename", "multiline_filename",
        "long_prompt"])
async def test_an_invalid_body_is_422_and_writes_nothing(db, applicant_facts, resume, change) -> None:
    before = applicant_facts.path.read_text()
    resp = await put(change(update(resume)))
    assert resp.status_code == 422, resp.text
    detail = assert_error(resp, 422, resp.json()["detail"]["code"])
    assert detail["code"] in {"invalid_request", "invalid_profile"}, detail
    assert "s" * 101 not in resp.text and "b" * 4001 not in resp.text
    assert applicant_facts.path.read_text() == before
    assert await rows(db) == []


async def test_an_unknown_key_is_invalid_request(db, applicant_facts, resume) -> None:
    assert_error(await put({**update(resume), "source": "yaml"}), 422, "invalid_request")


# ── failures between the two writes ──────────────────────────────────────────

async def test_a_db_failure_after_the_file_write_is_profile_db_failed(db, applicant_facts, resume,
                                                                      monkeypatch) -> None:
    import yahbah.api.routes.profile as profile_route

    async def database_down(session, user_id, data):
        raise RuntimeError("simulated database outage")

    monkeypatch.setattr(profile_db, "upsert_profile", database_down)
    monkeypatch.setattr(profile_route, "upsert_profile", database_down, raising=False)
    body = update(resume)
    resp = await put(body)
    detail = assert_error(resp, 500, "profile_db_failed")
    assert detail["message"] == DB_FAILED
    assert "simulated" not in resp.text
    assert yaml_data(applicant_facts)["profile"] == profile_of(body)  # step 1 happened
    assert await rows(db) == []


async def test_after_a_db_failure_the_next_get_shows_out_of_sync(db, applicant_facts, resume, monkeypatch) -> None:
    import yahbah.api.routes.profile as profile_route

    async def database_down(session, user_id, data):
        raise RuntimeError("simulated database outage")

    with monkeypatch.context() as patch:
        patch.setattr(profile_db, "upsert_profile", database_down)
        patch.setattr(profile_route, "upsert_profile", database_down, raising=False)
        assert (await put(update(resume))).status_code == 500
    data = (await get()).json()
    assert (data["profile"]["full_name"], data["db_in_sync"]) == ("Jane Q Doe", False)
    assert (await put(update(resume))).json()["db_in_sync"] is True


@pytest.mark.parametrize("failure,status,code", [("missing", 409, "facts_file_missing"),
                                                 ("invalid", 409, "facts_file_invalid"),
                                                 ("replace", 500, "facts_write_failed")])
async def test_a_refused_file_write_leaves_the_db_alone(db, applicant_facts, resume, monkeypatch, failure, status,
                                                        code) -> None:
    import errno
    import os

    seeded = await db.seed_profile()
    before = columns((await rows(db))[0])
    if failure == "missing":
        applicant_facts.path.unlink()
    elif failure == "invalid":
        applicant_facts.path.write_text(f'facts:\n  - id: x\n    value: "{SECRET}\n    kind: k\n')
    else:
        def boom(*args, **kwargs):
            raise OSError(errno.ENOSPC, "simulated full disk")

        monkeypatch.setattr(os, "replace", boom)
    resp = await put(update(resume))
    assert_error(resp, status, code)
    assert SECRET not in resp.text
    [row] = await rows(db)
    assert (row["id"], columns(row)) == (seeded, before)
    if failure == "missing":
        assert not applicant_facts.path.exists()


async def test_concurrent_saves_leave_one_row(db, applicant_facts, resume) -> None:
    """A double-clicked Save on a fresh database: runs read the first row (limit 1), so a second one would go stale."""
    names = ["Jane Q Doe", "Jane Quinn Doe", "J. Q. Doe"]
    responses = await asyncio.gather(*(put(update(resume, full_name=n)) for n in names))
    assert [r.status_code for r in responses] == [200] * len(names), [r.text for r in responses]
    [row] = await rows(db)
    assert row["full_name"] == yaml_data(applicant_facts)["profile"]["full_name"]
    assert (await get()).json()["db_in_sync"] is True


# ── yahbah.db.profile and the seed script ─────────────────────────────────────

def test_profile_columns_are_the_contracts() -> None:
    assert tuple(PROFILE_COLUMNS) == CONTRACT_COLUMNS


async def test_upsert_takes_only_the_profile_columns_and_reuses_the_row(db, applicant_facts) -> None:
    example = yaml.safe_load(EXAMPLE)["profile"]
    data = {**example, "cover_letter_prompt": "ignored", "something_else": 1}
    assert "cover_letter_filename" in data  # the key that broke ApplicantProfile(**profile) in the seed script
    user_id = await db.default_user_id()
    async with db.session() as session:
        assert await get_profile(session, user_id) is None
        first = await upsert_profile(session, user_id, data)
        await session.commit()
        assert {c: getattr(first, c) for c in CONTRACT_COLUMNS} == {c: example[c] for c in CONTRACT_COLUMNS}
    async with db.session() as session:
        second = await upsert_profile(session, user_id, {**data, "full_name": "Jane Quinn Doe"})
        await session.commit()
        assert second.id == first.id
        assert (await get_profile(session, user_id)).full_name == "Jane Quinn Doe"
    [row] = await rows(db)
    assert columns(row) == {**{c: example[c] for c in CONTRACT_COLUMNS}, "full_name": "Jane Quinn Doe"}


async def test_upsert_leaves_the_commit_to_the_caller(db) -> None:
    example = yaml.safe_load(EXAMPLE)["profile"]
    async with db.session() as session:
        row = await upsert_profile(session, await db.default_user_id(), example)
        assert row.id is not None  # flushed
        await session.rollback()
    assert await rows(db) == []


async def test_the_seed_script_seeds_the_example_profile(db, applicant_facts, monkeypatch) -> None:
    """Regression: the example's cover_letter_filename made ApplicantProfile(**profile) raise TypeError."""
    applicant_facts.path.write_text(EXAMPLE)
    load_personal_config.cache_clear()
    spec = importlib.util.spec_from_file_location("harness_seed_profile", PROJECT_ROOT / "scripts" / "seed_profile.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "AsyncSessionLocal", db.Session, raising=False)
    await module.main([])
    await module.main(["--user", "default"])  # a second run updates the same row
    example = yaml.safe_load(EXAMPLE)["profile"]
    [row] = await rows(db)
    assert columns(row) == {c: example[c] for c in CONTRACT_COLUMNS}
