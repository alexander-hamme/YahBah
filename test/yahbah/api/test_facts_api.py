"""The /facts routes through the real app (harness.api): POST saves one answer to personal.yaml as a verified
fact (201 {"id","replaced"} only); GET lists the YAML facts with their values (the user's own editing
surface); PUT /facts/{id} replaces one in place; DELETE /facts/{id} removes it. Every error is the §8 body
{"detail":{"code","message"}} and never carries a value. The file is the applicant_facts fixture's temp copy
(synthetic facts only)."""
import errno
import os

import pytest
import yaml

from harness.api import api_client
from harness.profile import SYNTHETIC_FACTS, applicant, personal_file
from yahbah.llm import answers, facts_file
from yahbah.llm.facts import Fact, load_facts, parse_yaml_fact

SECRET = "Secret-4711"

WORK_AUTH_CA = {"id": "work_authorization_ca", "kind": "work_authorization", "data_type": "boolean", "value": True,
                "description": "Whether the applicant is currently authorized to work in Canada",
                "jurisdiction": "CA", "sensitivity": "legal",
                "guidance": "current authorization in Canada only"}


def body(**kw) -> dict:
    return {"id": "new_fact", "kind": "new_kind", "value": "Some answer", "description": "A fact from the dashboard",
            **kw}


async def post(payload: dict):
    async with api_client() as client:
        return await client.post("/facts", json=payload)


def assert_error(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    data = resp.json()
    assert set(data) == {"detail"} and set(data["detail"]) == {"code", "message"}, data
    assert data["detail"]["code"] == code, data
    assert isinstance(data["detail"]["message"], str) and data["detail"]["message"], data
    return data["detail"]


# ── success ───────────────────────────────────────────────────────────────────

async def test_a_valid_fact_is_saved_and_only_its_id_comes_back(applicant_facts) -> None:
    resp = await post(WORK_AUTH_CA)
    assert resp.status_code == 201, resp.text
    assert resp.json() == {"id": "work_authorization_ca", "replaced": None}
    assert "value" not in resp.text
    saved = load_facts(applicant(), personal_file()).facts["work_authorization_ca"]
    assert (saved.value, saved.jurisdiction, saved.sensitivity, saved.source) == (True, "CA", "legal",
                                                                                 "applicant_verified")


async def test_replaces_swaps_the_named_fact(applicant_facts) -> None:
    resp = await post(body(id="residence_ca", kind="residence", value="Toronto, ON, Canada", jurisdiction="CA",
                           replaces="residence"))
    assert resp.status_code == 201, resp.text
    assert resp.json() == {"id": "residence_ca", "replaced": "residence"}
    ids = [f["id"] for f in yaml.safe_load(applicant_facts.path.read_text())["facts"]]
    assert "residence" not in ids and ids.index("residence_ca") == [f["id"] for f in applicant_facts.facts].index(
        "residence")


async def test_the_answer_engines_fact_template_posts_as_is(applicant_facts) -> None:
    """Contract: the template the run page starts from (answers._fact_template), filled in, is accepted."""
    template = answers._fact_template("Legal right to work in Canada", "Whether you may work in Canada", "CA")
    [item] = yaml.safe_load(template)
    item["value"] = "Yes"
    resp = await post(item)
    assert resp.status_code == 201, resp.text
    saved = load_facts(applicant(), personal_file()).facts[resp.json()["id"]]
    assert (saved.value, saved.jurisdiction) == ("Yes", "CA")


# ── refused fact or request ───────────────────────────────────────────────────

@pytest.mark.parametrize("payload", [
    body(id="Work-Auth"),
    body(data_type="boolean", value=SECRET),
    body(value=SECRET, jurisdiction="Canada"),
    body(data_type="number", value=SECRET),
    body(kind="Not Snake", value=SECRET),
], ids=["id_not_snake_case", "boolean_not_yes_no", "jurisdiction_not_iso", "number_not_a_number", "kind_not_snake"])
async def test_an_invalid_fact_is_422_invalid_fact_without_the_value(applicant_facts, payload) -> None:
    before = applicant_facts.path.read_text()
    resp = await post(payload)
    detail = assert_error(resp, 422, "invalid_fact")
    assert SECRET not in resp.text
    assert "Value error, " not in detail["message"]
    assert applicant_facts.path.read_text() == before


@pytest.mark.parametrize("payload", [
    body(source="applicant_verified"),
    body(source="profile"),
    body(description="Line one\nLine two"),
    body(description="Tab\there"),
    body(description=""),
    body(description="x" * 301),
    body(id="a" * 65),
    body(guidance="g" * 301),
    body(value="v" * 2001),
    body(data_type="list", value=["item"] * 51),
    body(data_type="list", value=["v" * 201]),
    body(value={"nested": "mapping"}),
    {k: v for k, v in body().items() if k != "description"},
], ids=["source_given", "source_profile", "newline_description", "tab_description", "empty_description",
        "long_description", "long_id", "long_guidance", "long_text_value", "long_list", "long_list_item",
        "mapping_value", "missing_description"])
async def test_a_malformed_request_is_422_and_writes_nothing(applicant_facts, payload) -> None:
    before = applicant_facts.path.read_text()
    resp = await post(payload)
    assert resp.status_code == 422, resp.text
    assert_error(resp, 422, resp.json()["detail"]["code"])
    assert resp.json()["detail"]["code"] in {"invalid_request", "invalid_fact"}
    assert "v" * 200 not in resp.text
    assert applicant_facts.path.read_text() == before


async def test_a_colliding_id_is_409_without_either_value(applicant_facts) -> None:
    before = applicant_facts.path.read_text()
    resp = await post(body(id="salary_expectation", kind="salary_expectation", value=SECRET))
    detail = assert_error(resp, 409, "fact_exists")
    assert "salary_expectation" in detail["message"]
    assert SECRET not in resp.text and "Open to discussion" not in resp.text
    assert applicant_facts.path.read_text() == before


# ── every error code has the §8 body ──────────────────────────────────────────

def _missing(applicant_facts, monkeypatch):
    applicant_facts.path.unlink()


def _invalid(applicant_facts, monkeypatch):
    applicant_facts.path.write_text(f'facts:\n  - id: x\n    value: "{SECRET}\n    kind: k\n')


def _changed(applicant_facts, monkeypatch):
    real = facts_file._render

    def render_then_edit(y, doc):
        out = real(y, doc)
        with open(applicant_facts.path, "a") as f:
            f.write("# edited by hand meanwhile\n")
        return out

    monkeypatch.setattr(facts_file, "_render", render_then_edit)


def _replace_fails(applicant_facts, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError(errno.ENOSPC, "simulated full disk")

    monkeypatch.setattr(os, "replace", boom)


@pytest.mark.parametrize("payload,setup,status,code", [
    ({"id": "x"}, None, 422, "invalid_request"),
    (body(id="Bad-Id", value=SECRET), None, 422, "invalid_fact"),
    (body(value="TODO"), None, 422, "placeholder_value"),
    (body(value=""), None, 422, "placeholder_value"),
    (body(id="residence_ca", value=SECRET, replaces="profile.location"), None, 422, "fact_not_replaceable"),
    (body(id="relocation", value=SECRET), None, 409, "fact_exists"),
    (body(value=SECRET, replaces="nope"), None, 404, "fact_not_found"),
    (body(value=SECRET), _missing, 409, "facts_file_missing"),
    (body(value=SECRET), _invalid, 409, "facts_file_invalid"),
    (body(value=SECRET), _changed, 409, "facts_file_changed"),
    (body(value=SECRET), _replace_fails, 500, "facts_write_failed"),
], ids=lambda v: v if isinstance(v, str) else None)
async def test_every_error_has_the_contract_body(applicant_facts, monkeypatch, payload, setup, status, code) -> None:
    if setup:
        setup(applicant_facts, monkeypatch)
    resp = await post(payload)
    assert_error(resp, status, code)
    assert SECRET not in resp.text
    if setup is _missing:
        assert not applicant_facts.path.exists()


# ── GET /facts ────────────────────────────────────────────────────────────────

async def get_facts():
    async with api_client() as client:
        return await client.get("/facts")


async def put(fact_id: str, payload: dict):
    async with api_client() as client:
        return await client.put(f"/facts/{fact_id}", json=payload)


async def delete(fact_id: str):
    async with api_client() as client:
        return await client.delete(f"/facts/{fact_id}")


def yaml_facts(applicant_facts) -> list[dict]:
    return yaml.safe_load(applicant_facts.path.read_text())["facts"]


def update(fact_id: str, **kw) -> dict:
    """The FactUpdate body for one of the synthetic facts with `kw` changed (no source, no replaces)."""
    original = next(f for f in SYNTHETIC_FACTS if f["id"] == fact_id)
    return {k: v for k, v in {**original, **kw}.items() if k != "source"}


async def test_get_lists_the_yaml_facts_in_file_order_with_values_and_placeholder_flags(applicant_facts) -> None:
    applicant_facts.set_value("salary_expectation", "TODO")
    resp = await get_facts()
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert set(data) == {"facts", "placeholders"}
    assert data["placeholders"] == ["salary_expectation"]
    assert [r["id"] for r in data["facts"]] == [f["id"] for f in applicant_facts.facts]
    for record, raw in zip(data["facts"], applicant_facts.facts):
        assert set(record) == set(Fact.model_fields) | {"placeholder"}, record
        assert {k: v for k, v in record.items() if k != "placeholder"} == parse_yaml_fact(raw).model_dump()
        assert record["placeholder"] is (raw["id"] == "salary_expectation")
    by_id = {r["id"]: r for r in data["facts"]}
    assert by_id["work_authorization_us"]["value"] is True  # legal values shown plainly
    assert by_id["sponsorship_required_us"]["value"] is False
    assert by_id["citizenship_us"]["value"] == "US Citizen"


async def test_get_never_lists_the_profile_facts(applicant_facts) -> None:
    resp = await get_facts()
    assert resp.status_code == 200, resp.text
    assert not [r["id"] for r in resp.json()["facts"] if r["id"].startswith("profile.")]


async def test_get_of_a_file_without_facts_is_an_empty_list(applicant_facts) -> None:
    applicant_facts.path.write_text("profile:\n  full_name: Jane Q Doe\n")
    resp = await get_facts()
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"facts": [], "placeholders": []}


@pytest.mark.parametrize("setup,code", [(_missing, "facts_file_missing"), (_invalid, "facts_file_invalid")],
                         ids=["missing", "invalid"])
async def test_get_of_an_unreadable_file_is_409_without_its_content(applicant_facts, monkeypatch, setup, code) -> None:
    setup(applicant_facts, monkeypatch)
    resp = await get_facts()
    assert_error(resp, 409, code)
    assert SECRET not in resp.text


async def test_a_posted_fact_with_aliases_examples_and_applies_to_reads_back_through_get(applicant_facts) -> None:
    payload = body(aliases=["start date", "earliest start"], examples=["When could you start?"],
                   applies_to="Full-time roles only")
    resp = await post(payload)
    assert resp.status_code == 201, resp.text
    record = (await get_facts()).json()["facts"][-1]
    assert (record["id"], record["aliases"], record["examples"], record["applies_to"], record["source"]) == (
        "new_fact", ["start date", "earliest start"], ["When could you start?"], "Full-time roles only",
        "applicant_verified")
    assert record["placeholder"] is False


# ── PUT /facts/{id} ───────────────────────────────────────────────────────────

async def test_put_replaces_the_fact_in_place(applicant_facts) -> None:
    index = [f["id"] for f in applicant_facts.facts].index("residence")
    resp = await put("residence", update("residence", value="Cambridge, MA, United States"))
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"id": "residence", "replaced": "residence"}
    assert "Cambridge" not in resp.text
    facts = yaml_facts(applicant_facts)
    assert [f["id"] for f in facts] == [f["id"] for f in applicant_facts.facts]
    assert parse_yaml_fact(facts[index]).value == "Cambridge, MA, United States"
    assert [f for i, f in enumerate(facts) if i != index] == [f for i, f in enumerate(applicant_facts.facts)
                                                                if i != index]
    assert load_facts(applicant(), personal_file()).facts["residence"].value == "Cambridge, MA, United States"


async def test_put_can_rename_the_fact_in_place(applicant_facts) -> None:
    index = [f["id"] for f in applicant_facts.facts].index("residence")
    resp = await put("residence", update("residence", id="residence_us"))
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"id": "residence_us", "replaced": "residence"}
    ids = [f["id"] for f in yaml_facts(applicant_facts)]
    assert ids.index("residence_us") == index and "residence" not in ids


async def test_put_can_fill_a_placeholder_fact(applicant_facts) -> None:
    applicant_facts.set_value("salary_expectation", "TODO")
    resp = await put("salary_expectation", update("salary_expectation", value="120k USD"))
    assert resp.status_code == 200, resp.text
    data = (await get_facts()).json()
    assert data["placeholders"] == []
    assert next(r for r in data["facts"] if r["id"] == "salary_expectation")["value"] == "120k USD"


async def test_put_sets_aliases_examples_and_applies_to(applicant_facts) -> None:
    resp = await put("relocation", update("relocation", aliases=["willing to move"], examples=["Would you relocate?"],
                                          applies_to="Roles in the US"))
    assert resp.status_code == 200, resp.text
    record = next(r for r in (await get_facts()).json()["facts"] if r["id"] == "relocation")
    assert (record["aliases"], record["examples"], record["applies_to"]) == (
        ["willing to move"], ["Would you relocate?"], "Roles in the US")


async def test_put_renaming_onto_another_fact_is_409_and_writes_nothing(applicant_facts) -> None:
    before = applicant_facts.path.read_text()
    resp = await put("residence", update("residence", id="salary_expectation", value=SECRET))
    detail = assert_error(resp, 409, "fact_exists")
    assert "salary_expectation" in detail["message"]
    assert SECRET not in resp.text and "Open to discussion" not in resp.text
    assert applicant_facts.path.read_text() == before


@pytest.mark.parametrize("fact_id,status,code", [("nope", 404, "fact_not_found"),
                                                 ("profile.location", 422, "fact_not_replaceable")])
async def test_put_of_what_is_not_a_yaml_fact_is_refused(applicant_facts, fact_id, status, code) -> None:
    before = applicant_facts.path.read_text()
    resp = await put(fact_id, body(value=SECRET))
    assert_error(resp, status, code)
    assert SECRET not in resp.text
    assert applicant_facts.path.read_text() == before


@pytest.mark.parametrize("payload,code", [
    (update("residence", value="TODO"), "placeholder_value"),
    (update("residence", value=""), "placeholder_value"),
    (update("residence", id="Bad-Id", value=SECRET), "invalid_fact"),
    (update("residence", value=SECRET, jurisdiction="Canada"), "invalid_fact"),
    (update("relocation", value=SECRET), "invalid_fact"),
    ({**update("residence", value=SECRET), "replaces": "residence"}, "invalid_request"),
    ({**update("residence", value=SECRET), "source": "applicant_verified"}, "invalid_request"),
    ({**update("residence", value=SECRET), "placeholder": False}, "invalid_request"),
], ids=["placeholder", "empty", "bad_id", "jurisdiction_not_iso", "boolean_not_yes_no", "replaces_in_body",
        "source_in_body", "list_record_as_is"])
async def test_a_refused_put_is_422_and_writes_nothing(applicant_facts, payload, code) -> None:
    before = applicant_facts.path.read_text()
    resp = await put("residence" if payload.get("id") != "relocation" else "relocation", payload)
    assert_error(resp, 422, code)
    assert SECRET not in resp.text
    assert applicant_facts.path.read_text() == before


# ── DELETE /facts/{id} ────────────────────────────────────────────────────────

async def test_delete_removes_the_fact_and_get_no_longer_lists_it(applicant_facts) -> None:
    resp = await delete("relocation")
    assert resp.status_code == 204, resp.text
    assert resp.content == b""
    ids = [r["id"] for r in (await get_facts()).json()["facts"]]
    assert ids == [f["id"] for f in applicant_facts.facts if f["id"] != "relocation"]
    assert "relocation" not in load_facts(applicant(), personal_file()).facts
    assert_error(await delete("relocation"), 404, "fact_not_found")


@pytest.mark.parametrize("fact_id,status,code", [("nope", 404, "fact_not_found"),
                                                 ("profile.location", 422, "fact_not_replaceable")])
async def test_delete_of_what_is_not_a_yaml_fact_is_refused(applicant_facts, fact_id, status, code) -> None:
    before = applicant_facts.path.read_text()
    assert_error(await delete(fact_id), status, code)
    assert applicant_facts.path.read_text() == before


# ── limits on POST and PUT bodies ─────────────────────────────────────────────

@pytest.mark.parametrize("extra", [
    {"aliases": ["a"] * 21},
    {"aliases": ["a" * 101]},
    {"aliases": ["line one\nline two"]},
    {"examples": ["e"] * 21},
    {"examples": ["e" * 101]},
    {"examples": ["Tab\there"]},
    {"applies_to": "x" * 301},
    {"applies_to": "line one\nline two"},
    {"aliases": "not a list"},
], ids=["too_many_aliases", "long_alias", "multiline_alias", "too_many_examples", "long_example", "tab_example",
        "long_applies_to", "multiline_applies_to", "aliases_not_a_list"])
@pytest.mark.parametrize("method", ["post", "put"])
async def test_over_limit_aliases_examples_and_applies_to_are_422(applicant_facts, method, extra) -> None:
    before = applicant_facts.path.read_text()
    resp = await (post(body(**extra)) if method == "post" else put("residence", update("residence", **extra)))
    assert resp.status_code == 422, resp.text
    assert_error(resp, 422, resp.json()["detail"]["code"])
    assert resp.json()["detail"]["code"] in {"invalid_request", "invalid_fact"}
    assert applicant_facts.path.read_text() == before


@pytest.mark.parametrize("extra", [{"aliases": [f"{i:02d}" + "a" * 98 for i in range(20)]},
                                   {"examples": [f"{i:02d}" + "e" * 98 for i in range(20)]},
                                   {"applies_to": "x" * 300}], ids=["aliases", "examples", "applies_to"])
async def test_aliases_examples_and_applies_to_at_the_limit_are_accepted(applicant_facts, extra) -> None:
    resp = await put("residence", update("residence", **extra))
    assert resp.status_code == 200, resp.text


# ── every PUT and DELETE file error has the §8 body ───────────────────────────

@pytest.mark.parametrize("setup,status,code", [
    (_missing, 409, "facts_file_missing"),
    (_invalid, 409, "facts_file_invalid"),
    (_changed, 409, "facts_file_changed"),
    (_replace_fails, 500, "facts_write_failed"),
], ids=["missing", "invalid", "changed", "replace_fails"])
@pytest.mark.parametrize("method", ["put", "delete"])
async def test_put_and_delete_file_errors_have_the_contract_body(applicant_facts, monkeypatch, method, setup,
                                                                 status, code) -> None:
    setup(applicant_facts, monkeypatch)
    resp = await (put("residence", update("residence", value=SECRET)) if method == "put" else delete("residence"))
    assert_error(resp, status, code)
    assert SECRET not in resp.text
    if setup is _missing:
        assert not applicant_facts.path.exists()
