"""yahbah.llm.facts_file: facts and the profile written into personal.yaml from the dashboard (save_fact,
delete_fact, save_profile) and read back (list_facts, read_profile), comment-preserving (ruamel round trip),
validated before and after, atomically replaced, never creating the file and never putting a value in an
error. Synthetic data only: config/personal.example.yaml text and harness.profile; the file is always the
applicant_facts fixture's temp path."""
import difflib
import errno
import os
import re
import threading
from datetime import date
from pathlib import Path

import pytest
import yaml

from harness.profile import SYNTHETIC_FACTS, applicant, personal_file, personal_yaml
from yahbah.config import PROJECT_ROOT, load_personal_config, settings
from yahbah.llm import facts_file
from yahbah.llm.facts import Fact, load_facts, parse_yaml_fact, validate_yaml_facts
from yahbah.llm.facts_file import (FactWriteRefused, SavedFact, delete_fact, list_facts, read_profile, save_fact,
                                   save_profile)

EXAMPLE = (PROJECT_ROOT / "config" / "personal.example.yaml").read_text()
TODAY = date(2026, 1, 15)
SECRET = "Secret-4711"

WORK_AUTH_CA = {"id": "work_authorization_ca", "kind": "work_authorization", "data_type": "boolean", "value": True,
                "jurisdiction": "CA", "sensitivity": "legal",
                "description": "Whether the applicant is currently authorized to work in Canada"}


# ── helpers ───────────────────────────────────────────────────────────────────

@pytest.fixture
def personal(applicant_facts):
    """write(text) -> personal.yaml holding exactly `text` (the fixture's temp file)."""
    def write(text: str) -> Path:
        applicant_facts.path.write_text(text)
        load_personal_config.cache_clear()
        return applicant_facts.path
    return write


def fact(**kw) -> Fact:
    return parse_yaml_fact({"id": "new_fact", "kind": "new_kind", "value": "Some answer",
                            "description": "A fact from the dashboard", **kw})


def refused(code: str, *args, **kwargs) -> FactWriteRefused:
    with pytest.raises(FactWriteRefused) as info:
        save_fact(personal_file(), *args, **kwargs)
    assert info.value.code == code, (info.value.code, str(info.value))
    return info.value


def assert_no_values(exc: Exception, *values: str) -> None:
    text = f"{exc} {getattr(exc, 'message', '')}"
    for value in values:
        assert value not in text, f"value {value!r} leaked into {text!r}"


def raw_facts(path: Path) -> list[dict]:
    return yaml.safe_load(path.read_text())["facts"]


def comment_lines(text: str) -> list[str]:
    return sorted(line.strip() for line in text.splitlines() if line.lstrip().startswith("#"))


def leftovers(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if ".saving-" in p.name)


def capture_yaml(monkeypatch) -> dict:
    """Spy on facts_file._render: records the YAML object save_fact configured for the file."""
    seen: dict = {}
    real = facts_file._render

    def spy(y, doc):
        seen["y"] = y
        return real(y, doc)

    monkeypatch.setattr(facts_file, "_render", spy)
    seen["render"] = real
    return seen


def round_trip(seen: dict, text: str) -> str:
    """`text` loaded and dumped with save_fact's own YAML configuration, no edit."""
    y = seen["y"]
    return seen["render"](y, y.load(text))


# ── round trip without an edit ────────────────────────────────────────────────

def test_example_file_round_trips_byte_identically(personal, monkeypatch) -> None:
    personal(EXAMPLE)
    seen = capture_yaml(monkeypatch)
    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    assert round_trip(seen, EXAMPLE) == EXAMPLE


# ruamel limitation: a plain scalar that PyYAML folded over several lines (safe_dump wraps at width 80) is
# reflowed onto one line by any ruamel dump, so personal_yaml()'s default output can't round-trip byte for
# byte. Byte identity is asserted on a variant without wrapped lines; the full output must stay equal in meaning.
_NO_WRAP_FACTS = [f for f in SYNTHETIC_FACTS
                  if all(len(f"    {k}: {v}") < 80 for k, v in f.items() if isinstance(v, str))]


def test_harness_personal_yaml_round_trips_byte_identically_when_nothing_is_wrapped(personal, monkeypatch) -> None:
    text = personal_yaml(_NO_WRAP_FACTS)
    assert max(len(line) for line in text.splitlines()) < 80  # precondition: PyYAML wrapped nothing
    assert len(_NO_WRAP_FACTS) >= 4
    personal(text)
    seen = capture_yaml(monkeypatch)
    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    assert round_trip(seen, text) == text


def test_harness_personal_yaml_round_trips_with_the_same_meaning(personal, monkeypatch) -> None:
    text = personal_yaml()
    personal(text)
    seen = capture_yaml(monkeypatch)
    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    assert yaml.safe_load(round_trip(seen, text)) == yaml.safe_load(text)


# ── append ────────────────────────────────────────────────────────────────────

def test_append_only_inserts_lines_and_keeps_every_comment(personal) -> None:
    path = personal(EXAMPLE)
    saved = save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    assert saved == SavedFact(id="work_authorization_ca", replaced=None)

    old_lines, new_lines = EXAMPLE.splitlines(), path.read_text().splitlines()
    ops = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes()
    assert {op[0] for op in ops} <= {"equal", "insert"}, [op for op in ops if op[0] != "equal"]
    inserted = [line for tag, _, _, j1, j2 in ops if tag == "insert" for line in new_lines[j1:j2]]
    for line in old_lines:
        if line.lstrip().startswith("#"):
            assert line in new_lines

    # the dated comment sits right above the new item, which is indented like its siblings
    comment = "# Added from the YahBah dashboard on 2026-01-15"
    assert sum(comment in line for line in inserted) == 1
    item_at = next(i for i, line in enumerate(new_lines) if re.fullmatch(r'  - id: "?work_authorization_ca"?', line))
    comment_at = next(i for i, line in enumerate(new_lines) if comment in line)
    assert comment_at < item_at and all(not line.strip() for line in new_lines[comment_at + 1:item_at])
    assert new_lines.index("  - id: kubernetes_experience") < comment_at < new_lines.index("profile:")

    facts = raw_facts(path)
    assert [f["id"] for f in facts][:-1] == [f["id"] for f in yaml.safe_load(EXAMPLE)["facts"]]
    assert parse_yaml_fact(facts[-1]) == parse_yaml_fact(WORK_AUTH_CA)
    assert "source" not in facts[-1] or facts[-1]["source"] == "applicant_verified"


def test_a_saved_fact_is_read_by_the_next_load_facts_without_a_cache_clear(personal) -> None:
    personal(personal_yaml())
    assert "work_authorization_ca" not in load_facts(applicant(), personal_file()).facts  # primes the config cache
    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    loaded = load_facts(applicant(), personal_file()).facts["work_authorization_ca"]
    assert loaded.value is True
    assert (loaded.jurisdiction, loaded.sensitivity, loaded.source) == ("CA", "legal", "applicant_verified")


# ── replace ───────────────────────────────────────────────────────────────────

def _item_block(lines: list[str], fact_id: str) -> range:
    """Line range of one `  - id:` item in the example file, up to the next item or top-level key."""
    start = lines.index(f"  - id: {fact_id}")
    end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("  - id: ") or re.match(r"^\S", lines[i]))
    return range(start, end)


# residence is the plan's case; the others are followed (or preceded) by stand-alone comments, which ruamel
# attaches to a neighbouring item: replacing the item must not drop them.
@pytest.mark.parametrize("old_id", ["residence", "phone_country_code", "citizenship_us", "sponsorship_required_us",
                                    "kubernetes_experience"])
def test_replace_keeps_the_position_and_every_comment(personal, old_id) -> None:
    path = personal(EXAMPLE)
    old_facts = yaml.safe_load(EXAMPLE)["facts"]
    index = [f["id"] for f in old_facts].index(old_id)
    new = fact(id=f"{old_id}_ca", kind=old_facts[index]["kind"], value="Toronto, ON, Canada", jurisdiction="CA")

    saved = save_fact(personal_file(), new, replaces=old_id, today=TODAY)

    assert saved == SavedFact(id=f"{old_id}_ca", replaced=old_id)
    text = path.read_text()
    facts = raw_facts(path)
    assert [f["id"] for f in facts] == [f["id"] if i != index else f"{old_id}_ca" for i, f in enumerate(old_facts)]
    assert parse_yaml_fact(facts[index]) == new
    assert [f for i, f in enumerate(facts) if i != index] == [f for i, f in enumerate(old_facts) if i != index]
    assert comment_lines(text) == comment_lines(EXAMPLE)  # none lost, none added
    assert "Added from the YahBah dashboard" not in text

    # nothing outside the replaced item's lines changes
    old_lines, new_lines = EXAMPLE.splitlines(), text.splitlines()
    block = _item_block(old_lines, old_id)
    for tag, i1, i2, _, _ in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes():
        if tag != "equal":
            assert block.start <= i1 and i2 <= block.stop, (tag, old_lines[i1:i2])


def test_a_collision_without_replaces_is_refused_and_writes_nothing(personal) -> None:
    path = personal(EXAMPLE)
    exc = refused("fact_exists", fact(id="salary_expectation", kind="salary_expectation", value=SECRET), today=TODAY)
    assert "salary_expectation" in str(exc)
    assert_no_values(exc, SECRET, "Open to discussion")
    assert path.read_text() == EXAMPLE


@pytest.mark.parametrize("fact_id,value", [("residence", "Toronto, ON, Canada"), ("postal_code", "M5V 2T6")])
def test_a_collision_with_a_placeholder_fact_fills_it_in_place(personal, fact_id, value) -> None:
    path = personal(EXAMPLE)
    old_facts = yaml.safe_load(EXAMPLE)["facts"]
    index = [f["id"] for f in old_facts].index(fact_id)
    new = parse_yaml_fact({**old_facts[index], "value": value})

    assert save_fact(personal_file(), new, today=TODAY) == SavedFact(id=fact_id, replaced=fact_id)

    facts = raw_facts(path)
    assert [f["id"] for f in facts] == [f["id"] for f in old_facts]
    assert parse_yaml_fact(facts[index]) == new
    assert comment_lines(path.read_text()) == comment_lines(EXAMPLE)
    assert load_facts(applicant(), personal_file()).facts[fact_id].value == value


def test_renaming_onto_another_existing_id_is_refused(personal) -> None:
    path = personal(EXAMPLE)
    refused("fact_exists", fact(id="salary_expectation", kind="salary_expectation"), replaces="residence", today=TODAY)
    assert path.read_text() == EXAMPLE


@pytest.mark.parametrize("replaces,code", [("nope", "fact_not_found"), ("profile.location", "fact_not_replaceable")])
def test_replaces_must_name_a_yaml_fact(personal, replaces, code) -> None:
    path = personal(EXAMPLE)
    exc = refused(code, fact(value=SECRET), replaces=replaces, today=TODAY)
    assert_no_values(exc, SECRET)
    assert path.read_text() == EXAMPLE


# ── values ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", ["", "TODO", "<city>", "Your answer"])
def test_placeholder_values_are_refused(personal, value) -> None:
    path = personal(EXAMPLE)
    refused("placeholder_value", fact(value=value), today=TODAY)
    assert path.read_text() == EXAMPLE


def test_a_number_fact_of_zero_is_saved_and_used(personal) -> None:
    path = personal(personal_yaml())
    zero = fact(id="kubernetes_years", kind="technology_experience_years", data_type="number", value=0,
                description="Years of professional Kubernetes experience")
    assert save_fact(personal_file(), zero, today=TODAY) == SavedFact(id="kubernetes_years", replaced=None)
    assert raw_facts(path)[-1]["value"] == 0
    catalog = load_facts(applicant(), personal_file())
    assert catalog.facts["kubernetes_years"].value == 0
    assert "kubernetes_years" not in catalog.placeholders


# PyYAML reads YAML 1.1: unquoted, these would come back as a bool, a date or an octal number.
@pytest.mark.parametrize("value", ["Yes", "no", "on", "2026-01-15", "010", "null", "~", "1e3",
                                   "a # not a comment", "key: value", "Zürich", "'quoted'"])
def test_text_values_read_back_exactly_as_strings(personal, value) -> None:
    path = personal(EXAMPLE)
    save_fact(personal_file(), fact(value=value), today=TODAY)
    raw = raw_facts(path)[-1]["value"]
    assert isinstance(raw, str) and raw == value
    assert load_facts(applicant(), personal_file()).facts["new_fact"].value == value


def test_list_values_are_quoted_item_by_item(personal) -> None:
    path = personal(EXAMPLE)
    values = ["Yes", "off", "2026-01-15", "010", "English"]
    save_fact(personal_file(), fact(data_type="list", value=values), today=TODAY)
    assert raw_facts(path)[-1]["value"] == values
    assert load_facts(applicant(), personal_file()).facts["new_fact"].value == values


def test_a_multiline_value_is_written_as_a_literal_block(personal) -> None:
    path = personal(EXAMPLE)
    value = "First line of the answer.\nSecond line: with a colon.\n  Indented third line"
    save_fact(personal_file(), fact(value=value), today=TODAY)
    text = path.read_text()
    assert re.search(r"^ +value: \|[-+]?\d?$", text, re.MULTILINE), text[-400:]
    assert parse_yaml_fact(raw_facts(path)[-1]).value == value
    assert load_facts(applicant(), personal_file()).facts["new_fact"].value == value


# ── the file ──────────────────────────────────────────────────────────────────

def test_a_missing_file_is_refused_and_never_created(personal) -> None:
    path = personal(EXAMPLE)
    path.unlink()
    refused("facts_file_missing", fact(), today=TODAY)
    assert not path.exists()
    assert leftovers(path.parent) == []


_UNCLOSED_QUOTE = f"""facts:
  - id: secret_thing
    value: "{SECRET}
    kind: k
    description: d
"""


@pytest.mark.parametrize("text,expect", [
    (personal_yaml() + "known_answers:\n  foo: bar\n", "known_answers"),
    (_UNCLOSED_QUOTE, "line 3"),
    ("- just\n- a list\n", None),
    (f"facts:\n  - id: Bad-Id\n    kind: k\n    value: {SECRET}\n    description: d\n", "facts[0].id"),
    (f"facts:\n  - id: a\n    kind: k\n    value: {SECRET}\n    description: d\n"
     f"  - id: a\n    kind: k\n    value: other\n    description: d\n", "duplicate"),
    ("facts:\n  id: not_a_list\n", None),
], ids=["legacy_known_answers", "unclosed_quote", "top_level_list", "invalid_fact", "duplicate_id", "facts_mapping"])
def test_an_invalid_file_is_refused_without_quoting_it(personal, text, expect) -> None:
    path = personal(text)
    exc = refused("facts_file_invalid", fact(), today=TODAY)
    if expect:
        assert expect in str(exc), str(exc)
    assert_no_values(exc, SECRET)
    assert path.read_text() == text


_PROFILE = "profile:\n  full_name: Jane Q Doe\n  skills:\n    - Python\n    - Kafka\n"


@pytest.mark.parametrize("text", [_PROFILE, "facts:\n" + _PROFILE, "facts: []\n" + _PROFILE, "",
                                  "# only a comment\n"],
                         ids=["no_facts_key", "null_facts", "empty_flow_list", "empty_file", "comment_only"])
def test_a_missing_or_empty_facts_list_gets_the_one_fact(personal, text) -> None:
    path = personal(text)
    new = parse_yaml_fact(WORK_AUTH_CA)
    assert save_fact(personal_file(), new, today=TODAY) == SavedFact(id="work_authorization_ca", replaced=None)
    data = yaml.safe_load(path.read_text())
    assert [parse_yaml_fact(f) for f in data["facts"]] == [new]
    assert data.get("profile") == (yaml.safe_load(text) or {}).get("profile")
    assert comment_lines(text) == [c for c in comment_lines(path.read_text()) if "YahBah dashboard" not in c]
    assert load_facts(applicant(), personal_file()).facts["work_authorization_ca"].value is True


def test_a_symlinked_file_rewrites_the_target_and_keeps_the_link(personal, tmp_path) -> None:
    link = personal(EXAMPLE)
    target = tmp_path / "elsewhere" / "personal.yaml"
    target.parent.mkdir()
    target.write_text(EXAMPLE)
    link.unlink()
    link.symlink_to(target)
    load_personal_config.cache_clear()

    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)

    assert link.is_symlink() and Path(os.readlink(link)) == target
    assert raw_facts(target)[-1]["id"] == "work_authorization_ca"
    assert leftovers(link.parent) == [] and leftovers(target.parent) == []


def test_the_file_mode_is_kept(personal) -> None:
    path = personal(EXAMPLE)
    path.chmod(0o600)
    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_failed_replace_leaves_the_file_and_no_temp_file(personal, monkeypatch) -> None:
    path = personal(EXAMPLE)

    def boom(*args, **kwargs):
        raise OSError(errno.EIO, "simulated I/O error")

    monkeypatch.setattr(os, "replace", boom)
    refused("facts_write_failed", parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    assert path.read_text() == EXAMPLE
    assert leftovers(path.parent) == []


def test_an_outside_edit_during_the_save_wins(personal, monkeypatch) -> None:
    path = personal(EXAMPLE)
    outside = EXAMPLE + "# edited by hand while the dashboard was saving\n"
    real = facts_file._render

    def render_then_edit(y, doc):
        out = real(y, doc)
        path.write_text(outside)
        return out

    monkeypatch.setattr(facts_file, "_render", render_then_edit)
    refused("facts_file_changed", parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    assert path.read_text() == outside
    assert leftovers(path.parent) == []


def _drop_profile(doc) -> None:
    del doc["profile"]


def _change_other_fact(doc) -> None:
    doc["facts"][0]["value"] = "Changed by a bad render"


def _drop_other_fact(doc) -> None:
    del doc["facts"][1]


@pytest.mark.parametrize("corrupt", [_drop_profile, _change_other_fact, _drop_other_fact])
def test_the_semantic_guard_refuses_a_render_that_changes_anything_else(personal, monkeypatch, corrupt) -> None:
    path = personal(EXAMPLE)
    real = facts_file._render

    def bad_render(y, doc):
        corrupt(doc)
        return real(y, doc)

    monkeypatch.setattr(facts_file, "_render", bad_render)
    refused("facts_write_failed", parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    assert path.read_text() == EXAMPLE
    assert leftovers(path.parent) == []


def test_concurrent_saves_of_distinct_ids_all_land(personal) -> None:
    path = personal(personal_yaml())
    ids = [f"concurrent_fact_{i}" for i in range(8)]
    barrier = threading.Barrier(len(ids))
    errors: list[BaseException] = []

    def save(fact_id: str) -> None:
        barrier.wait()
        try:
            save_fact(personal_file(), fact(id=fact_id), today=TODAY)
        except BaseException as exc:  # reported below
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(i,)) for i in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    stored = [f["id"] for f in raw_facts(path)]
    assert set(ids) <= set(stored) and len(stored) == len(set(stored)) == len(SYNTHETIC_FACTS) + len(ids)
    assert leftovers(path.parent) == []


# ── shared by list, delete and profile ────────────────────────────────────────

EXAMPLE_DATA = yaml.safe_load(EXAMPLE)
EXAMPLE_FACTS = EXAMPLE_DATA["facts"]


def refused_by(code: str, fn, *args, **kwargs) -> FactWriteRefused:
    """fn (a facts_file function) on the fixture's file refuses with `code`."""
    with pytest.raises(FactWriteRefused) as info:
        fn(personal_file(), *args, **kwargs)
    assert info.value.code == code, (info.value.code, str(info.value))
    return info.value


def _corrupting_render(monkeypatch, corrupt) -> None:
    real = facts_file._render

    def bad_render(y, doc):
        corrupt(doc)
        return real(y, doc)

    monkeypatch.setattr(facts_file, "_render", bad_render)


def _failing_replace(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise OSError(errno.EIO, "simulated I/O error")

    monkeypatch.setattr(os, "replace", boom)


# ── list_facts ────────────────────────────────────────────────────────────────

def test_list_facts_is_every_yaml_fact_in_file_order_with_the_placeholder_ids(personal) -> None:
    path = personal(EXAMPLE)
    records, placeholders = list_facts(personal_file())
    assert [r["id"] for r in records] == [f["id"] for f in EXAMPLE_FACTS]
    assert records == [parse_yaml_fact(f).model_dump() for f in EXAMPLE_FACTS]  # values included, legal/eeo too
    assert list(placeholders) == validate_yaml_facts(EXAMPLE_FACTS)[1]
    assert {"residence", "postal_code"} <= set(placeholders)
    assert not any(r["id"].startswith("profile.") for r in records)
    assert path.read_text() == EXAMPLE


def test_list_facts_reads_a_save_without_a_cache_clear(personal) -> None:
    personal(personal_yaml())
    assert "work_authorization_ca" not in [r["id"] for r in list_facts(personal_file())[0]]
    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    records, placeholders = list_facts(personal_file())
    assert records[-1] == parse_yaml_fact(WORK_AUTH_CA).model_dump()
    assert list(placeholders) == []


@pytest.mark.parametrize("text", [_PROFILE, "facts: []\n" + _PROFILE, "", "# only a comment\n"],
                         ids=["no_facts_key", "empty_flow_list", "empty_file", "comment_only"])
def test_list_facts_of_a_file_without_facts_is_empty(personal, text) -> None:
    personal(text)
    records, placeholders = list_facts(personal_file())
    assert (records, list(placeholders)) == ([], [])


def test_list_facts_refuses_a_missing_file_without_creating_it(personal) -> None:
    path = personal(EXAMPLE)
    path.unlink()
    refused_by("facts_file_missing", list_facts)
    assert not path.exists()


@pytest.mark.parametrize("text", [_UNCLOSED_QUOTE, personal_yaml() + "known_answers:\n  foo: bar\n",
                                  f"facts:\n  - id: Bad-Id\n    kind: k\n    value: {SECRET}\n    description: d\n"],
                         ids=["unclosed_quote", "legacy_known_answers", "invalid_fact"])
def test_list_facts_refuses_an_invalid_file_without_quoting_it(personal, text) -> None:
    path = personal(text)
    assert_no_values(refused_by("facts_file_invalid", list_facts), SECRET)
    assert path.read_text() == text


# ── delete_fact ───────────────────────────────────────────────────────────────

def _items(lines: list[str]) -> list[tuple[str, int, int, int]]:
    """(id, start, end, next_start) of each `  - id:` item of an example-style file: its first line, its last
    line that is neither blank nor a comment, and the first line of the next item or top-level key."""
    out = []
    for start in (i for i, line in enumerate(lines) if line.startswith("  - id: ")):
        nxt = next((i for i in range(start + 1, len(lines))
                    if lines[i].startswith("  - id: ") or re.match(r"^\S", lines[i])), len(lines))
        end = max(i for i in range(start, nxt) if lines[i].strip() and not lines[i].lstrip().startswith("#"))
        out.append((lines[start].removeprefix("  - id: ").strip('"'), start, end, nxt))
    return out


def _expected_after_delete(text: str, fact_id: str) -> str:
    """`text` with `fact_id` deleted the way delete_fact deletes: the item goes with the blank lines and comments
    directly above it (they introduce it, like the dashboard's dated comment); those below it introduce the next
    item and stay. The first item has nothing above it: the gap below it goes instead."""
    lines = text.splitlines()
    items = _items(lines)
    k = [item[0] for item in items].index(fact_id)
    _, start, end, nxt = items[k]
    kept = lines[:start] + lines[nxt:] if k == 0 else lines[:items[k - 1][2] + 1] + lines[end + 1:]
    return "\n".join(kept) + "\n"


@pytest.mark.parametrize("fact_id", [f["id"] for f in EXAMPLE_FACTS])
def test_delete_removes_exactly_the_item_and_keeps_everything_else(personal, fact_id) -> None:
    path = personal(EXAMPLE)
    assert delete_fact(personal_file(), fact_id) is None
    text = path.read_text()
    expected = {**EXAMPLE_DATA, "facts": [f for f in EXAMPLE_FACTS if f["id"] != fact_id]}
    assert yaml.safe_load(text) == expected
    old_lines, new_lines = EXAMPLE.splitlines(), text.splitlines()
    ops = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes()
    assert {op[0] for op in ops} <= {"equal", "delete"}, [op for op in ops if op[0] != "equal"]
    assert text == _expected_after_delete(EXAMPLE, fact_id)
    assert leftovers(path.parent) == []


def test_deleting_an_item_keeps_the_comment_block_below_it(personal) -> None:
    """The plan's case: the commented-out DE example stays between work_authorization_us and referral_source."""
    path = personal(EXAMPLE)
    delete_fact(personal_file(), "sponsorship_required_us")
    lines = path.read_text().splitlines()
    at = lines.index("  # Another country gets its own facts, e.g.:")
    assert lines[at - 2:at] == ["    guidance: current authorization in the US only", ""]
    assert lines[at + 8:at + 11] == ["  #   guidance: current authorization in Germany only", "", "  - id: referral_source"]
    assert comment_lines(path.read_text()) == comment_lines(EXAMPLE)


def test_deleting_a_dashboard_fact_takes_its_dated_comment_and_restores_the_file(personal) -> None:
    path = personal(EXAMPLE)
    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    assert "Added from the YahBah dashboard" in path.read_text()
    delete_fact(personal_file(), "work_authorization_ca")
    assert path.read_text() == EXAMPLE


def test_deleting_one_of_two_dashboard_facts_leaves_the_other_as_if_saved_alone(personal) -> None:
    path = personal(EXAMPLE)
    save_fact(personal_file(), fact(id="only_this_one"), today=TODAY)
    alone = path.read_text()
    path.write_text(EXAMPLE)
    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    save_fact(personal_file(), fact(id="only_this_one"), today=TODAY)
    delete_fact(personal_file(), "work_authorization_ca")
    assert path.read_text() == alone


def test_a_deleted_fact_is_gone_from_the_next_load_facts_without_a_cache_clear(personal) -> None:
    personal(personal_yaml())
    assert "relocation" in load_facts(applicant(), personal_file()).facts  # primes the config cache
    delete_fact(personal_file(), "relocation")
    assert "relocation" not in load_facts(applicant(), personal_file()).facts
    assert "relocation" not in [r["id"] for r in list_facts(personal_file())[0]]


def test_deleting_the_only_fact_leaves_an_empty_list_that_takes_new_facts(personal) -> None:
    path = personal("facts:\n  - id: only_fact\n    kind: k\n    value: v\n    description: d\n" + _PROFILE)
    delete_fact(personal_file(), "only_fact")
    data = yaml.safe_load(path.read_text())
    assert (data.get("facts") or []) == [] and data["profile"] == yaml.safe_load(_PROFILE)["profile"]
    assert list_facts(personal_file())[0] == []
    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    assert [f["id"] for f in raw_facts(path)] == ["work_authorization_ca"]


@pytest.mark.parametrize("fact_id,code", [("nope", "fact_not_found"), ("profile.location", "fact_not_replaceable"),
                                          ("profile.email", "fact_not_replaceable")])
def test_delete_refuses_what_is_not_a_yaml_fact_and_writes_nothing(personal, fact_id, code) -> None:
    path = personal(EXAMPLE)
    refused_by(code, delete_fact, fact_id)
    assert path.read_text() == EXAMPLE
    assert leftovers(path.parent) == []


def test_delete_refuses_a_missing_file_without_creating_it(personal) -> None:
    path = personal(EXAMPLE)
    path.unlink()
    refused_by("facts_file_missing", delete_fact, "residence")
    assert not path.exists() and leftovers(path.parent) == []


def test_delete_refuses_an_invalid_file_without_quoting_it(personal) -> None:
    path = personal(_UNCLOSED_QUOTE)
    assert_no_values(refused_by("facts_file_invalid", delete_fact, "secret_thing"), SECRET)
    assert path.read_text() == _UNCLOSED_QUOTE


@pytest.mark.parametrize("corrupt", [_drop_profile, _change_other_fact, _drop_other_fact])
def test_the_delete_guard_refuses_a_render_that_changes_anything_else(personal, monkeypatch, corrupt) -> None:
    path = personal(EXAMPLE)
    _corrupting_render(monkeypatch, corrupt)
    refused_by("facts_write_failed", delete_fact, "residence")
    assert path.read_text() == EXAMPLE
    assert leftovers(path.parent) == []


def test_a_failed_replace_on_delete_leaves_the_file_and_no_temp_file(personal, monkeypatch) -> None:
    path = personal(EXAMPLE)
    _failing_replace(monkeypatch)
    refused_by("facts_write_failed", delete_fact, "residence")
    assert path.read_text() == EXAMPLE
    assert leftovers(path.parent) == []


def test_an_outside_edit_during_a_delete_wins(personal, monkeypatch) -> None:
    path = personal(EXAMPLE)
    outside = EXAMPLE + "# edited by hand while the dashboard was deleting\n"
    real = facts_file._render

    def render_then_edit(y, doc):
        out = real(y, doc)
        path.write_text(outside)
        return out

    monkeypatch.setattr(facts_file, "_render", render_then_edit)
    refused_by("facts_file_changed", delete_fact, "residence")
    assert path.read_text() == outside
    assert leftovers(path.parent) == []


# ── read_profile ──────────────────────────────────────────────────────────────

def test_read_profile_is_the_yaml_profile_and_the_personal_cover_letter_prompt(personal) -> None:
    path = personal(EXAMPLE)
    assert read_profile(personal_file()) == (EXAMPLE_DATA["profile"], EXAMPLE_DATA["prompts"]["cover_letter"])
    assert path.read_text() == EXAMPLE


@pytest.mark.parametrize("text,expected", [
    (personal_yaml(), (yaml.safe_load(personal_yaml())["profile"], "")),
    ("profile:\n  full_name: Jane Q Doe\n", ({"full_name": "Jane Q Doe"}, "")),
    ("prompts:\n  greeting: Hello\nprofile:\n  full_name: Jane Q Doe\n", ({"full_name": "Jane Q Doe"}, "")),
    ("facts: []\n", (None, "")),
    ("", (None, "")),
    ("prompts:\n  cover_letter: |\n    Be brief.\n", (None, "Be brief.\n")),
], ids=["no_resume_path", "name_only", "other_prompt", "no_profile", "empty_file", "prompt_only"])
def test_read_profile_returns_an_incomplete_or_absent_profile_as_is(personal, text, expected) -> None:
    personal(text)
    assert read_profile(personal_file()) == expected


@pytest.mark.parametrize("text", ["profile:\n  - Jane\n", "profile: Jane Q Doe\n"], ids=["list", "scalar"])
def test_read_profile_refuses_a_profile_that_is_not_a_mapping(personal, text) -> None:
    personal(text)
    exc = refused_by("facts_file_invalid", read_profile)
    assert "profile" in str(exc) and "Jane" not in str(exc)


def test_read_profile_refuses_a_missing_file(personal) -> None:
    path = personal(EXAMPLE)
    path.unlink()
    refused_by("facts_file_missing", read_profile)
    assert not path.exists()


# ── save_profile ──────────────────────────────────────────────────────────────

# A validated ProfileUpdate dump without cover_letter_prompt (routes/profile.py), in field order.
PROFILE = {
    "full_name": "Jane Q Doe", "email": "jane.doe@example.test", "phone": "+1 617 555 0100",
    "location": "Boston, MA", "linkedin_url": "https://www.linkedin.com/in/jane-doe-example", "github_url": None,
    "portfolio_url": None, "resume_path": "/harness/jane/resume.pdf", "years_of_experience": 7,
    "skills": ["Python", "Kafka", "PostgreSQL"],
    "work_experience": [
        {"title": "Software Engineer", "company": "Acme Data", "location": "Boston, MA", "duration": "2019 - now",
         "use_in_custom_prompts": True, "summary": "Built a Kafka ingestion service.\nLed the move to Airflow.\n"},
        {"title": "Intern", "company": "Beta Labs", "location": "", "duration": "Summer 2018",
         "use_in_custom_prompts": False, "summary": ""},
    ],
    "education": [{"school": "Example State University", "degree_type": "Bachelor of Science",
                   "discipline": "Computer Science", "start_month": "September", "start_year": "2013",
                   "end_month": "May", "end_year": "2017", "gpa": ""}],
    "bio": "Data engineer who likes queues.",
    "cover_letter_filename": "Jane Q Doe Cover Letter.pdf",
}
NEW_PROMPT = "Write a short cover letter.\nName the company in the first line.\n"


def _top_block(lines: list[str], key: str) -> range:
    """Lines of a top-level `key:` block, up to the next line at column 0 (key or comment)."""
    start = lines.index(f"{key}:")
    return range(start, next((i for i in range(start + 1, len(lines)) if lines[i] and not lines[i][0].isspace()),
                             len(lines)))


def _changes_outside(old_text: str, new_text: str, *keys: str) -> list:
    old_lines, new_lines = old_text.splitlines(), new_text.splitlines()
    blocks = [_top_block(old_lines, k) for k in keys]
    return [(tag, old_lines[i1:i2], new_lines[j1:j2])
            for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes()
            if tag != "equal" and not any(b.start <= i1 and i2 <= b.stop for b in blocks)]


def test_save_profile_rewrites_only_the_profile_and_prompt_blocks(personal) -> None:
    path = personal(EXAMPLE)
    assert save_profile(personal_file(), PROFILE, NEW_PROMPT) is None
    text = path.read_text()
    assert _changes_outside(EXAMPLE, text, "prompts", "profile") == []
    assert comment_lines(text) == comment_lines(EXAMPLE)
    data = yaml.safe_load(text)
    assert data == {**EXAMPLE_DATA, "profile": PROFILE, "prompts": {"cover_letter": NEW_PROMPT}}
    assert list(data["profile"]) == list(EXAMPLE_DATA["profile"])  # keys keep their place in the file
    assert read_profile(personal_file()) == (PROFILE, NEW_PROMPT)
    config = load_personal_config(personal_file())  # what runs read (no cache clear)
    assert (config["profile"], config["prompts"]["cover_letter"]) == (PROFILE, NEW_PROMPT)
    assert leftovers(path.parent) == []


def test_saving_the_same_profile_again_changes_no_byte(personal) -> None:
    path = personal(EXAMPLE)
    save_profile(personal_file(), PROFILE, NEW_PROMPT)
    first = path.read_text()
    save_profile(personal_file(), PROFILE, NEW_PROMPT)
    assert path.read_text() == first


def test_a_prompt_without_a_final_newline_reads_back_the_same(personal) -> None:
    path = personal(EXAMPLE)
    save_profile(personal_file(), PROFILE, "Be brief.\nNo bullet points.")
    prompt = yaml.safe_load(path.read_text())["prompts"]["cover_letter"]
    assert prompt.rstrip("\n") == "Be brief.\nNo bullet points."


def test_an_empty_prompt_removes_the_personal_prompt_and_the_shipped_default_applies(personal) -> None:
    path = personal(EXAMPLE)
    save_profile(personal_file(), PROFILE, "")
    text = path.read_text()
    data = yaml.safe_load(text)
    assert "prompts" not in data and data["facts"] == EXAMPLE_FACTS and data["profile"] == PROFILE
    assert comment_lines(text) == comment_lines(EXAMPLE)  # the facts: header comment survives the removal
    assert _changes_outside(EXAMPLE, text, "prompts", "profile") == []
    shipped = yaml.safe_load(Path(settings.prompts_path).read_text())["prompts"]["cover_letter"]
    assert load_personal_config(personal_file())["prompts"]["cover_letter"] == shipped
    assert read_profile(personal_file()) == (PROFILE, "")


_OTHER_PROMPTS = "prompts:\n  # my own style\n  greeting: Hello\n  cover_letter: |\n    Old prompt.\n"


@pytest.mark.parametrize("prompt,expected", [("", {"greeting": "Hello"}),
                                             (NEW_PROMPT, {"greeting": "Hello", "cover_letter": NEW_PROMPT})],
                         ids=["removed", "replaced"])
def test_other_prompts_are_kept(personal, prompt, expected) -> None:
    path = personal(_OTHER_PROMPTS + personal_yaml())
    save_profile(personal_file(), PROFILE, prompt)
    text = path.read_text()
    assert yaml.safe_load(text)["prompts"] == expected
    assert "  # my own style" in text.splitlines()
    assert raw_facts(path) == SYNTHETIC_FACTS


@pytest.mark.parametrize("old_value,others,expected", [('""', "  greeting: Hello\n", {"greeting": "Hello"}),
                                                       ("null", "  greeting: Hello\n", {"greeting": "Hello"}),
                                                       ('""', "", None)],
                         ids=["empty_with_other", "null_with_other", "empty_alone"])
def test_an_already_empty_prompt_is_removed_when_saving_without_one(personal, old_value, others, expected) -> None:
    path = personal(f"prompts:\n{others}  cover_letter: {old_value}\n" + personal_yaml())
    save_profile(personal_file(), PROFILE, "")
    assert yaml.safe_load(path.read_text()).get("prompts") == expected
    assert raw_facts(path) == SYNTHETIC_FACTS


def test_a_file_without_a_profile_gains_one_at_the_end(personal) -> None:
    text = yaml.safe_dump({"facts": _NO_WRAP_FACTS}, sort_keys=False)  # (wrapped lines reflow: see above)
    path = personal(text)
    save_profile(personal_file(), PROFILE, "")
    new = path.read_text()
    assert new.startswith(text)
    assert yaml.safe_load(new) == {"facts": _NO_WRAP_FACTS, "profile": PROFILE}


def test_a_file_without_prompts_gains_the_prompt(personal) -> None:
    path = personal(personal_yaml())
    save_profile(personal_file(), PROFILE, NEW_PROMPT)
    data = yaml.safe_load(path.read_text())
    assert data == {"prompts": {"cover_letter": NEW_PROMPT}, "facts": SYNTHETIC_FACTS, "profile": PROFILE}
    assert load_personal_config(personal_file())["prompts"]["cover_letter"] == NEW_PROMPT


# PyYAML reads YAML 1.1: unquoted, these would come back as a bool, an octal number, a date, null or a float.
_TRICKY = {**PROFILE, "full_name": "Yes", "phone": "010", "location": "2026-01-15", "email": "a # b@example.test",
           "skills": ["on", "null", "1e3", "~", "key: value", "Zürich"],
           "work_experience": [{**PROFILE["work_experience"][0], "duration": "2019",
                                "summary": "Built X.\n  - an indented bullet\nLast line without a newline"}],
           "education": [{**PROFILE["education"][0], "start_year": "2013", "end_year": "0017", "gpa": "3.70"}],
           "bio": "Two lines\nof bio\n", "linkedin_url": None, "years_of_experience": 0}


def test_profile_values_read_back_exactly(personal) -> None:
    path = personal(EXAMPLE)
    save_profile(personal_file(), _TRICKY, "")
    assert yaml.safe_load(path.read_text())["profile"] == _TRICKY
    assert load_personal_config(personal_file())["profile"] == _TRICKY


# Text a user pastes into the prompt, summary or bio boxes: each must read back exactly (the guard refuses
# anything else, which the user would see as a failed save).
@pytest.mark.parametrize("value", [
    "Para one.\n\nPara two.\n\n", "  Indented first line\nsecond", "\nStarts with a newline", "Windows\r\nlines\r\n",
    "Tab\tinside\nand a second line", "---\nlooks like a document start\n...", "# a heading\n- a bullet\nkey: value",
    "\"quoted\" and 'single'", "Ünïcödé — dashes “quotes”\n", "trailing spaces   \nline two   ", "x" * 300,
    "emoji 🙂 and a NBSP\u00a0here",
], ids=["blank_lines", "leading_indent", "leading_newline", "crlf", "tab", "doc_markers", "markdown",
        "quotes", "unicode", "trailing_spaces", "long_line", "emoji_nbsp"])
def test_pasted_text_reads_back_exactly(personal, value) -> None:
    path = personal(EXAMPLE)
    profile = {**PROFILE, "bio": value,
               "work_experience": [{**PROFILE["work_experience"][0], "summary": value}]}
    save_profile(personal_file(), profile, value)
    data = yaml.safe_load(path.read_text())
    assert data["profile"] == profile
    assert data["prompts"]["cover_letter"] == value


_COMMENTED = """facts: []
profile:
  # Name as on the resume
  full_name: "Old Name"  # keep me
  email: "old@example.test"
  phone: "+1 617 555 0100"
  location: "Boston, MA"
  linkedin_url: null
  github_url: null
  portfolio_url: null
  resume_path: "/harness/old.pdf"
  years_of_experience: 3
  # Skills, most relevant first
  skills:
    - Python
  # Newest role first
  work_experience:
    - title: "Old Title"
      company: "Old Co"
      duration: "2015 - 2019"
  # Degrees
  education:
    - school: "Old University"
  # Shown on some forms
  bio: "Old bio"
  nickname: "Janey"
  cover_letter_filename: "old.pdf"
# trailing note
"""


def test_comments_on_profile_keys_are_kept_and_unknown_keys_dropped(personal) -> None:
    path = personal(_COMMENTED)
    save_profile(personal_file(), PROFILE, "")
    text = path.read_text()
    assert yaml.safe_load(text) == {"facts": [], "profile": PROFILE}  # nickname is not a profile field
    assert comment_lines(text) == comment_lines(_COMMENTED)
    lines = text.splitlines()
    for comment, key in [("# Skills, most relevant first", "skills:"), ("# Newest role first", "work_experience:"),
                         ("# Degrees", "education:"), ("# Shown on some forms", "bio:")]:
        at = lines.index(f"  {comment}")
        assert lines[at + 1].startswith(f"  {key}"), (comment, lines[at:at + 2])
    assert re.search(r"^  full_name: .*# keep me$", text, re.MULTILINE), text
    assert "Old" not in text and "Janey" not in text


def test_facts_still_save_and_delete_after_a_profile_save(personal) -> None:
    path = personal(EXAMPLE)
    save_profile(personal_file(), PROFILE, NEW_PROMPT)
    before = list_facts(personal_file())
    save_fact(personal_file(), parse_yaml_fact(WORK_AUTH_CA), today=TODAY)
    delete_fact(personal_file(), "work_authorization_ca")
    assert list_facts(personal_file()) == before
    assert yaml.safe_load(path.read_text())["profile"] == PROFILE


def _drop_facts(doc) -> None:
    del doc["facts"]


def _change_profile(doc) -> None:
    doc["profile"]["full_name"] = "Someone Else"


def _change_prompt(doc) -> None:
    doc["prompts"]["cover_letter"] = "Not the planned prompt\n"


@pytest.mark.parametrize("corrupt", [_drop_facts, _change_other_fact, _drop_other_fact, _change_profile,
                                     _change_prompt])
def test_the_profile_guard_refuses_a_render_that_is_not_the_planned_edit(personal, monkeypatch, corrupt) -> None:
    path = personal(EXAMPLE)
    _corrupting_render(monkeypatch, corrupt)
    exc = refused_by("facts_write_failed", save_profile, PROFILE, NEW_PROMPT)
    assert_no_values(exc, PROFILE["full_name"], PROFILE["email"], PROFILE["phone"], "Someone Else")
    assert path.read_text() == EXAMPLE
    assert leftovers(path.parent) == []


def test_save_profile_refuses_a_missing_file_without_creating_it(personal) -> None:
    path = personal(EXAMPLE)
    path.unlink()
    refused_by("facts_file_missing", save_profile, PROFILE, NEW_PROMPT)
    assert not path.exists() and leftovers(path.parent) == []


@pytest.mark.parametrize("text", [_UNCLOSED_QUOTE, personal_yaml() + "known_answers:\n  foo: bar\n",
                                  "facts:\n  id: not_a_list\n"], ids=["unclosed_quote", "legacy", "facts_mapping"])
def test_save_profile_refuses_an_invalid_file(personal, text) -> None:
    path = personal(text)
    assert_no_values(refused_by("facts_file_invalid", save_profile, PROFILE, NEW_PROMPT), SECRET)
    assert path.read_text() == text


def test_a_failed_replace_on_profile_save_leaves_the_file_and_no_temp_file(personal, monkeypatch) -> None:
    path = personal(EXAMPLE)
    _failing_replace(monkeypatch)
    refused_by("facts_write_failed", save_profile, PROFILE, NEW_PROMPT)
    assert path.read_text() == EXAMPLE
    assert leftovers(path.parent) == []


def test_an_outside_edit_during_a_profile_save_wins(personal, monkeypatch) -> None:
    path = personal(EXAMPLE)
    outside = EXAMPLE + "# edited by hand while the dashboard was saving\n"
    real = facts_file._render

    def render_then_edit(y, doc):
        out = real(y, doc)
        path.write_text(outside)
        return out

    monkeypatch.setattr(facts_file, "_render", render_then_edit)
    refused_by("facts_file_changed", save_profile, PROFILE, NEW_PROMPT)
    assert path.read_text() == outside


def test_a_profile_save_and_fact_saves_at_once_all_land(personal) -> None:
    path = personal(personal_yaml())
    ids = [f"concurrent_fact_{i}" for i in range(4)]
    barrier = threading.Barrier(len(ids) + 1)
    errors: list[BaseException] = []

    def run(fn, *args, **kwargs) -> None:
        barrier.wait()
        try:
            fn(personal_file(), *args, **kwargs)
        except BaseException as exc:  # reported below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(save_fact, fact(id=i)), kwargs={"today": TODAY}) for i in ids]
    threads.append(threading.Thread(target=run, args=(save_profile, PROFILE, NEW_PROMPT)))
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    data = yaml.safe_load(path.read_text())
    stored = [f["id"] for f in data["facts"]]
    assert set(ids) <= set(stored) and len(stored) == len(set(stored)) == len(SYNTHETIC_FACTS) + len(ids)
    assert data["profile"] == PROFILE and data["prompts"] == {"cover_letter": NEW_PROMPT}
