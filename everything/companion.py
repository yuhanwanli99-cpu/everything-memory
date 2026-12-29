"""Trusted loopback UI only. No identity claims or delivery addresses come from chat."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import care, identity, people


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class _Person(_Body):
    name: str
    aliases: list[str] = Field(default_factory=list, max_length=12)
    person_id: int | None = None
    expected_revision: int | None = Field(default=None, alias="revision", ge=0, lt=2**63)


class _Relation(_Body):
    subject_id: int
    relation: str
    object_id: int
    record_id: int
    expected_version: int
    replace_id: int | None = None
    valid_from: str | None = None
    valid_to: str | None = None


class _Key(_Body):
    id: int = Field(ge=1, lt=2**63)


class _Removal(_Key):
    revision: int | None = Field(default=None, ge=0, lt=2**63)


class _Revision(_Body):
    revision: int = Field(ge=0, lt=2**63)


class _Proof(_Revision):
    thread_id: str


class _Follow(_Body):
    record_id: int
    expected_version: int | None = None
    days: int = Field(ge=0, le=365)
    subject: str = Field(default="", max_length=64)


class _Change(_Key):
    action: Literal["snooze", "done", "dismiss", "reopen"]
    days: int = Field(default=1, ge=1, le=365)
    expected_revision: int | None = Field(default=None, alias="revision", ge=1, lt=2**63)


class _Setting(_Body):
    enabled: bool


class _Push(_Revision):
    enabled: bool


def read(memory, qq, params=None):
    page = {}
    if params and any(key in params for key in ("care_view", "care_offset", "care_limit")):
        try:
            page = {
                "view": params.get("care_view", "live"),
                "offset": int(params.get("care_offset", 0)),
                "limit": int(params.get("care_limit", 25)),
            }
        except ValueError:
            raise ValueError("关怀分页参数需要使用整数。") from None
    data = people.snapshot(memory)
    info = identity.status(memory)
    state = care.snapshot(memory, **page)
    state["qq_ready"] = bool(qq and getattr(qq, "can_reach", lambda *_: False)(info["thread_id"]))
    return {**data, "suggestions": people.suggest(memory), "identity": info, "care": state}


def change(memory, path, body):
    if path == "identity/begin":
        return {"ok": True, **identity.begin(memory, **_Proof.model_validate(body).model_dump())}
    if path == "identity/revoke":
        return {"ok": True, **identity.revoke(memory, **_Revision.model_validate(body).model_dump())}
    if path in ("person/remove", "relation/remove"):
        request = _Removal.model_validate(body)
        if request.revision is None:
            raise ValueError("页面版本冲突，请刷新后重新确认。")
        remove = people.remove_person if path == "person/remove" else people.remove_relation
        return {"ok": True, "item": remove(memory, request.id, expected_revision=request.revision)}
    handlers = {
        "person": (_Person, people.save_person),
        "relation": (_Relation, people.save_relation),
        "care/add": (_Follow, care.add),
        "care/update": (_Change, care.update),
        "care/setting": (_Setting, care.setting),
        "care/qq": (_Push, care.set_push),
    }
    model, apply = handlers[path]
    fields = model.model_validate(body).model_dump()
    editing = path == "care/update" or (path == "person" and fields["person_id"] is not None)
    if editing and fields["expected_revision"] is None:
        raise ValueError("页面版本冲突，请刷新后重新确认。")
    return {"ok": True, "item": apply(memory, **fields)}
