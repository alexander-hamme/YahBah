"""
Edits a user's config/users/<slug>/personal.yaml from the dashboard: one applicant-verified fact in the
`facts:` list (save, replace, delete), the `profile:` section and `prompts.cover_letter` (the Profile page).
Every function takes the file's path (yahbah.config.personal_path(slug)).

The file is the applicant's: it is edited in place, keeping every comment, quote style and the order of
everything else (ruamel.yaml round trip), then checked with the same reader runs use (PyYAML +
yahbah.llm.facts validation) before it atomically replaces the original. A save never creates the file,
never touches a file it can't validate or rewrite exactly, and refuses if the file changed while saving.
Runs pick the change up on their next load (load_personal_config reloads on a changed mtime/size).

Comments: a deleted fact's own dashboard stamp ("Added from the YahBah dashboard on ...") goes with it;
every other comment line around it is kept. A profile save rewrites only the profile keys whose value
changed; a changed `work_experience`/`education`/`skills` list is rebuilt, which drops comments *inside*
that list. Comments on the profile's keys, between them and everywhere else are kept.

Messages and logs name fields, ids and line numbers, never a value.
"""
import os
import re
import stat
import tempfile
import threading
from dataclasses import dataclass
from datetime import date
from io import StringIO
from pathlib import Path
from typing import Any

import yaml
from loguru import logger
from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import CommentMark, YAMLError as RuamelYAMLError
from ruamel.yaml.representer import RoundTripRepresenter
from ruamel.yaml.scalarstring import DoubleQuotedScalarString, FoldedScalarString, LiteralScalarString
from ruamel.yaml.tokens import CommentToken

from yahbah.config import PROJECT_ROOT
from yahbah.llm.facts import (_LEGACY_KNOWN_ANSWERS, Fact, FactsConfigError, is_placeholder, parse_yaml_fact,
                              validate_yaml_facts)

__all__ = ["FactWriteRefused", "SavedFact", "delete_fact", "list_facts", "read_profile", "save_fact", "save_profile"]

_LOCK = threading.Lock()  # one save at a time in this process (the API is the only writer)
# The first block sequence under a top-level key, `facts:` preferred: its dash column is the file's style.
_FACTS_SEQ = re.compile(r"^facts:[ \t]*\n(?:[ \t]*(?:#[^\n]*)?\n)*( *)- ", re.MULTILINE)
_ANY_SEQ = re.compile(r"^[^\s#][^\n]*:[ \t]*\n(?:[ \t]*(?:#[^\n]*)?\n)*( *)- ", re.MULTILINE)


class FactWriteRefused(Exception):
    """The fact was not saved. `code` is the API error code (routes/facts.py maps it to a status)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SavedFact:
    id: str
    replaced: str | None


class _Representer(RoundTripRepresenter):
    """Round-trip representer that writes a null as `null` (ruamel writes an empty value)."""


_Representer.add_representer(
    type(None), lambda r, _: r.represent_scalar("tag:yaml.org,2002:null", "null"))


def _line(exc: Exception) -> str:
    """ " (line N)" for a YAML error, from its marks only: the message itself can quote the file."""
    problem, context = getattr(exc, "problem_mark", None), getattr(exc, "context_mark", None)
    # A scanner error's context is where the bad token starts (an unclosed quote); a parser error's
    # context is the enclosing collection, so the problem mark is the better line there.
    scanner = type(exc).__name__ == "ScannerError"
    mark = (context or problem) if scanner else (problem or context)
    return f" (line {mark.line + 1})" if mark is not None else ""


def _round_trip(text: str) -> tuple[YAML, Any]:
    """The round-trip YAML object configured for this file's style, and the loaded document."""
    y = YAML(typ="rt")
    y.Representer = _Representer
    y.preserve_quotes = True
    y.width = 4096
    found = _FACTS_SEQ.search(text) or _ANY_SEQ.search(text)
    offset = len(found.group(1)) if found else 2
    y.indent(mapping=2, sequence=offset + 2, offset=offset)
    return y, y.load(text)


def _render(y: YAML, doc: Any) -> str:
    out = StringIO()
    y.dump(doc, out)
    return out.getvalue()


def _quoted(value: Any) -> Any:
    """Strings quoted so PyYAML (YAML 1.1) reads them back as the same strings (`Yes`, `on`, `2026-01-15`)."""
    if isinstance(value, str):
        return LiteralScalarString(value) if "\n" in value else DoubleQuotedScalarString(value)
    if isinstance(value, list):
        return [_quoted(v) for v in value]
    return value


def _trailing_comment(node: Any, *, pop: bool = False) -> Any:
    """The comment token after a block collection's last value: the blank lines and comments up to the next
    item. pop=True detaches it, so a replaced item can carry what followed the old one."""
    if isinstance(node, CommentedMap) and node:
        key, index = list(node)[-1], 2
    elif isinstance(node, CommentedSeq) and node:
        key, index = len(node) - 1, 0
    else:
        return None
    if isinstance(node[key], (CommentedMap, CommentedSeq)) and node[key]:
        return _trailing_comment(node[key], pop=pop)
    entry = node.ca.items.get(key)
    token = entry[index] if entry and len(entry) > index else None
    if pop and token is not None:
        entry[index] = None
    return token


def _carry(token: Any, from_block: bool, to_block: bool) -> Any:
    """A trailing comment token moved between values. After a plain scalar the token starts with that
    line's newline; after a block scalar (| or >) the line has ended already."""
    value, column = token.value, token.column
    if from_block and not to_block:
        value = "\n" + (" " * column if value.startswith("#") else "") + value
    elif to_block and not from_block and value.startswith("\n"):
        value = value[1:]
    return CommentToken(value, CommentMark(column if value.startswith("#") else 0))


def _is_block(value: Any) -> bool:
    return isinstance(value, (LiteralScalarString, FoldedScalarString))


def _last_value(node: Any) -> Any:
    while isinstance(node, (CommentedMap, CommentedSeq)) and node:
        node = node[list(node)[-1]] if isinstance(node, CommentedMap) else node[-1]
    return node


def _set_trailing_comment(item: CommentedMap, token: Any, *, from_block: bool = False) -> None:
    key = list(item)[-1]
    item.ca.items[key] = [None, None, _carry(token, from_block, _is_block(item[key])), None]


def _new_item(fact: Fact) -> CommentedMap:
    return CommentedMap((k, _quoted(v)) for k, v in fact.model_dump(exclude_defaults=True).items())


def _reload(new_text: str) -> dict | str:
    """The rendered file as runs will read it, or the failed check."""
    try:
        new = yaml.safe_load(new_text)
    except yaml.YAMLError:
        return "the rendered file doesn't parse"
    return new if isinstance(new, dict) else "the rendered file isn't a mapping"


def _check_facts(old: dict, new_text: str, *, index: int | None, fact: Fact | None) -> str | None:
    """None when new_text is old with exactly the planned edit, else the failed check. fact: saved at index
    (None: appended); fact None: the fact at index deleted."""
    new = _reload(new_text)
    if isinstance(new, str):
        return new
    if {k: v for k, v in new.items() if k != "facts"} != {k: v for k, v in old.items() if k != "facts"}:
        return "keys other than facts changed"
    old_facts, new_facts = list(old.get("facts") or []), new.get("facts")
    if not isinstance(new_facts, list):
        return "facts is not a list"
    try:
        if fact is None:
            if index is None or new_facts != old_facts[:index] + old_facts[index + 1:]:
                return "other facts changed"
        else:
            at = len(old_facts) if index is None else index
            expected_len = len(old_facts) + (1 if index is None else 0)
            if len(new_facts) != expected_len or new_facts[:at] + new_facts[at + 1:] != (
                    old_facts if index is None else old_facts[:at] + old_facts[at + 1:]):
                return "other facts changed"
            if not isinstance(new_facts[at], dict) or parse_yaml_fact(new_facts[at]) != fact:
                return "the saved fact reads back differently"
        validate_yaml_facts(new_facts)
    except (ValidationError, FactsConfigError):
        return "the facts list doesn't validate"
    return None


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _display(path: Path) -> str:
    """How messages name the file: relative to the repo root when inside it (config/users/<slug>/personal.yaml)."""
    try:
        return str(Path(path).relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def _read(personal: Path) -> tuple[Path, os.stat_result, str, dict, tuple[str, ...], str]:
    """The personal.yaml at `personal` as an edit starts from: (resolved path, stat, text, the mapping runs
    read, placeholder fact ids, the name messages use). Raises FactWriteRefused when it is missing,
    unreadable or doesn't validate."""
    name = _display(personal)
    try:
        path = Path(personal).resolve(strict=True)
        before = os.stat(path)
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise FactWriteRefused("facts_file_missing",
                               f"{name} doesn't exist; copy config/personal.example.yaml there to create it.") from None
    except UnicodeDecodeError:
        raise FactWriteRefused("facts_file_invalid", f"{name} isn't UTF-8 text; fix it by hand.") from None
    except OSError as exc:
        raise FactWriteRefused("facts_write_failed", f"Couldn't read {name}: {exc.strerror}.") from None

    try:
        old = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise FactWriteRefused("facts_file_invalid",
                               f"{name} is not valid YAML{_line(exc)}; fix it by hand.") from None
    if not isinstance(old, dict):
        raise FactWriteRefused("facts_file_invalid", f"{name} must be a mapping at the top level.")
    if "known_answers" in old:
        raise FactWriteRefused("facts_file_invalid", _LEGACY_KNOWN_ANSWERS)
    try:
        _, placeholders = validate_yaml_facts(old.get("facts") or [])
    except FactsConfigError as exc:
        raise FactWriteRefused("facts_file_invalid", str(exc)) from None
    return path, before, text, old, tuple(placeholders), name


def _load_doc(text: str, remedy: str, name: str) -> tuple[YAML, CommentedMap, str]:
    """The round-trip YAML object, the editable document and the comments-only head kept above a file that
    loaded as nothing. `remedy` ends the refusal message ("add the fact by hand")."""
    try:
        y, doc = _round_trip(text)
    except RuamelYAMLError as exc:
        raise FactWriteRefused("facts_file_invalid", f"{name} uses YAML the dashboard can't rewrite "
                                                     f"safely{_line(exc)}; {remedy}.") from None
    head = ""  # a file without content loads as None: its comment lines are kept above the new content
    if doc is None:
        doc = CommentedMap()
        if all(not line.strip() or line.lstrip().startswith("#") for line in text.splitlines()):
            head = text if not text or text.endswith("\n") else text + "\n"
    seq = doc.get("facts") if isinstance(doc, CommentedMap) else None
    if not isinstance(doc, CommentedMap) or (seq and (not isinstance(seq, CommentedSeq) or seq.fa.flow_style())):
        raise FactWriteRefused("facts_file_invalid", f"{name} uses YAML the dashboard can't rewrite safely; {remedy}.")
    return y, doc, head


def _write(path: Path, before: os.stat_result, new_text: str, what: str, name: str) -> None:
    """Atomically replace the file with new_text unless it changed since `before`. `what` names the edit in
    messages ("'residence'", "the profile")."""
    tmp: str | None = None
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.stem}.saving-", suffix=path.suffix)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new_text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, stat.S_IMODE(before.st_mode))
        try:
            now = os.stat(path)
        except FileNotFoundError:
            now = None
        if now is None or (now.st_mtime_ns, now.st_size, now.st_ino) != (
                before.st_mtime_ns, before.st_size, before.st_ino):
            raise FactWriteRefused("facts_file_changed",
                                   f"{name} changed while saving {what}; nothing was written. Try again.")
        os.replace(tmp, path)
        tmp = None
        _fsync_dir(path.parent)
    except OSError as exc:
        raise FactWriteRefused("facts_write_failed", f"Couldn't write {name}: {exc.strerror}.") from None
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


def _rendered(y: YAML, doc: Any, head: str, what: str, name: str) -> str:
    try:
        return head + _render(y, doc)
    except RuamelYAMLError:
        logger.error(f"[facts] dashboard edit of {what} refused: the file didn't render")
        raise FactWriteRefused("facts_write_failed", f"Couldn't render {name} with {what}; "
                                                     f"nothing was written.") from None


def save_fact(personal: Path, fact: Fact, *, replaces: str | None = None, today: date | None = None) -> SavedFact:
    """Append `fact` to the facts: list of the personal.yaml at `personal`, or replace the fact `replaces` (or a
    placeholder fact with the same id) in place. Raises FactWriteRefused; the file is unchanged unless this
    returns."""
    with _LOCK:
        if is_placeholder(fact.value, fact.data_type):
            raise FactWriteRefused("placeholder_value", f"The value of {fact.id!r} looks like a placeholder.")
        path, before, text, old, placeholders, name = _read(personal)

        yaml_ids = [item["id"] for item in old.get("facts") or []]
        if replaces is not None:
            if replaces.startswith("profile."):
                raise FactWriteRefused("fact_not_replaceable",
                                       f"{replaces!r} comes from the profile; edit profile: in {name} instead.")
            if replaces not in yaml_ids:
                raise FactWriteRefused("fact_not_found", f"There is no fact {replaces!r} in {name}.")
            if fact.id != replaces and fact.id in yaml_ids:
                raise FactWriteRefused("fact_exists", f"{name} already has a fact {fact.id!r}.")
            index, replaced = yaml_ids.index(replaces), replaces
        elif fact.id in yaml_ids:
            if fact.id not in placeholders:
                raise FactWriteRefused("fact_exists", f"{name} already has a fact {fact.id!r}; "
                                                      f"send replaces: {fact.id!r} to replace it.")
            index, replaced = yaml_ids.index(fact.id), fact.id
        else:
            index, replaced = None, None

        y, doc, head = _load_doc(text, "add the fact by hand", name)
        seq = doc.get("facts")
        item = _new_item(fact)
        if index is None:
            if not seq:  # missing, null or []: a new block list
                seq = doc["facts"] = CommentedSeq()
            # Whatever follows the list (blank line, comments) stays after the old last item; the new item
            # gets a blank line after it too when the list was set off by one.
            token = _trailing_comment(seq)
            if token is not None and _carry(token, _is_block(_last_value(seq)), False).value.endswith("\n\n"):
                _set_trailing_comment(item, CommentToken("\n\n", CommentMark(0)))
            seq.append(item)
            stamp = (today or date.today()).isoformat()
            seq.yaml_set_comment_before_after_key(len(seq) - 1, before=f"Added from the YahBah dashboard on {stamp}",
                                                  indent=y.sequence_dash_offset)
        else:
            from_block = _is_block(_last_value(seq[index]))
            if (token := _trailing_comment(seq[index], pop=True)) is not None:
                _set_trailing_comment(item, token, from_block=from_block)
            seq[index] = item

        new_text = _rendered(y, doc, head, repr(fact.id), name)
        if (failed := _check_facts(old, new_text, index=index, fact=fact)) is not None:
            logger.error(f"[facts] dashboard save of {fact.id!r} refused: {failed}")
            raise FactWriteRefused("facts_write_failed",
                                   f"Saving {fact.id!r} would have changed {name} unexpectedly; nothing was written.")
        _write(path, before, new_text, repr(fact.id), name)

        logger.info(f"[facts] saved {fact.id!r} from the dashboard (replaced {replaced!r})")
        return SavedFact(id=fact.id, replaced=replaced)


def list_facts(personal: Path) -> tuple[list[dict[str, Any]], tuple[str, ...]]:
    """The facts of the personal.yaml at `personal` in file order (Fact.model_dump(), values included) and the
    ids of those still holding a placeholder. Raises FactWriteRefused when the file is missing or invalid."""
    with _LOCK:
        _, _, _, old, placeholders, _ = _read(personal)
    return [parse_yaml_fact(item).model_dump() for item in old.get("facts") or []], placeholders


def delete_fact(personal: Path, fact_id: str) -> None:
    """Remove the fact `fact_id` from the facts: list of the personal.yaml at `personal`, keeping the comments
    around it (see the module docstring). Raises FactWriteRefused; the file is unchanged unless this returns."""
    with _LOCK:
        path, before, text, old, _, name = _read(personal)
        if fact_id.startswith("profile."):
            raise FactWriteRefused("fact_not_replaceable",
                                   f"{fact_id!r} comes from the profile; edit profile: in {name} instead.")
        yaml_ids = [item["id"] for item in old.get("facts") or []]
        if fact_id not in yaml_ids:
            raise FactWriteRefused("fact_not_found", f"There is no fact {fact_id!r} in {name}.")
        index = yaml_ids.index(fact_id)

        y, doc, head = _load_doc(text, "delete the fact by hand", name)
        _remove(doc["facts"], index, owner=(doc, "facts"))

        new_text = _rendered(y, doc, head, repr(fact_id), name)
        if (failed := _check_facts(old, new_text, index=index, fact=None)) is not None:
            logger.error(f"[facts] dashboard delete of {fact_id!r} refused: {failed}")
            raise FactWriteRefused("facts_write_failed", f"Deleting {fact_id!r} would have changed {name} "
                                                         f"unexpectedly; nothing was written.")
        _write(path, before, new_text, repr(fact_id), name)
        logger.info(f"[facts] deleted {fact_id!r} from the dashboard")


def _profile_parts(old: dict, name: str) -> tuple[dict | None, str]:
    """(the profile: mapping or None, prompts.cover_letter or ""). Raises FactWriteRefused on wrong types."""
    profile, prompts = old.get("profile"), old.get("prompts")
    if profile is not None and not isinstance(profile, dict):
        raise FactWriteRefused("facts_file_invalid", f"{name}: profile must be a mapping.")
    if prompts is not None and not isinstance(prompts, dict):
        raise FactWriteRefused("facts_file_invalid", f"{name}: prompts must be a mapping.")
    prompt = (prompts or {}).get("cover_letter")
    if prompt is not None and not isinstance(prompt, str):
        raise FactWriteRefused("facts_file_invalid", f"{name}: prompts.cover_letter must be text.")
    return profile, prompt or ""


def read_profile(personal: Path) -> tuple[dict[str, Any] | None, str]:
    """The profile: mapping of the personal.yaml at `personal` as written (None when absent) and its
    prompts.cover_letter ("" when absent: the shipped default applies). Raises FactWriteRefused when the file
    is missing or invalid."""
    with _LOCK:
        _, _, _, old, _, name = _read(personal)
    return _profile_parts(old, name)


def save_profile(personal: Path, profile: dict[str, Any], cover_letter_prompt: str) -> None:
    """Replace the profile: of the personal.yaml at `personal` with `profile` (keys in this order for a new
    section; changed values only for an existing one, which keeps its key order) and set prompts.cover_letter
    (removed when ""). Raises FactWriteRefused; the file is unchanged unless this returns."""
    with _LOCK:
        path, before, text, old, _, name = _read(personal)
        old_profile, _ = _profile_parts(old, name)
        y, doc, head = _load_doc(text, "edit the profile by hand", name)

        new_profile = CommentedMap((k, _node(v)) for k, v in profile.items())
        if "profile" not in doc:
            doc["profile"] = new_profile  # appended: the file's text so far is kept as it is
        elif isinstance(doc["profile"], CommentedMap) and doc["profile"] and not doc["profile"].fa.flow_style():
            _set_keys(doc["profile"], new_profile, profile, old_profile or {}, remove_others=True)
        else:  # null or {}
            _replace(doc, "profile", new_profile)

        prompts = doc.get("prompts")
        if cover_letter_prompt:
            if isinstance(prompts, CommentedMap) and prompts and not prompts.fa.flow_style():
                _set_keys(prompts, {"cover_letter": _text(cover_letter_prompt)}, {"cover_letter": cover_letter_prompt},
                          old.get("prompts") or {}, remove_others=False)
            elif "prompts" in doc:  # null or {}
                _replace(doc, "prompts", CommentedMap(cover_letter=_text(cover_letter_prompt)))
            else:
                doc.insert(0, "prompts", CommentedMap(cover_letter=_text(cover_letter_prompt)))
                if len(doc) > 1:
                    _put_after(doc, "prompts", None, [""])  # a blank line before what was the first key
        elif isinstance(prompts, CommentedMap) and "cover_letter" in prompts:
            if len(prompts) == 1:
                _remove(doc, "prompts")
            else:
                _remove(prompts, "cover_letter", owner=(doc, "prompts"))

        new_text = _rendered(y, doc, head, "the profile", name)
        if (failed := _check_profile(old, new_text, profile, cover_letter_prompt)) is not None:
            logger.error(f"[facts] dashboard save of the profile refused: {failed}")
            raise FactWriteRefused("facts_write_failed",
                                   f"Saving the profile would have changed {name} unexpectedly; nothing was written.")
        _write(path, before, new_text, "the profile", name)
        logger.info("[facts] saved the profile from the dashboard")


def _check_profile(old: dict, new_text: str, profile: dict, prompt: str) -> str | None:
    """None when new_text is old with exactly profile: and prompts.cover_letter replaced, else the failed check."""
    new = _reload(new_text)
    if isinstance(new, str):
        return new
    if ({k: v for k, v in new.items() if k not in ("profile", "prompts")}
            != {k: v for k, v in old.items() if k not in ("profile", "prompts")}):
        return "keys other than profile and prompts changed"
    if not _same(new.get("profile"), profile):
        return "the profile reads back differently"
    expected = {k: v for k, v in (old.get("prompts") or {}).items() if k != "cover_letter"}
    if prompt:
        expected["cover_letter"] = prompt
    new_prompts = new.get("prompts") or {}
    if not isinstance(new_prompts, dict) or not _same(new_prompts, expected):
        return "prompts read back differently"
    try:
        validate_yaml_facts(new.get("facts") or [])
    except FactsConfigError:
        return "the facts list doesn't validate"
    return None


# ── Structural edits that keep comments ────────────────────────────────────
# ruamel keeps the blank lines and comments between two values as one token after the first value (on the
# deepest last value of a collection). These helpers move that token as lines, so it can be re-attached
# after a different kind of value: after a plain scalar the token starts by ending the value's line (or
# with an end-of-line comment); after a block scalar (| or >) the line has ended already.

_STAMP = re.compile(r"^\s*# Added from the YahBah dashboard on \d{4}-\d{2}-\d{2}\s*$")


def _same(a: Any, b: Any) -> bool:
    """Equal as YAML values: same types (True is not 1), mappings regardless of key order."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, z) for x, z in zip(a, b))
    return type(a) is type(b) and a == b


def _literal_ok(value: str) -> bool:
    """A multi-line string a | block scalar reads back exactly: no leading space or newline (indentation
    indicator), no kept trailing blank lines (|+), no line breaks other than \\n, nothing unprintable."""
    return ("\n" in value and value[0] not in " \n" and not value.endswith("\n\n")
            and all(c.isprintable() or c in "\n\t" for c in value))


def _text(value: str) -> Any:
    return LiteralScalarString(value) if _literal_ok(value) else DoubleQuotedScalarString(value)


def _node(value: Any) -> Any:
    """A profile value as a block-style node; strings quoted (or | blocks) so PyYAML reads them back exactly."""
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, dict):
        return CommentedMap((k, _node(v)) for k, v in value.items())
    if isinstance(value, list):
        return CommentedSeq(_node(v) for v in value)
    return value


def _last_slot(node: CommentedMap | CommentedSeq, key: Any) -> tuple[Any, Any, int, Any]:
    """(container, key, comment index, value) where the token after node[key]'s value lives."""
    value = node[key]
    while isinstance(value, (CommentedMap, CommentedSeq)) and value:
        node, key = value, (list(value)[-1] if isinstance(value, CommentedMap) else len(value) - 1)
        value = node[key]
    return node, key, 0 if isinstance(node, CommentedSeq) else 2, value


def _take_after(node: CommentedMap | CommentedSeq, key: Any) -> tuple[tuple[str, int] | None, list[str]]:
    """Detach the token after node[key]'s value: (its end-of-line comment as (text, column), the lines that
    follow; "" or whitespace for a blank line)."""
    owner, slot, index, value = _last_slot(node, key)
    entry = owner.ca.items.get(slot)
    token = entry[index] if entry and len(entry) > index else None
    if token is None:
        return None, []
    entry[index] = None
    text = token.value
    if _is_block(value):
        eol, rest = None, (" " * token.column + text if text.startswith("#") else text)
    else:
        first, _, rest = text.partition("\n")
        eol = (first, token.column) if first.startswith("#") else None
    lines = rest.split("\n")
    return eol, lines[:-1] if lines[-1] == "" else lines


def _put_after(node: CommentedMap | CommentedSeq, key: Any, eol: tuple[str, int] | None, lines: list[str]) -> None:
    """Attach an end-of-line comment and lines (as from _take_after) after node[key]'s value."""
    owner, slot, index, value = _last_slot(node, key)
    body = "".join(line + "\n" for line in lines)
    if _is_block(value):  # an end-of-line comment can't follow a block scalar's last line
        token = CommentToken(body, CommentMark(0)) if body else None
    elif eol is not None:
        token = CommentToken(eol[0] + "\n" + body, CommentMark(eol[1]))
    else:
        token = CommentToken("\n" + body, CommentMark(0)) if body else None
    entry = owner.ca.items.get(slot)
    if entry is None:
        if token is None:
            return
        entry = owner.ca.items[slot] = [None, None, None, None]
    entry[index] = token


def _replace(node: CommentedMap, key: Any, value: Any) -> None:
    """node[key] = value, keeping the comments that followed the old value."""
    eol, lines = _take_after(node, key)
    node[key] = value
    _put_after(node, key, eol, lines)


def _set_keys(node: CommentedMap, values: dict[str, Any], plain: dict[str, Any], old_plain: dict[str, Any], *,
              remove_others: bool) -> None:
    """Set node's keys to `values` (nodes; `plain` the same as Python values, `old_plain` the old ones as PyYAML
    read them): unchanged values are left as written, new keys appended, other keys removed if remove_others."""
    lines: list[str] = []
    if any(k not in node for k in values):  # what followed the section moves after the appended keys
        last = list(node)[-1]
        eol, lines = _take_after(node, last)
        _put_after(node, last, eol, [])
    for key, value in values.items():
        if key not in node:
            node[key] = value
        elif not (key in old_plain and _same(old_plain[key], plain[key])):
            _replace(node, key, value)
    if remove_others:
        for key in [k for k in node if k not in values]:
            _remove(node, key)
    if lines:
        last = list(node)[-1]
        eol, own = _take_after(node, last)
        _put_after(node, last, eol, own + lines)


def _merge(before: list[str], after: list[str]) -> list[str]:
    """The lines between a removed mapping key's neighbours: those that preceded it and those that followed
    it, with one blank line where both had one."""
    if not any(line.strip() for line in before):
        return after
    if after and not before[-1].strip() and not after[0].strip():
        after = after[1:]
    return before + after


def _lstrip_blank(lines: list[str]) -> list[str]:
    while lines and not lines[0].strip():
        lines = lines[1:]
    return lines


def _pre_lines(node: CommentedMap | CommentedSeq) -> list[str]:
    """Detach the comment lines above a collection's first entry (as lines, like _take_after's)."""
    tokens = node.ca.comment[1] if node.ca.comment and len(node.ca.comment) > 1 else None
    if not tokens:
        return []
    text = "".join(" " * t.column + t.value if t.value.startswith("#") else t.value for t in tokens)
    tokens.clear()  # the same list as the parent's entry for this collection: emptied, not replaced
    lines = text.split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def _set_pre_lines(node: CommentedMap | CommentedSeq, lines: list[str]) -> None:
    tokens = node._yaml_get_pre_comment()
    for line in lines:
        if line.strip():
            tokens.append(CommentToken(line.lstrip() + "\n", CommentMark(len(line) - len(line.lstrip()))))
        elif tokens:
            tokens[-1] = CommentToken(tokens[-1].value + "\n", CommentMark(tokens[-1].column))
        else:
            tokens.append(CommentToken("\n", CommentMark(0)))


def _remove(node: CommentedMap | CommentedSeq, key: Any, *, owner: tuple[CommentedMap, Any] | None = None) -> None:
    """Delete node[key] (a list index or a mapping key) and its end-of-line comment.

    A list item (a fact) goes with the blank lines and comments directly above it: they introduce it (the
    dashboard's dated comment does). Those below it introduce the next item and stay; above the first item,
    only a dated comment goes. A mapping key keeps the comment lines on both sides (_merge). `owner`
    (mapping, key) holds node: what is left moves after it when node ends up empty."""
    is_list = isinstance(node, CommentedSeq)
    keys = list(range(len(node))) if is_list else list(node)
    at = keys.index(key)
    _, after = _take_after(node, key)
    if at > 0:
        eol, before = _take_after(node, keys[at - 1])
        _delete(node, key)
        _put_after(node, keys[at - 1], eol, after if is_list else _merge(before, after))
        return
    above = _pre_lines(node)
    if is_list:
        above = [line for line in above if not _STAMP.match(line)]
    _delete(node, key)
    if not node and owner is not None:
        eol, own = _take_after(*owner)
        _put_after(*owner, eol, own + above + after)
        return
    if not any(line.strip() for line in above):  # no blank lines right under the collection's key
        above = []
    lines = above + _lstrip_blank(after) if is_list else _merge(above, after)
    if not above:
        lines = _lstrip_blank(lines)
    if lines:
        _set_pre_lines(node, lines)


def _delete(node: CommentedMap | CommentedSeq, key: Any) -> None:
    del node[key]  # a list re-indexes its own comment entries; a mapping keeps a stale one
    if isinstance(node, CommentedMap):
        node.ca.items.pop(key, None)
