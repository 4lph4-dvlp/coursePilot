"""Runs the read-only comparison: LMS list pages, then the Scheduler, then one report."""

from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime
import logging
import random
import re
import time

import httpx

from coursepilot.compare.collector import CourseCollector
from coursepilot.compare.matching import match_scheduler_pages
from coursepilot.compare.models import (
    CompareError,
    CompareReport,
    CompareSummary,
    SchedulerSource,
    StateCounts,
    TypeCounts,
)
from coursepilot.config import Settings, get_settings
from coursepilot.course_mapping import load_course_mappings
from coursepilot.errors import safe_cli_error
from coursepilot.exceptions import ActivityCollectionError, ConfigError, NoCoursesError, WatchRunningError
from coursepilot.materials.downloader import get_authenticated_httpx_client, use_browser_session
from coursepilot.notion.reader import read_scheduler_pages
from coursepilot.pipeline import validate_lms_settings
from coursepilot.player.state import WatchStateManager
from coursepilot.progress.models import ActivityType
from coursepilot.report_models import ReportNotice
from coursepilot.scraper.course_list import extract_courses
from coursepilot.scraper.date_parser import get_current_kst_time
from coursepilot.session_manager import SessionManager

logger = logging.getLogger(__name__)

POLITE_DELAY_SECONDS = (0.2, 0.5)
_LIST_PAGE = re.compile(
    r"/(?:course/view|report/ublogs/(?:completion|student/activity)|mod/(?:assign|quiz)/index|mod/(?:ubboard|forum)/view|login/index)\.php$"
)


class ListPagesOnly:
    """HTTP request hook that lets only list pages and the requested assignment pages of the LMS through.

    It runs before a request is sent and again for every redirect.
    """

    def __init__(self, detail_ids: set[str], lms_url: str) -> None:
        self._detail_ids = detail_ids
        self._lms = httpx.URL(lms_url)

    def _is_lms(self, url: httpx.URL) -> bool:
        """The same site as LMS_URL; its http address may also lead to https."""
        same = (url.scheme, url.host, url.port) == (self._lms.scheme, self._lms.host, self._lms.port)
        return same or (url.scheme, url.host, self._lms.scheme) == ("https", self._lms.host, "http")

    def __call__(self, request: httpx.Request) -> None:
        url = request.url
        if not self._is_lms(url):
            raise ConfigError("LMS_URL과 다른 사이트의 주소라 열지 않았습니다. 강의실 주소가 LMS_URL과 같은 사이트인지 확인하세요.")
        requested = url.path.endswith("/mod/assign/view.php") and url.params.get("id") in self._detail_ids
        if request.method != "GET" or not (requested or _LIST_PAGE.search(url.path)):
            raise ActivityCollectionError("목록이 아닌 화면은 열지 않습니다.")
        time.sleep(random.uniform(*POLITE_DELAY_SECONDS))


def run_compare(
    detail_ids: Iterable[str] = (),
    relogin: bool = False,
    headful: bool = False,
    progress_callback: Callable[[str], None] | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> CompareReport:
    """Compares every activity and board post with the Scheduler; a fatal failure is a report with status 'error'."""
    current_time = now or get_current_kst_time()
    try:
        return _run(set(detail_ids), relogin, headful, progress_callback or (lambda _: None), settings, current_time)
    except Exception as error:
        logger.warning("비교 실패 (%s)", type(error).__name__)
        fatal = CompareError(**safe_cli_error(error, scope="fatal").model_dump())
        return _report(current_time, [], SchedulerSource(status="unavailable"), [fatal], [])


def _run(
    detail_ids: set[str],
    relogin: bool,
    headful: bool,
    progress: Callable[[str], None],
    settings: Settings | None,
    now: datetime,
) -> CompareReport:
    cfg = settings or get_settings()
    validate_lms_settings(cfg)
    if WatchStateManager(settings=cfg).is_watch_running():
        raise WatchRunningError(
            "영상 시청(watch)이 실행 중이라 비교를 시작하지 않았습니다. 시청이 끝난 뒤 다시 실행하세요."
        )
    if relogin:
        cfg.session_cache_path.unlink(missing_ok=True)

    mappings = load_course_mappings(cfg.course_mappings_path)
    collectors: list[CourseCollector] = []
    client = get_authenticated_httpx_client(cfg)
    client.event_hooks = {"request": [ListPagesOnly(detail_ids, cfg.lms_url)]}
    try:
        with SessionManager(settings=cfg, headful=headful) as session:
            page = session.get_authenticated_page()
            use_browser_session(client, page)
            courses = extract_courses(page, cfg.lms_url)
        if not courses:
            raise NoCoursesError("LMS에서 수강 과목을 찾지 못했습니다. LMS 주소와 수강 신청을 확인하세요.")
        for index, course in enumerate(courses, start=1):
            progress(f"[{index}/{len(courses)}] {course.clean_name} 수집 중")
            collector = CourseCollector(client, course, cfg, mappings, now, detail_ids)
            collector.collect()
            collectors.append(collector)
    finally:
        client.close()

    collected = [entry for collector in collectors for entry in collector.items]
    errors = [error for collector in collectors for error in collector.errors]
    errors += _refused_details(detail_ids, collectors)
    notices = [notice for collector in collectors for notice in collector.notices]

    progress("Notion Scheduler 조회 중")
    try:
        pages = read_scheduler_pages(cfg)
    except Exception as error:
        logger.warning("Scheduler 조회 실패 (%s)", type(error).__name__)
        errors.append(CompareError(**safe_cli_error(error, scope="notion").model_dump()))
        source = SchedulerSource(status="unavailable")
    else:
        match_scheduler_pages(collected, pages, now)
        source = SchedulerSource(status="ok", page_count=len(pages))
        untitled = sum(not page.title for page in pages)
        if untitled:
            notices.append(
                ReportNotice(
                    code="SCHEDULER_PAGE_WITHOUT_TITLE",
                    message=f"제목이 없는 Scheduler 항목 {untitled}개는 비교에서 뺐습니다.",
                )
            )
    return _report(now, collectors, source, errors, notices)


def _refused_details(detail_ids: set[str], collectors: list[CourseCollector]) -> list[CompareError]:
    """Requested detail ids that do not name an assignment the student can open."""
    items = {item.key: item for collector in collectors for item, _ in collector.items}
    errors = []
    for module_id in sorted(detail_ids):
        item = items.get(module_id)
        if item is None and not all(collector.assignments_read for collector in collectors):
            code, message = "DETAIL_NOT_READ", "과제 목록을 읽지 못한 과목이 있어 이 번호를 찾지 못했습니다."
        elif item is None:
            code, message = "DETAIL_NOT_FOUND", "수집한 활동 가운데 이 번호가 없습니다."
        elif item.type != ActivityType.ASSIGNMENT:
            code, message = "DETAIL_NOT_ASSIGNMENT", "과제만 본문을 열 수 있습니다."
        elif not item.is_available:
            code, message = "DETAIL_NOT_AVAILABLE", "아직 열 수 없는 과제입니다."
        else:
            continue
        errors.append(CompareError(scope="course", code=code, message=f"--detail-id {module_id}: {message}", module_id=module_id))
    return errors


def _report(
    now: datetime,
    collectors: list[CourseCollector],
    source: SchedulerSource,
    errors: list[CompareError],
    notices: list[ReportNotice],
) -> CompareReport:
    courses = [collector.summary() for collector in collectors]
    items = [item for collector in collectors for item, _ in collector.items]
    posts = [post for collector in collectors for post in collector.posts]
    if not errors:
        status = "success"
    elif items or posts or any(course.status == "ok" for course in courses):
        status = "partial_success"
    else:
        status = "error"
        if not any(error.scope == "fatal" for error in errors):
            message = "읽을 수 있는 과목이 하나도 없습니다."
            errors = [*errors, CompareError(scope="fatal", code="NO_READABLE_COURSE", message=message)]
    return CompareReport(
        generated_at=now,
        status=status,
        summary=CompareSummary(
            course_count=len(courses),
            error_course_count=sum(course.status == "error" for course in courses),
            item_count=len(items),
            items_by_type=TypeCounts(**Counter(item.type.value for item in items)),
            items_by_state=StateCounts(**Counter(item.scheduler.state for item in items)),
            changed_count=sum(bool(item.scheduler.changes) for item in items),
            due_today_count=sum(item.due_today for item in items),
            needs_detail_count=sum(item.needs_detail for item in items),
            post_count=len(posts),
            error_count=len(errors),
        ),
        scheduler=source,
        courses=courses,
        items=items,
        posts=posts,
        errors=errors,
        notices=notices,
    )
