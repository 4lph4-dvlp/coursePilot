"""Pure rules that set LMS activities against Scheduler pages."""

from collections import Counter
from datetime import date, datetime, timedelta

from coursepilot.compare.models import CompareItem, SchedulerChange, SchedulerMatch
from coursepilot.domain.models import SyncTask
from coursepilot.notion.client import is_read_by_sync
from coursepilot.notion.deduplicator import PageIndex
from coursepilot.notion.models import ExistingPage
from coursepilot.progress.models import ActivityType
from coursepilot.scraper.date_parser import KST

DUE_DATE_TOLERANCE = timedelta(minutes=1)


def _deadline_day(due_date: datetime) -> date:
    """The Seoul date a deadline belongs to; 00:00 closes the day before it."""
    due = due_date.astimezone(KST)
    return due.date() - timedelta(days=1) if (due.hour, due.minute) == (0, 0) else due.date()


def is_due_today(due_date: datetime | None, now: datetime) -> bool:
    """Whether the deadline falls on today's date in Seoul."""
    return due_date is not None and _deadline_day(due_date) == now.astimezone(KST).date()


def _page_due(page: ExistingPage) -> str | None:
    if page.due_date is None:
        return None
    return page.due_date.isoformat() if page.due_date_has_time else page.due_date.date().isoformat()


def _same_deadline(page: ExistingPage, lms: datetime | None) -> bool:
    if page.due_date is None or lms is None:
        return page.due_date is None and lms is None
    if not page.due_date_has_time:
        return page.due_date.date() in (_deadline_day(lms), lms.astimezone(KST).date())
    return abs(page.due_date - lms) < DUE_DATE_TOLERANCE


def _changes(item: CompareItem, task: SyncTask | None, page: ExistingPage) -> list[SchedulerChange]:
    changes = []
    if task and task.title != page.title:
        changes.append(SchedulerChange(field="title", scheduler=page.title, lms=task.title))
    # The deadline may be written in the text of an assignment that was not opened, so nothing is known to differ.
    unknown = item.type == ActivityType.ASSIGNMENT and item.due_date is None and item.detail is None
    if not unknown and not _same_deadline(page, item.due_date):
        lms = item.due_date.isoformat() if item.due_date else None
        changes.append(SchedulerChange(field="due_date", scheduler=_page_due(page), lms=lms))
    return changes


def match_scheduler_pages(
    collected: list[tuple[CompareItem, SyncTask | None]], pages: list[ExistingPage], now: datetime
) -> None:
    """Sets `scheduler` of every item with the identity rules of `sync`.

    An LMS address finds any page. A title finds only the pages that sync reads, because courses
    repeat their titles every term. A title that several activities share cannot tell which of
    them a page belongs to.
    """
    titled = [page for page in pages if page.title]
    index = PageIndex(titled, title_pages=[page for page in titled if is_read_by_sync(page, now)])
    title_counts = Counter(task.title for _, task in collected if task)
    for item, task in collected:
        title = task.title if task else ""
        match = index.match(title, item.url)
        if match.conflict or (match.matched_by == "title" and title_counts[title] > 1):
            item.scheduler = SchedulerMatch(state="ambiguous")
        elif match.page is None:
            item.scheduler = SchedulerMatch(state="not_registered")
        else:
            page = match.page
            item.scheduler = SchedulerMatch(
                state="registered",
                matched_by=match.matched_by,
                page_id=page.page_id,
                status=getattr(page.status, "value", page.status),
                due_date=_page_due(page),
                changes=_changes(item, task, page),
            )
