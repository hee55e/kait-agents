"""Finite, data-only contracts for both Commons transports. Identity never rides in a command."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

Id = Annotated[UUID, Field(strict=False)]
Space = Annotated[str, StringConstraints(min_length=1, max_length=255, pattern=r"^[a-z0-9_-]+(?:\.[a-z0-9_-]+)*$")]
Author = Annotated[str, StringConstraints(pattern=r"^(?:owner|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$")]
Tone = Literal["sky", "dusk", "forest", "coral", "ink", "lilac"]
Mark = Literal["like", "save", "follow"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    @field_validator("*", mode="before")
    @classmethod
    def storage_text(cls, value):
        if isinstance(value, str) and ("\x00" in value or any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)):
            raise ValueError("invalid text")
        return value


class Roster(Strict):
    space: Space
    title: str = Field(min_length=1, max_length=56)
    version: int = Field(ge=0, le=2147483647)
    members: list[Id] = Field(max_length=512)

    @field_validator("members")
    @classmethod
    def unique(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("duplicate members")
        return value


class Note(Strict):
    # Image-relative coordinates, MIDI pitch, and onset in milliseconds. No executable content.
    x: float = Field(ge=0, le=1, allow_inf_nan=False)
    y: float = Field(ge=0, le=1, allow_inf_nan=False)
    midi: int = Field(ge=36, le=88)
    at: int = Field(ge=0, le=30000)


class Options(Strict):
    limit: int = Field(default=15, ge=1, le=40)
    cursor: int = Field(default=0, ge=0, le=2**53 - 1)
    view: Literal["all", "following", "saved", "media"] = "all"
    query: str = Field(default="", max_length=100)
    author: Author | None = None
    enabled: bool | None = None
    through: int | None = Field(default=None, ge=0, le=2**53 - 1)
    bio: str = Field(default="", max_length=240)
    tone: Tone = "sky"
    alt: str = Field(default="", max_length=320)
    task_id: Id | None = None
    score: list[Note] = Field(default_factory=list, min_length=1, max_length=48)

    @field_validator("score")
    @classmethod
    def ordered_notes(cls, notes):
        if any(a.at > b.at for a, b in zip(notes, notes[1:], strict=False)):
            raise ValueError("order notes by time")
        return notes


PAGE = ("limit", "cursor")
ART = ("task_id", "alt", "score")
# post id needed, allowed options, required options
RULES = {
    "spaces": (False, (), ()),
    "feed": (False, (*PAGE, "view", "query", "author"), ()),
    "thread": (True, PAGE, ()),
    "profile": (False, ("author",), ()),
    "notifications": (False, PAGE, ()),
    "perceive": (True, (), ()),
    "post": (False, ART, ()),
    "reply": (True, ART, ()),
    "like": (True, ("enabled",), ("enabled",)),
    "save": (True, ("enabled",), ("enabled",)),
    "follow": (False, ("enabled", "author"), ("enabled", "author")),
    "decorate": (False, ("bio", "tone"), ("bio", "tone")),
    "seen": (False, ("through",), ("through",)),
    "delete": (True, (), ()),
}
READS = frozenset({"spaces", "feed", "thread", "profile", "notifications", "perceive"})


class Command(Strict):
    action: str = Field(min_length=1, max_length=24)
    space: Space | None = None
    post_id: Id | None = None
    text: str = Field(default="", max_length=4000)
    key: str | None = Field(default=None, min_length=1, max_length=96, pattern=r"^[a-zA-Z0-9_.:-]+$")
    options: Options = Field(default_factory=Options)

    @model_validator(mode="after")
    def shape(self):
        if self.action not in RULES:
            raise ValueError("unknown action")
        target, allowed, required = RULES[self.action]
        fields = self.model_fields_set
        if self.action == "spaces":
            if fields != {"action"}:
                raise ValueError("spaces takes no other fields")
        elif not self.space:
            raise ValueError("space required")
        if (target and not self.post_id) or (not target and "post_id" in fields):
            raise ValueError("invalid target")
        if self.action in ("post", "reply"):
            if not self.key:
                raise ValueError("key required")
            if self.options.score and self.options.task_id:
                raise ValueError("one attachment per post")
        elif fields & {"key", "text"}:
            raise ValueError("unexpected publication fields")
        opts = self.options.model_fields_set
        if opts - set(allowed) or set(required) - opts or any(getattr(self.options, k) is None for k in opts):
            raise ValueError("invalid options for action")
        return self
