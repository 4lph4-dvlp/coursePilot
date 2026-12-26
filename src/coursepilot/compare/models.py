"""Domain models and versioned JSON contract (schema_version: 1) for the read-only comparison."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from coursepilot.board.models import BoardType
from coursepilot.progress.models import ActivityType
from coursepilot.report_models import ErrorItem, ReportNotice

SCHEMA_VERSION: Literal[1] = 1


class CompletionSignals(BaseModel):
    """What each LMS place says about completion; null means that place says nothing."""

    model_config = ConfigDict(extra="forbid")

    course_page: bool | None = None
    list: bool | None = None
    submission_status: Literal["submitted", "graded", "draft", "not_attempted"] | None = None


class DetailAttachment(BaseModel):
    """A file linked on an assignment page."""

    model_config = ConfigDict(extra="forbid")

    filename: str
    url: str
    filesize: str = ""


class AssignmentDetail(BaseModel):
    """What an assignment page adds; present only when the caller asked to open that page."""

    model_config = ConfigDict(extra="forbid")

    description: str
    attachments: list[DetailAttachment] = Field(default_factory=list)
    due_date_from_text: bool = False


class SchedulerChange(BaseModel):
    """One field in which the Scheduler page differs from the LMS."""

    model_config = ConfigDict(extra="forbid")

    field: Literal["title", "due_date"]
    scheduler: str | None
    lms: str | None


class SchedulerMatch(BaseModel):
    """The Scheduler page of one activity."""

    model_config = ConfigDict(extra="forbid")

    state: Literal["registered", "not_registered", "ambiguous", "unavailable"] = "unavailable"
    matched_by: Literal["url", "title"] | None = None
    page_id: str | None = None
    status: str | None = None
    due_date: str | None = None  # a date without a time when the Scheduler has no time
    changes: list[SchedulerChange] = Field(default_factory=list)


class CompareItem(BaseModel):
    """One LMS activity and what the Scheduler has for it."""

    model_config = ConfigDict(extra="forbid")

    key: str
    type: ActivityType
    course_id: str
    course_name: str
    course_abbr: str
    week_number: int | None
    title: str
    url: str
    start_date: datetime | None
    due_date: datetime | None
    due_today: bool
    is_available: bool
    completed: bool
    completion: CompletionSignals
    needs_detail: bool
    detail: AssignmentDetail | None = None
    scheduler: SchedulerMatch = Field(default_factory=SchedulerMatch)


class ComparePost(BaseModel):
    """List metadata of one board post; its page is never opened."""

    model_config = ConfigDict(extra="forbid")

    course_id: str
    course_name: str
    course_abbr: str
    board_id: str
    board_name: str
    board_type: BoardType
    post_id: str | None
    title: str
    author: str
    created_at: str
    url: str
    is_secret: bool
    is_answered: bool | None


class CompareCourse(BaseModel):
    """Whether every page of one course could be read."""

    model_config = ConfigDict(extra="forbid")

    course_id: str
    course_name: str
    course_abbr: str
    status: Literal["ok", "error"]
    message: str | None = None
    item_count: int
    post_count: int


class CompareError(ErrorItem):
    """A collection error; `board_id` or `module_id` names the board or activity it belongs to."""

    board_id: str | None = None
    module_id: str | None = None


class SchedulerSource(BaseModel):
    """Whether the Scheduler could be read."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "unavailable"]
    page_count: int = 0


class TypeCounts(BaseModel):
    """Items per activity type."""

    model_config = ConfigDict(extra="forbid")

    vod: int = 0
    material: int = 0
    assignment: int = 0
    quiz: int = 0


class StateCounts(BaseModel):
    """Items per Scheduler state."""

    model_config = ConfigDict(extra="forbid")

    registered: int = 0
    not_registered: int = 0
    ambiguous: int = 0
    unavailable: int = 0


class CompareSummary(BaseModel):
    """Counts of what the lists of the report contain."""

    model_config = ConfigDict(extra="forbid")

    course_count: int
    error_course_count: int
    item_count: int
    items_by_type: TypeCounts
    items_by_state: StateCounts
    changed_count: int
    due_today_count: int
    needs_detail_count: int
    post_count: int
    error_count: int


class CompareReport(BaseModel):
    """Versioned JSON contract (schema_version: 1) for `compare` command output."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = SCHEMA_VERSION
    command: Literal["compare"] = "compare"
    generated_at: datetime
    status: Literal["success", "partial_success", "error"]
    summary: CompareSummary
    scheduler: SchedulerSource
    courses: list[CompareCourse] = Field(default_factory=list)
    items: list[CompareItem] = Field(default_factory=list)
    posts: list[ComparePost] = Field(default_factory=list)
    errors: list[CompareError] = Field(default_factory=list)
    notices: list[ReportNotice] = Field(default_factory=list)
