"""Validated input and output for both Telegram transports and the generated client."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator

from mybots.downloads.models import DownloadAction, DownloadRequestStatus

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
Ids = Annotated[list[UUID], Field(min_length=1, max_length=100)]
ListKind = Literal["folder", "playlist"]
FileKind = Literal["video", "audio", "image", "document", "animation", "unknown"]
Pin = Annotated[str, StringConstraints(pattern=r"^[0-9]{6,12}$")]


class Problem(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "invalid_request") -> None:
        super().__init__(message)
        self.status, self.code = status, code


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Result(Contract):
    message: str


class Policy(Contract):
    maintenance: bool
    approval_required: bool
    audio_archive: bool
    log_level: int = Field(ge=0, le=3)


class ChangePolicy(Contract):
    maintenance: bool | None = None
    approval_required: bool | None = None
    audio_archive: bool | None = None
    log_level: int | None = Field(default=None, ge=0, le=3)


class Preferences(Contract):
    theme: Literal["system", "dark", "light"] = "system"
    view: Literal["grid", "rows", "masonry"] = "grid"
    sort: Literal["new", "old", "name", "size", "played"] = "new"
    as_file: bool = False
    autoplay: bool = False
    auto_circle: bool = False
    keep_links: bool = False
    volume: int = Field(default=80, ge=0, le=100)
    speed: float = Field(default=1, ge=0.5, le=2)
    equalizer: list[Annotated[float, Field(ge=-12, le=12)]] = Field(
        default=[0, 0, 0, 0, 0], min_length=5, max_length=5
    )


class Viewer(Contract):
    id: UUID
    telegram_id: int
    name: str
    username: str | None
    admin: bool
    owner: bool
    approved: bool
    available: bool
    maintenance: bool
    vault: bool
    unlocked: bool
    preferences: Preferences
    bot: str
    max_links: int
    upload_limit: int
    quota: int


class Login(Contract):
    init_data: SecretStr | None = None
    ticket: SecretStr | None = None

    @model_validator(mode="after")
    def one_method(self) -> Login:
        if bool(self.init_data) == bool(self.ticket):
            raise ValueError("Choose one login method")
        return self


class Destination(Contract):
    key: str
    name: str
    paused_until: datetime | None = None
    links_only: bool = False


class Channel(Contract):
    key: str
    source: str
    title: str
    enabled: bool
    last_status: str | None = None


ChannelOp = Literal["bind", "unbind", "enable", "disable"]


class ChannelAction(Contract):
    op: ChannelOp
    source: str = Field(default="", max_length=48)
    target: str | None = Field(default=None, max_length=64)


class Submit(Contract):
    text: str = Field(min_length=1, max_length=4096)
    action: DownloadAction | None = None
    start: int = Field(default=0, ge=0, le=86400)
    duration: int = Field(default=60, ge=1, le=60)
    key: UUID


class Search(Contract):
    text: str = Field(min_length=1, max_length=150)


class SearchResult(Contract):
    title: str
    url: str


class QueueItem(Contract):
    id: UUID
    status: DownloadRequestStatus
    source: str
    action: DownloadAction
    queued_at: datetime
    count: int
    done: int
    failed: int
    assets: int
    ready: int
    deferred: bool
    next_attempt: datetime | None
    delivery: str | None
    error: str | None
    label: str | None = None


class EditorTask(Contract):
    id: UUID
    status: str
    title: str
    output: UUID | None
    created_at: datetime


class Queue(Contract):
    items: list[QueueItem]
    edits: list[EditorTask]
    more: bool


class File(Contract):
    id: UUID
    kind: FileKind
    title: str
    source: str
    source_title: str
    mime: str | None
    size: int
    width: int | None
    height: int | None
    duration: int | None
    audio: bool
    author: str | None
    created_at: datetime
    album: UUID | None
    position: int
    folder: UUID | None
    favorite: bool
    tags: list[str]
    private: bool
    trashed: bool
    resume: int
    filename: str
    description: str | None = None
    url: str | None = None


class Filter(Contract):
    q: str = Field(default="", max_length=150)
    source: str = Field(default="", max_length=48)
    kind: FileKind | None = None
    favorite: bool = False
    view: Literal["all", "folder", "trash", "safe", "played", "albums", "duplicates"] = "all"
    folder: UUID | None = None
    album: UUID | None = None
    playlist: UUID | None = None
    sort: Literal["new", "old", "size", "name", "played"] = "new"
    offset: int = Field(default=0, ge=0, le=1000000)
    limit: int = Field(default=36, ge=1, le=100)


class FilePage(Contract):
    items: list[File]
    total: int
    size: int
    more: bool


class SavedQuery(Contract):
    id: UUID
    name: str
    kind: Literal["recent", "filter"]
    filters: Filter


class SaveQuery(Contract):
    name: str = Field(min_length=1, max_length=150)
    kind: Literal["recent", "filter"]
    filters: Filter


class FileUpdate(Contract):
    ids: Ids
    op: Literal[
        "favorite",
        "unfavorite",
        "rename",
        "tags",
        "trash",
        "restore",
        "hide",
        "reveal",
        "move",
        "forget",
    ]
    title: str | None = Field(default=None, max_length=255)
    tags: list[Tag] = Field(default=[], max_length=20)
    folder: UUID | None = None


class PlayPosition(Contract):
    milliseconds: int = Field(ge=0, le=604800000)


class SendFiles(Contract):
    ids: Ids
    kind: Literal["original", "document", "video_note", "audio"] = "original"
    start: int = Field(default=0, ge=0, le=86400)
    duration: int = Field(default=60, ge=1, le=60)
    key: UUID


class ListItem(Contract):
    id: UUID
    kind: ListKind
    title: str
    description: str
    parent: UUID | None
    cover: UUID | None
    count: int
    size: int
    updated_at: datetime


class CreateList(Contract):
    kind: ListKind
    title: Label
    parent: UUID | None = None
    description: str = Field(default="", max_length=600)
    ids: list[UUID] = Field(default=[], max_length=100)


class ChangeList(Contract):
    op: Literal["rename", "move", "add", "remove", "reorder", "cover", "describe"]
    title: Label | None = None
    parent: UUID | None = None
    cover: UUID | None = None
    description: str = Field(default="", max_length=600)
    ids: list[UUID] = Field(default=[], max_length=1000)


class Usage(Contract):
    count: int
    bytes: int
    favorite: int
    trash: int
    duplicates: int
    downloads: int
    kinds: dict[str, int]
    sizes: dict[str, int]
    sources: dict[str, int]


class Bookmark(Contract):
    id: UUID
    title: str
    url: str
    source: str
    created_at: datetime


class UploadStart(Contract):
    name: str = Field(min_length=1, max_length=220)
    size: int = Field(ge=1, le=2_000_000_000)
    folder: UUID | None = None


class Upload(Contract):
    id: UUID
    received: int
    size: int
    asset: UUID | None


class Cut(Contract):
    start: float = Field(ge=0, le=86400)
    end: float = Field(gt=0, le=86400)

    @model_validator(mode="after")
    def non_empty(self) -> Cut:
        if self.end - self.start < 0.1:
            raise ValueError("Empty range")
        return self


class Render(Contract):
    key: UUID
    kind: Literal["video", "audio", "image", "video_note", "remux"]
    title: str = Field(default="", max_length=140)
    segments: list[Cut] = Field(default=[], max_length=20)
    volume: float = Field(default=1, ge=0, le=2)
    speed: float = Field(default=1, ge=0.5, le=2)
    rotate: Literal[0, 90, 180, 270] = 0
    crop: Literal["original", "square", "portrait", "wide"] = "original"
    mute: bool = False
    equalizer: list[Annotated[float, Field(ge=-12, le=12)]] = Field(
        default=[0, 0, 0, 0, 0], min_length=5, max_length=5
    )
    quality: Literal["original", "1080", "720", "480"] = "original"


class Enqueued(Contract):
    id: UUID
    deferred: bool = False


class Key(Contract):
    key: UUID


class PinInput(Contract):
    pin: Pin


class ResetPin(PinInput):
    code: str = Field(pattern=r"^[0-9]{8}$")


class ShareOptions(Contract):
    name: str = Field(min_length=1, max_length=120)
    expires_hours: int = Field(ge=1, le=24 * 30, default=24)
    max_views: int | None = Field(default=None, ge=1, le=10000)
    allow_download: bool = False
    password: SecretStr | None = Field(default=None, min_length=6, max_length=128)


class NewShare(ShareOptions):
    ids: Ids


class Share(Contract):
    id: UUID
    name: str
    url: str
    protected: bool
    expires_at: datetime
    max_views: int | None
    views: int
    count: int
    allow_download: bool
    disabled: bool


class ShareAccess(Contract):
    token: SecretStr = Field(min_length=20, max_length=150)
    password: SecretStr | None = Field(default=None, max_length=128)


class PublicFile(Contract):
    id: UUID
    title: str
    kind: FileKind
    size: int
    duration: int | None
    mime: str | None


class PublicShare(Contract):
    id: UUID
    name: str
    files: list[PublicFile]
    allow_download: bool
    expires_at: datetime


class Person(Contract):
    id: UUID
    telegram_id: int
    name: str
    username: str | None
    status: str
    admin: bool
    owner: bool
    approved: bool
    requested_at: datetime | None
    last_seen: datetime
    downloads: int
    files: int
    size: int


class People(Contract):
    users: list[Person]
    total: int


class AccessChange(Contract):
    action: Literal["approve", "block", "restore", "remove", "promote", "demote"]


class Health(Contract):
    source: str
    count: int
    usable: int
    cooldown: int
    quarantined: int
    invalid: int


class Audit(Contract):
    at: datetime
    action: str
    name: str | None


class Overview(Contract):
    policy: Policy
    users: int
    active: int
    pending: int
    files: int
    size: int
    jobs: dict[str, int]
    inbox: dict[str, int]
    outbox: dict[str, int]
    last_received: datetime | None
    last_sent: datetime | None
    deferred: int
    profiles: list[Health]
    events: list[Audit]


class Link(Contract):
    url: str
    expires_at: datetime


class Launch(Contract):
    bot: str
    chunk_size: int
    api_version: str = "23"


class Selection(Contract):
    ids: Ids


class ProblemDetail(Contract):
    detail: str
    code: str
