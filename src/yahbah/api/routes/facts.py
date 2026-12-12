"""
GET    /facts       — the active user's personal.yaml facts in file order, values included (the Profile page)
POST   /facts       — save one applicant-verified fact (the run page's answers to needs_answer questions)
PUT    /facts/{id}  — replace the fact {id} in place (the body's id may rename it)
DELETE /facts/{id}  — remove the fact {id}

Every route works on the active user's config/users/<slug>/personal.yaml (config.personal_path).
Facts are validated as personal.yaml's facts are, then written in place (yahbah.llm.facts_file). The
profile-derived profile.* facts are not listed or editable here (the profile section is their editor).
Write responses and every error message name fields and ids, never a value.
"""
import asyncio

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from yahbah.api.deps import current_slug
from yahbah.api.errors import api_error
from yahbah.config import personal_path
from yahbah.llm.facts import Fact, is_placeholder, parse_yaml_fact
from yahbah.llm.facts_file import FactWriteRefused, delete_fact, list_facts, save_fact

router = APIRouter()

_MAX_TEXT, _MAX_ITEMS, _MAX_ITEM = 2000, 50, 200
_MAX_HINTS, _MAX_HINT = 20, 100  # aliases and examples
_SINGLE_LINE = r"^[^\n\r\t\x00-\x1f]*$"
_STATUS = {"placeholder_value": 422, "fact_exists": 409, "fact_not_found": 404, "fact_not_replaceable": 422,
           "facts_file_missing": 409, "facts_file_invalid": 409, "facts_file_changed": 409,
           "facts_write_failed": 500}


class _FactBody(BaseModel):
    model_config = ConfigDict(extra="forbid")  # no `source`: a saved fact is always applicant_verified

    id: str = Field(max_length=64)
    kind: str = Field(max_length=64)
    data_type: str = "text"
    value: str | int | float | bool | list[str]
    description: str = Field(min_length=1, max_length=300, pattern=_SINGLE_LINE)
    aliases: list[str] = Field(default=[], max_length=_MAX_HINTS)
    examples: list[str] = Field(default=[], max_length=_MAX_HINTS)
    jurisdiction: str | None = None
    applies_to: str = Field(default="", max_length=300, pattern=_SINGLE_LINE)
    sensitivity: str = "normal"
    guidance: str = Field(default="", max_length=300)

    @field_validator("value")
    @classmethod
    def _value_size(cls, v):
        if isinstance(v, str) and len(v) > _MAX_TEXT:
            raise ValueError(f"must be at most {_MAX_TEXT} characters")
        if isinstance(v, list) and (len(v) > _MAX_ITEMS or any(len(x) > _MAX_ITEM for x in v)):
            raise ValueError(f"must be at most {_MAX_ITEMS} items of at most {_MAX_ITEM} characters each")
        return v

    @field_validator("aliases", "examples")
    @classmethod
    def _hints(cls, v: list[str]) -> list[str]:
        if any(len(x) > _MAX_HINT for x in v):
            raise ValueError(f"items must be at most {_MAX_HINT} characters")
        if any(ord(c) < 0x20 for x in v for c in x):
            raise ValueError("items must be single lines")
        return v


class FactCreate(_FactBody):
    replaces: str | None = None


class FactUpdate(_FactBody):
    pass


class FactSaved(BaseModel):
    id: str
    replaced: str | None


class FactRecord(BaseModel):
    """One personal.yaml fact as Fact.model_dump() has it, plus whether its value is still a placeholder."""
    id: str
    kind: str
    data_type: str
    value: str | int | float | bool | list[str]
    description: str
    aliases: list[str]
    examples: list[str]
    guidance: str
    jurisdiction: str | None
    applies_to: str
    source: str
    sensitivity: str
    placeholder: bool


class FactList(BaseModel):
    facts: list[FactRecord]
    placeholders: list[str]


def _fact_errors(exc: ValidationError) -> str:
    """Pydantic's errors as "field: problem" (never `input`, which is the value)."""
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg'].removeprefix('Value error, ')}"
                     for e in exc.errors())


def _parse(body: _FactBody) -> Fact:
    """The body as a personal.yaml fact; 422 invalid_fact / placeholder_value."""
    try:
        fact = parse_yaml_fact(body.model_dump(exclude={"replaces"}, exclude_none=True))
    except ValidationError as exc:
        raise api_error(422, "invalid_fact", f"Invalid fact: {_fact_errors(exc)}.") from None
    if is_placeholder(fact.value, fact.data_type):
        raise api_error(422, "placeholder_value", f"The value of {fact.id!r} looks like a placeholder; "
                                                  f"give the real answer.")
    return fact


def _refused(exc: FactWriteRefused):
    return api_error(_STATUS[exc.code], exc.code, exc.message)


@router.get("", response_model=FactList)
async def list_facts_route(slug: str = Depends(current_slug)) -> FactList:
    try:
        facts, placeholders = await asyncio.to_thread(list_facts, personal_path(slug))
    except FactWriteRefused as exc:
        raise _refused(exc) from None
    return FactList(facts=[FactRecord(**f, placeholder=f["id"] in placeholders) for f in facts],
                    placeholders=list(placeholders))


@router.post("", response_model=FactSaved, status_code=201)
async def create_fact(body: FactCreate, slug: str = Depends(current_slug)) -> FactSaved:
    fact = _parse(body)
    try:
        saved = await asyncio.to_thread(save_fact, personal_path(slug), fact, replaces=body.replaces)
    except FactWriteRefused as exc:
        raise _refused(exc) from None
    return FactSaved(id=saved.id, replaced=saved.replaced)


@router.put("/{fact_id}", response_model=FactSaved)
async def update_fact(fact_id: str, body: FactUpdate, slug: str = Depends(current_slug)) -> FactSaved:
    fact = _parse(body)
    try:
        saved = await asyncio.to_thread(save_fact, personal_path(slug), fact, replaces=fact_id)
    except FactWriteRefused as exc:
        raise _refused(exc) from None
    return FactSaved(id=saved.id, replaced=saved.replaced)


@router.delete("/{fact_id}", status_code=204)
async def delete_fact_route(fact_id: str, slug: str = Depends(current_slug)) -> Response:
    try:
        await asyncio.to_thread(delete_fact, personal_path(slug), fact_id)
    except FactWriteRefused as exc:
        raise _refused(exc) from None
    return Response(status_code=204)
