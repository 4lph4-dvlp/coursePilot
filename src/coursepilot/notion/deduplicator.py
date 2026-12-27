"""Pure Scheduler action planning with source identity and legacy-title fallback."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Literal, TypeAlias
import re
from urllib.parse import parse_qs, urlsplit

from coursepilot.domain.models import SyncTask
from coursepilot.notion import mapper
from coursepilot.notion.models import (
    CreateAction,
    ErrorAction,
    ExistingPage,
    SkipAction,
    UpdateAction,
)


SyncAction: TypeAlias = CreateAction | UpdateAction | SkipAction | ErrorAction


def _source_key(url: str) -> str:
    parts = urlsplit(url)
    module_id = parse_qs(parts.query).get("id", [""])[0]
    return f"{parts.netloc.lower()}{parts.path}?id={module_id}" if module_id and parts.netloc else ""


def _memo_source(memo: str) -> str:
    """The LMS activity that a Scheduler memo names, or an empty text."""
    match = re.search(r"LMS 바로가기:\s*(https?://\S+)", memo)
    return _source_key(match.group(1)) if match else ""


def names_lms_activity(page: ExistingPage) -> bool:
    return bool(_memo_source(page.memo))


@dataclass(frozen=True)
class PageMatch:
    """The existing page of one activity, or the reason why none can be chosen safely."""

    page: ExistingPage | None = None
    matched_by: Literal["url", "title"] | None = None
    conflict: Literal["source_identity_conflict", "duplicate_existing_title"] | None = None


class PageIndex:
    """Existing pages by LMS source and by exact title; the source decides before the title.

    `title_pages` limits which pages a title can find; without it that is all of them.
    """

    def __init__(self, pages: list[ExistingPage], title_pages: list[ExistingPage] | None = None) -> None:
        self.by_title: dict[str, list[ExistingPage]] = defaultdict(list)
        self.by_source: dict[str, list[ExistingPage]] = defaultdict(list)
        for page in pages if title_pages is None else title_pages:
            self.by_title[page.title].append(page)
        for page in pages:
            source = _memo_source(page.memo)
            if source:
                self.by_source[source].append(page)

    def match(self, title: str, source_url: str) -> PageMatch:
        source = _source_key(source_url)
        matches = self.by_source.get(source, []) if source else []
        matched_by: Literal["url", "title"] = "url"
        if not matches:
            matches = self.by_title.get(title, [])
            matched_by = "title"
            if any(_memo_source(page.memo) and _memo_source(page.memo) != source for page in matches) and source:
                return PageMatch(conflict="source_identity_conflict")
        if len(matches) > 1:
            return PageMatch(conflict="duplicate_existing_title")
        return PageMatch(matches[0], matched_by) if matches else PageMatch()


def plan_sync(
    tasks: list[SyncTask], existing_pages: list[ExistingPage]
) -> list[SyncAction]:
    """Plan stable actions in input order, failing closed on ambiguous identity."""
    actions: list[SyncAction] = []
    valid_existing: list[ExistingPage] = []
    for page in existing_pages:
        if not page.page_id or not page.title:
            actions.append(
                ErrorAction(
                    title=page.title,
                    page_id=page.page_id or None,
                    code="malformed_existing_page",
                    message="기존 Notion 페이지의 ID 또는 제목이 비어 있습니다.",
                )
            )
        else:
            valid_existing.append(page)

    index = PageIndex(valid_existing)
    incoming_counts = Counter(task.title for task in tasks)
    incoming_sources = Counter(_source_key(task.source_url) for task in tasks if task.source_url and not task.is_completed)

    for task in tasks:
        if task.is_completed:
            actions.append(SkipAction(task_id=task.id, title=task.title, reason="lms_completed"))
            continue
        source = _source_key(task.source_url)
        if source and incoming_sources[source] > 1:
            actions.append(ErrorAction(task_id=task.id, title=task.title, code="duplicate_incoming_source", message="같은 LMS 활동이 동기화 입력에 중복되어 있습니다."))
            continue
        if incoming_counts[task.title] > 1:
            actions.append(
                ErrorAction(
                    task_id=task.id,
                    title=task.title,
                    code="duplicate_incoming_title",
                    message="동기화 입력에 같은 제목이 둘 이상 있어 안전하게 건너뜁니다.",
                )
            )
            continue

        match = index.match(task.title, task.source_url)
        if match.conflict == "source_identity_conflict":
            actions.append(ErrorAction(task_id=task.id, title=task.title, code="source_identity_conflict", message="같은 제목의 Scheduler 항목이 다른 LMS 활동을 가리킵니다."))
            continue
        if match.conflict == "duplicate_existing_title":
            actions.append(
                ErrorAction(
                    task_id=task.id,
                    title=task.title,
                    code="duplicate_existing_title",
                    message="Scheduler에 같은 제목의 페이지가 둘 이상 있어 안전하게 건너뜁니다.",
                )
            )
            continue
        if match.page is None:
            actions.append(CreateAction(task_id=task.id, title=task.title, task=task))
            continue

        existing = match.page
        matched_by_source = match.matched_by == "url"
        if matched_by_source and any(
            page.page_id != existing.page_id for page in index.by_title.get(task.title, [])
        ):
            actions.append(ErrorAction(task_id=task.id, title=task.title, code="title_collision", message="새 제목을 이미 다른 Scheduler 항목이 사용합니다."))
            continue
        properties, diffs = mapper.to_update_properties(
            task, existing, update_title=matched_by_source
        )
        if properties:
            actions.append(
                UpdateAction(
                    task_id=task.id,
                    title=task.title,
                    page_id=existing.page_id,
                    properties=properties,
                    diffs=diffs,
                )
            )
        else:
            actions.append(
                SkipAction(
                    task_id=task.id,
                    title=task.title,
                    page_id=existing.page_id,
                    reason="unchanged",
                )
            )
    return actions
