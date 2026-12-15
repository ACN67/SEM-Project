"""Private admin request types. Keep the public contract export unchanged."""

from uuid import uuid4
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, field_validator

from ..contracts.models import Model, Metadata

SourceType = Literal["government", "association", "filing", "research"]
Status = Literal["PENDING", "APPROVED", "REJECTED", "INGESTED", "FAILED"]
URL = Annotated[str, Field(min_length=1, max_length=1024)]
Name = Annotated[str, Field(min_length=1, max_length=255)]
Title = Annotated[str, Field(min_length=1, max_length=512)]


class Tags(Model):
    @field_validator(
        "industries",
        "regions",
        "suggested_industries",
        "suggested_regions",
        "default_industries",
        "default_regions",
        check_fields=False,
    )
    @classmethod
    def clean(cls, value):
        return list(dict.fromkeys(filter(None, value)))


class Labels(Tags):
    industries: list[str] = []
    regions: list[str] = []


class SourcePatch(Tags):
    enabled: bool = True
    feed_url: URL | None = None
    default_industries: list[str] = []
    default_regions: list[str] = []


class Source(SourcePatch):
    source_id: str = Field(
        default_factory=lambda: "src_" + uuid4().hex, pattern=r"^[\w-]{1,64}$"
    )
    name: Name
    domain: Name = Field(pattern=r"^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+$")
    source_type: SourceType

    @field_validator("domain")
    @classmethod
    def normalize(cls, value):
        return value.lower()


class Prefill(Model):
    filename: str | None = None
    url: URL | None = None
    text_hint: str | None = None


class Suggestions(Labels):
    title: Title
    publisher: Name
    published_at: date
    industries: list[str]
    regions: list[str]


class Capture(Model):
    url: URL
    metadata: Metadata | None = None
    labels: Labels | None = None
    allow_unlisted: bool = False


class Candidate(Tags):
    source_url: URL
    title: Title | None = None
    publisher: Name | None = None
    published_at: date | None = None
    summary: str = Field(default="", max_length=16000)
    suggested_industries: list[str] = []
    suggested_regions: list[str] = []


class Approval(Model):
    title: Title | None = None
    publisher: Name | None = None
    published_at: date | None = None
    metadata: Metadata | None = None
    labels: Labels | None = None
    snapshot_from_summary: bool = False


class Patrol(Model):
    industry: str | None = None
    region: str | None = None
    query: str | None = None
    source_ids: list[str] | None = None
