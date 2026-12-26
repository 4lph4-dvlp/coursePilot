"""`compare` puts LMS activities, board posts and Scheduler pages side by side and changes nothing."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from coursepilot.compare import runner
from coursepilot.compare.matching import is_due_today
from coursepilot.compare.runner import run_compare
from coursepilot.config import Settings
from coursepilot.exceptions import CoursePilotError
from coursepilot.player.models import WatchState
from coursepilot.player.state import WatchStateManager
from coursepilot.progress.runner import _collect_single_course_progress
from coursepilot.scraper.date_parser import KST
from coursepilot.scraper.models import CourseItem
from tests.board_pages import EMPTY_ROW, LOGIN_PAGE, grid_list, grid_post
from tests.lms_pages import (
    HOST,
    NEW_HOME,
    NO_ASSIGNMENTS,
    NO_QUIZZES,
    activity,
    assign_index,
    assign_row,
    assignment_page,
    completion_report,
    course_page,
    quiz_index,
    quiz_row,
    section,
)
from tests.scheduler_fakes import ReadOnlySdk, raw_page

NOW = datetime(2026, 10, 1, 12, 0, tzinfo=KST)
HOME = f"{HOST}/course/view.php?id=1"
SECTIONS = f"{HOST}/course/view.php?id=1&mode=sections"
REPORT = f"{HOST}/report/ublogs/completion.php?id=1"
ASSIGN = f"{HOST}/mod/assign/index.php?id=1"
QUIZ = f"{HOST}/mod/quiz/index.php?id=1"
NOTICE = f"{HOST}/mod/ubboard/view.php?id=11"
QNA = f"{HOST}/mod/ubboard/view.php?id=12"
OTHER = f"{HOST}/mod/ubboard/view.php?id=13"

VIDEO = activity("vod", 21, "예시 영상 (동영상)", done=False, opens="2026-09-28 00:00:00", closes="2026-10-05 23:59:59")
MATERIAL = activity("ubfile", 22, "예시 자료", done=True)
ASSIGNMENT = activity("assign", 23, "예시 보고서", done=False, closes="2026-10-01 23:59:00")
QUIZ_ACTIVITY = activity("quiz", 24, "예시 퀴즈", done=True, closes="2026-10-02 18:00:00")
BOARDS = (activity("ubboard", 11, "공지사항"), activity("ubboard", 12, "질의응답"), activity("ubboard", 13, "팀 게시판"))
COURSE = course_page(section(0, *BOARDS, heading="강의 개요"), section(5, VIDEO, MATERIAL, ASSIGNMENT, QUIZ_ACTIVITY))
PAGES: dict[str, str | int] = {
    HOME: NEW_HOME,
    SECTIONS: COURSE,
    REPORT: completion_report(("5", "예시 영상", "미완료"), ("5", "예시 자료", "완료")),
    ASSIGN: assign_index(assign_row(23, "예시 보고서", week="5", due="2026-10-01 23:59")),
    QUIZ: quiz_index(quiz_row(24, "예시 퀴즈", week="5", due="2026-10-02 18:00")),
    NOTICE: grid_list(grid_post("예시 공지", bwid="101")),
    QNA: grid_list(grid_post("예시 질문", bwid="102", comments=1), grid_post("비밀글입니다.", number="1")),
    OTHER: grid_list(EMPTY_ROW),
}


class World:
    """A fake LMS behind the real HTTP client code and a fake Scheduler behind the real Notion client code."""

    def __init__(self, tmp_path: Path, pages: dict[str, str | int] | None = None, scheduler: list[dict] | None = (), courses: int = 1):
        self.pages = {**PAGES, **(pages or {})}
        self.sdk = ReadOnlySdk(list(scheduler or []))
        self.courses = [
            CourseItem(course_id=str(i), raw_name="예시 과목", clean_name=f"예시 과목{i if i > 1 else ''}", url=f"{HOST}/course/view.php?id={i}")
            for i in range(1, courses + 1)
        ]
        self.requested: list[str] = []
        self.valid_session: str | None = None
        self.cache = tmp_path / "cache"
        self.cache.mkdir()
        notion = {} if scheduler is None else {"notion_token": "예시", "notion_database_id": "database-1"}
        self.settings = Settings(
            lms_url=HOST, lms_username="예시", lms_password="예시",
            session_cache_path=self.cache / "session.json", course_mappings_path=tmp_path / "mappings.json", **notion,
        )
        (tmp_path / "mappings.json").write_text(json.dumps({"예시 과목": "예과"}), encoding="utf-8")
        self.session_manager = MagicMock()
        page = self.session_manager.return_value.__enter__.return_value.get_authenticated_page.return_value
        self.browser_cookies = page.context.cookies
        self.browser_cookies.return_value = []

    def _answer(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        self.requested.append(str(request.url))
        if self.valid_session and request.headers.get("cookie") != f"MoodleSession={self.valid_session}":
            return httpx.Response(200, text=LOGIN_PAGE)
        page = self.pages.get(str(request.url), 404)
        if isinstance(page, str) and page.startswith("http"):
            return httpx.Response(303, headers={"location": page})
        return httpx.Response(page) if isinstance(page, int) else httpx.Response(200, text=page)

    def client(self) -> httpx.Client:
        cookies = httpx.Cookies()
        cookies.set("MoodleSession", "old", domain="example.invalid")
        return httpx.Client(transport=httpx.MockTransport(self._answer), cookies=cookies, follow_redirects=True)

    def compare(self, **kwargs):
        with patch.object(runner, "SessionManager", self.session_manager), patch.object(
            runner, "get_authenticated_httpx_client", return_value=self.client()
        ), patch.object(runner, "extract_courses", return_value=self.courses), patch.object(
            runner, "POLITE_DELAY_SECONDS", (0, 0)
        ), patch("notion_scheduler.client.Client", return_value=self.sdk), patch(
            "notion_scheduler.client.REQUEST_INTERVAL_SECONDS", 0
        ):
            return run_compare(settings=self.settings, now=NOW, **kwargs)


def _by_key(report) -> dict:
    return {item.key: item for item in report.items}


def _with(*activities: str) -> dict[str, str | int]:
    """Pages of a course that has only these activities (and its notice board)."""
    return {SECTIONS: course_page(section(5, BOARDS[0], *activities)), ASSIGN: NO_ASSIGNMENTS, QUIZ: NO_QUIZZES}


# --- LMS side ---------------------------------------------------------------


def test_every_activity_is_listed_with_its_lms_module_id(tmp_path):
    report = World(tmp_path).compare()
    assert (report.schema_version, report.command, report.status, report.generated_at) == (1, "compare", "success", NOW)
    assert report.errors == []
    assert {k: (i.type.value, i.title, i.week_number, i.url) for k, i in _by_key(report).items()} == {
        "21": ("vod", "예시 영상 (동영상)", 5, f"{HOST}/mod/vod/view.php?id=21"),
        "22": ("material", "예시 자료", 5, f"{HOST}/mod/ubfile/view.php?id=22"),
        "23": ("assignment", "예시 보고서", 5, f"{HOST}/mod/assign/view.php?id=23"),
        "24": ("quiz", "예시 퀴즈", 5, f"{HOST}/mod/quiz/view.php?id=24"),
    }
    video = _by_key(report)["21"]
    assert (video.course_id, video.course_name, video.course_abbr) == ("1", "예시 과목", "예과")
    assert video.start_date == datetime(2026, 9, 28, tzinfo=KST)
    assert video.due_date == datetime(2026, 10, 5, 23, 59, 59, tzinfo=KST)
    assert [(c.course_id, c.status, c.message, c.item_count, c.post_count) for c in report.courses] == [("1", "ok", None, 4, 3)]


def test_only_list_pages_are_opened(tmp_path):
    world = World(tmp_path)
    world.compare()
    assert sorted(world.requested) == sorted([HOME, SECTIONS, REPORT, ASSIGN, QUIZ, NOTICE, QNA, OTHER])


def test_the_completion_report_may_forward_to_its_student_page(tmp_path):
    student_page = f"{HOST}/report/ublogs/student/activity.php?id=1"
    report = World(tmp_path, {REPORT: student_page, student_page: PAGES[REPORT]}).compare()
    assert (report.errors, _by_key(report)["21"].completion.list) == ([], False)


def test_a_list_page_that_forwards_to_an_activity_is_not_followed(tmp_path):
    quiz_page = f"{HOST}/mod/quiz/view.php?id=24"
    world = World(tmp_path, {QUIZ: quiz_page, quiz_page: "<html></html>"})
    report = world.compare()
    assert quiz_page not in world.requested
    assert [c.status for c in report.courses] == ["error"]


def test_every_request_waits_politely(tmp_path):
    world = World(tmp_path)
    with patch.object(runner.time, "sleep") as sleep:
        world.compare()
    assert sleep.call_count == len(world.requested) == 8


def test_a_board_link_that_leads_elsewhere_is_not_opened(tmp_path):
    odd = f'<li class="activity ubboard modtype_ubboard" id="module-14"><a href="{HOST}/mod/quiz/attempt.php?id=14">공지</a></li>'
    world = World(tmp_path, {SECTIONS: course_page(section(5, BOARDS[0], VIDEO, odd)), ASSIGN: NO_ASSIGNMENTS, QUIZ: NO_QUIZZES})
    report = world.compare()
    assert not [url for url in world.requested if "attempt" in url]
    assert [e.board_id for e in report.errors] == ["14"]


FOREIGN = ("https://other.invalid", "http://example.invalid", "https://example.invalid:8443", "https://sub.example.invalid", "https://example.invalid.other.invalid")


@pytest.mark.parametrize("origin", FOREIGN)
@pytest.mark.parametrize("redirect", [False, True], ids=["link", "redirect"])
def test_a_list_page_outside_the_lms_is_never_requested(tmp_path, origin, redirect):
    """The request would carry the login session to that site."""
    address = f"{origin}/mod/ubboard/view.php?id=11"
    pages = {address: PAGES[NOTICE], NOTICE: address} if redirect else {address: PAGES[NOTICE], SECTIONS: COURSE.replace(NOTICE, address)}
    world = World(tmp_path, pages)
    report = world.compare()
    assert address not in world.requested
    assert ([(e.code, e.board_id) for e in report.errors], {p.board_id for p in report.posts}) == ([("ConfigError", "11")], {"12"})
    assert "LMS_URL" in report.errors[0].message and origin not in report.errors[0].message


def test_an_assignment_outside_the_lms_is_never_opened(tmp_path):
    address = "https://other.invalid/mod/assign/view.php?id=23"
    pages = {SECTIONS: UNDATED[SECTIONS].replace(REPORT_URL, address), ASSIGN: assign_index(), address: assignment_page(DESCRIPTION)}
    world = World(tmp_path, pages)
    report = world.compare(detail_ids=["23"])
    assert address not in world.requested
    assert [(e.code, e.module_id) for e in report.errors] == [("ConfigError", "23")]


@pytest.mark.parametrize(("lms_url", "method", "url", "allowed"), [
    (HOST, "GET", HOME, True), (HOST, "POST", HOME, False), (HOST, "HEAD", HOME, False),
    ("http://example.invalid/", "GET", HOME, True), ("http://example.invalid", "GET", HOME.replace("https", "http"), True),
    ("http://example.invalid", "GET", HOME.replace("example", "other"), False),
    ("https://example.invalid:8443", "GET", HOME, False), ("https://example.invalid:443", "GET", HOME, True),
], ids=["get", "post", "head", "upgrade-to-https", "http-lms", "http-lms-other-site", "other-port", "default-port"])
def test_only_reading_the_configured_lms_is_allowed(lms_url, method, url, allowed):
    guard = runner.ListPagesOnly(set(), lms_url)
    with patch.object(runner, "POLITE_DELAY_SECONDS", (0, 0)):
        if allowed:
            guard(httpx.Request(method, url))
        else:
            with pytest.raises(CoursePilotError):
                guard(httpx.Request(method, url))


def test_pages_are_read_with_the_session_the_browser_renewed(tmp_path):
    """The client copies the cached cookies before the browser finds them expired and logs in again."""
    world = World(tmp_path)
    world.valid_session = "new"
    world.browser_cookies.return_value = [{"name": "MoodleSession", "value": "new", "domain": "example.invalid", "path": "/"}]
    assert world.compare().status == "success"


@pytest.mark.parametrize("relogin", [True, False])
def test_only_relogin_drops_the_saved_session(tmp_path, relogin):
    world = World(tmp_path)
    world.settings.session_cache_path.write_text("{}", encoding="utf-8")
    seen = []
    world.session_manager.side_effect = lambda **_: seen.append(world.settings.session_cache_path.exists()) or world.session_manager.return_value
    world.compare(relogin=relogin)
    assert seen == [not relogin]


def test_missing_lms_settings_are_a_config_error_before_the_browser_starts(tmp_path):
    world = World(tmp_path)
    world.settings.lms_username = ""
    report = world.compare()
    assert (report.status, [(e.scope, e.code) for e in report.errors]) == ("error", [("fatal", "ConfigError")])
    world.session_manager.assert_not_called()


def test_nothing_is_written_to_disk(tmp_path):
    world = World(tmp_path)
    read_state = world.cache / "board_read_state.json"
    read_state.write_text('{"version": 1, "courses": {}}', encoding="utf-8")
    before = {p.name: p.read_bytes() for p in world.cache.iterdir()}
    world.compare()
    assert {p.name: p.read_bytes() for p in world.cache.iterdir()} == before


def test_unknown_week_is_null(tmp_path):
    pages = {
        SECTIONS: course_page(
            section(0, BOARDS[0], activity("vod", 21, "안내 영상"), heading="강의 개요"),
            section(3, activity("ubfile", 22, "예시 자료"), heading="중간 정리"),
        ),
        ASSIGN: assign_index(assign_row(23, "목록에만 있는 과제", week="")),
        QUIZ: NO_QUIZZES,
        REPORT: completion_report(("1", "안내 영상", "")),
    }
    items = _by_key(World(tmp_path, pages).compare())
    assert {key: item.week_number for key, item in items.items()} == {"21": None, "22": 3, "23": None}


def test_completion_signals_are_kept_apart(tmp_path):
    pages = {
        SECTIONS: course_page(section(
            5, BOARDS[0], activity("vod", 21, "가 영상", done=True), activity("vod", 22, "나 영상"), activity("vod", 23, "다 영상", done=False),
            activity("ubfile", 24, "라 자료", done=True), activity("assign", 25, "마 과제", done=False), activity("assign", 26, "바 과제"),
            activity("quiz", 27, "사 퀴즈", done=True), activity("quiz", 28, "아 퀴즈"),
        )),
        REPORT: completion_report(("5", "가 영상", "미완료"), ("5", "나 영상", "완료"), ("5", "다 영상", "")),
        ASSIGN: assign_index(assign_row(25, "마 과제", grade="95.00"), assign_row(26, "바 과제", status="제출 완료")),
        QUIZ: quiz_index(quiz_row(27, "사 퀴즈"), quiz_row(28, "아 퀴즈", grade="8.00")),
    }
    items = _by_key(World(tmp_path, pages).compare())
    signals = {k: (i.completion.course_page, i.completion.list, i.completion.submission_status, i.completed) for k, i in items.items()}
    assert signals == {
        "21": (True, False, None, True),
        "22": (None, True, None, True),
        "23": (False, None, None, False),
        "24": (True, None, None, True),
        "25": (False, True, "graded", False),
        "26": (None, True, "submitted", True),
        "27": (True, None, None, True),
        "28": (None, True, "graded", True),
    }


def test_a_file_with_the_title_of_the_video_does_not_complete_it(tmp_path):
    lms = {**_with(activity("ubfile", 22, "5주차 강의", done=True), activity("vod", 21, "5주차 강의"), activity("vod", 25, "5주차 영상")),
           REPORT: completion_report(("5", "5주차 강의", "완료", "ubfile/22"), ("5", "5주차 강의", "미완료", "vod/21"))}
    items = _by_key(World(tmp_path, lms).compare())
    assert [(items[k].completed, items[k].completion.list) for k in ("21", "25")] == [(False, False), (False, None)]


def test_a_video_missing_from_the_report_has_no_list_value(tmp_path):
    video = _by_key(World(tmp_path, {REPORT: completion_report(("5", "예시 자료", "완료"))}).compare())["21"]
    assert (video.completed, video.completion.list) == (False, None)


@pytest.mark.parametrize("report", [
    PAGES[REPORT],
    completion_report(("5", "예시 자료", "완료")),
    completion_report(("5", "예시 자료", "완료", "ubfile/22"), ("5", "예시 영상", "완료", "vod/21")),
], ids=["listed", "video-missing", "linked"])
def test_combined_values_equal_the_progress_command(tmp_path, report):
    lms = {SECTIONS: COURSE.replace("activity-incomplete", ""), REPORT: report, f"{HOST}/mod/quiz/view.php?id=24": "<html><body></body></html>"}
    world = World(tmp_path, lms)
    compared = {k: (i.type, i.completed, i.due_date, i.start_date, i.is_available, i.url) for k, i in _by_key(world.compare()).items()}
    progress = _collect_single_course_progress(world.client(), world.courses[0], world.settings, now=NOW)
    assert compared == {
        i.module_id: (i.activity_type, i.is_completed, i.due_date, i.start_date, i.is_available, i.url) for i in progress.all_items
    }


def test_activity_the_student_cannot_open_yet_is_listed(tmp_path):
    pages = {**_with(activity("vod", 21, "가 영상", closes="2026-10-05 23:59:00", link=False), activity("assign", 23, "나 과제", link=False)),
             ASSIGN: assign_index()}
    report = World(tmp_path, pages).compare()
    assert {k: (i.is_available, i.url) for k, i in _by_key(report).items()} == {
        "21": (False, f"{HOST}/mod/vod/view.php?id=21"), "23": (False, f"{HOST}/mod/assign/view.php?id=23"),
    }
    assert report.status == "success"


def test_index_row_without_a_link_never_gets_an_invented_key(tmp_path):
    listed = {**_with(ASSIGNMENT), ASSIGN: assign_index(assign_row(None, "예시 보고서"))}
    report = World(tmp_path, listed).compare()
    assert ([i.key for i in report.items], report.errors) == (["23"], [])

    (tmp_path / "second").mkdir()
    unknown = {**_with(VIDEO), ASSIGN: assign_index(assign_row(None, "번호 없는 과제"))}
    report = World(tmp_path / "second", unknown).compare()
    assert [i.key for i in report.items] == ["21"]
    assert [c.status for c in report.courses] == ["error"]


@pytest.mark.parametrize(("closes", "today"), [
    ("2026-10-01 23:59:00", True),
    ("2026-10-01 00:01:00", True),
    ("2026-10-02 00:00:00", True),
    ("2026-10-02 00:01:00", False),
    ("2026-10-01 00:00:00", False),
    ("2026-09-30 23:59:00", False),
    ("", False),
])
def test_due_today_follows_the_seoul_calendar_day(tmp_path, closes, today):
    items = _by_key(World(tmp_path, _with(activity("vod", 21, "예시 영상", closes=closes))).compare())
    assert items["21"].due_today is today


def test_due_today_does_not_depend_on_the_time_zone_of_the_values():
    due = datetime(2026, 10, 1, 1, 0, tzinfo=KST)
    late_evening = datetime(2026, 9, 30, 20, 0, tzinfo=timezone.utc)
    assert is_due_today(due.astimezone(timezone.utc), late_evening) is True
    assert is_due_today(due - timedelta(hours=2), late_evening) is False


def test_an_overdue_activity_is_not_a_failure(tmp_path):
    report = World(tmp_path, _with(activity("vod", 21, "예시 영상", done=False, closes="2026-09-01 23:59:00"))).compare()
    assert (report.status, report.items[0].completed) == ("success", False)


# --- Failures never look like success ---------------------------------------

UNKNOWN_PAGE = "<html><body><p>점검 중</p></body></html>"
DENIED_PAGE = '<html><body><div class="alert alert-danger">이 강좌의 활동을 볼 권한이 없습니다.</div></body></html>'


@pytest.mark.parametrize("answer", [LOGIN_PAGE, UNKNOWN_PAGE, DENIED_PAGE, 500], ids=["login", "unknown", "denied", "500"])
@pytest.mark.parametrize(("address", "missing"), [
    (HOME, {"21", "22", "23", "24"}), (SECTIONS, {"21", "22", "23", "24"}), (REPORT, set()), (ASSIGN, {"23"}), (QUIZ, {"24"}), (NOTICE, set()),
], ids=["home", "sections", "report", "assign", "quiz", "board"])
def test_unreadable_page_makes_the_course_an_error(tmp_path, address, missing, answer):
    second = {url.replace("id=1", "id=2", 1): page for url, page in PAGES.items() if url in (HOME, SECTIONS, REPORT, ASSIGN, QUIZ)}
    second[f"{HOST}/course/view.php?id=2&mode=sections"] = course_page(section(1, BOARDS[1]))
    second[f"{HOST}/mod/assign/index.php?id=2"], second[f"{HOST}/mod/quiz/index.php?id=2"] = NO_ASSIGNMENTS, NO_QUIZZES
    report = World(tmp_path, {**second, address: answer}, courses=2).compare()
    assert report.status == "partial_success"
    assert [(c.course_id, c.status, bool(c.message)) for c in report.courses] == [("1", "error", True), ("2", "ok", False)]
    assert {e.course_id for e in report.errors} == {"1"}
    assert set(_by_key(report)) == {"21", "22", "23", "24"} - missing


def test_unreadable_completion_report_leaves_the_list_signal_unknown(tmp_path):
    video = _by_key(World(tmp_path, {REPORT: 500}).compare())["21"]
    assert (video.completion.course_page, video.completion.list) == (False, None)


def test_completion_report_without_rows_says_nothing(tmp_path):
    """A course that tracks no completion shows the table without rows, which is not a failure."""
    report = World(tmp_path, {REPORT: completion_report()}).compare()
    assert (report.status, _by_key(report)["21"].completion.list) == ("success", None)


def test_completion_report_whose_rows_cannot_be_read_is_an_error(tmp_path):
    refused = completion_report().replace("<tbody>", '<tbody><tr><td colspan="4">볼 권한이 없습니다.</td></tr>')
    report = World(tmp_path, {REPORT: refused}).compare()
    assert ([c.status for c in report.courses], len(report.items)) == (["error"], 4)


def test_an_activity_the_lists_would_miss_is_an_error(tmp_path):
    stray = f'<p><a href="{HOST}/mod/assign/view.php?id=77">따로 놓인 과제</a></p>'
    report = World(tmp_path, {SECTIONS: COURSE.replace("</body>", f"{stray}</body>")}).compare()
    assert ([c.status for c in report.courses], report.items) == (["error"], [])


def test_a_course_without_activities_or_posts_still_counts_as_read(tmp_path):
    second = {f"{HOST}/course/view.php?id=2": course_page(section(1, BOARDS[2]))}
    second[f"{HOST}/mod/assign/index.php?id=2"], second[f"{HOST}/mod/quiz/index.php?id=2"] = NO_ASSIGNMENTS, NO_QUIZZES
    report = World(tmp_path, {**second, HOME: 500}, courses=2).compare()
    assert (report.status, report.items, report.posts, [c.status for c in report.courses]) == ("partial_success", [], [], ["error", "ok"])


def test_no_readable_course_is_an_error(tmp_path):
    report = World(tmp_path, {HOME: LOGIN_PAGE}).compare()
    assert (report.status, report.items, report.posts) == ("error", [], [])
    assert [(e.scope, e.code) for e in report.errors] == [("course", "AuthenticationError"), ("fatal", "NO_READABLE_COURSE")]


def test_zero_courses_is_an_error(tmp_path):
    report = World(tmp_path, courses=0).compare()
    assert report.status == "error"
    assert [(e.scope, e.code) for e in report.errors] == [("fatal", "NoCoursesError")]


def test_failed_login_is_a_fatal_error_without_secrets(tmp_path):
    world = World(tmp_path)
    world.session_manager.return_value.__enter__.side_effect = RuntimeError("비밀 값")
    report = world.compare()
    assert (report.status, [e.scope for e in report.errors]) == ("error", ["fatal"])
    assert "비밀 값" not in report.model_dump_json()


# --- Watch guard ------------------------------------------------------------


def test_refuses_to_start_while_a_watch_is_running(tmp_path):
    world = World(tmp_path)
    WatchStateManager(settings=world.settings).write_state(WatchState(status="running", pid=os.getpid()))
    report = world.compare()
    assert report.status == "error"
    assert [(e.scope, e.code) for e in report.errors] == [("fatal", "WatchRunningError")]
    assert "시청" in report.errors[0].message
    world.session_manager.assert_not_called()
    assert world.requested == []


def test_a_crashed_watch_does_not_block(tmp_path):
    world = World(tmp_path)
    WatchStateManager(settings=world.settings).write_state(WatchState(status="running", pid=0))
    assert world.compare().status == "success"


# --- Scheduler side ---------------------------------------------------------

REPORT_TITLE = "[예과] 예시 보고서 제출"
REPORT_URL = f"{HOST}/mod/assign/view.php?id=23"


def _scheduler_of(tmp_path, pages, key="23", lms=None):
    match = _by_key(World(tmp_path, lms, scheduler=pages).compare())[key].scheduler
    return match


@pytest.mark.parametrize("status", ["시작 전", "완료", "폐기"])
def test_registered_page_is_found_by_lms_address_in_any_status(tmp_path, status):
    match = _scheduler_of(tmp_path, [raw_page("p1", "내가 고친 제목", due="2026-10-01T23:59:00+09:00", status=status, url=REPORT_URL)])
    assert (match.state, match.matched_by, match.page_id, match.status) == ("registered", "url", "p1", status)
    assert match.due_date == "2026-10-01T23:59:00+09:00"
    assert [c.model_dump() for c in match.changes] == [{"field": "title", "scheduler": "내가 고친 제목", "lms": REPORT_TITLE}]


def test_registered_page_is_found_by_the_title_sync_uses(tmp_path):
    match = _scheduler_of(tmp_path, [raw_page("p1", REPORT_TITLE, due="2026-10-01T23:59:00+09:00")])
    assert (match.state, match.matched_by, match.page_id, match.changes) == ("registered", "title", "p1", [])


def test_activity_without_a_page_is_not_registered(tmp_path):
    match = _scheduler_of(tmp_path, [raw_page("p1", "다른 일")])
    assert (match.state, match.matched_by, match.page_id, match.status, match.due_date, match.changes) == ("not_registered", None, None, None, None, [])


@pytest.mark.parametrize("pages", [
    [raw_page("p1", "가", url=REPORT_URL), raw_page("p2", "나", url=REPORT_URL)],
    [raw_page("p1", REPORT_TITLE), raw_page("p2", REPORT_TITLE)],
    [raw_page("p1", REPORT_TITLE, url=f"{HOST}/mod/assign/view.php?id=99")],
], ids=["same-address", "same-title", "title-of-another-activity"])
def test_uncertain_page_is_ambiguous(tmp_path, pages):
    match = _scheduler_of(tmp_path, pages)
    assert (match.state, match.matched_by, match.page_id, match.changes) == ("ambiguous", None, None, [])


def test_one_page_cannot_stand_for_two_activities_with_the_same_title(tmp_path):
    lms = _with(activity("ubfile", 31, "예시 자료"), activity("ubfile", 32, "예시 자료"), activity("ubfile", 33, "예시 자료"))
    title = "[예과] 5주차 예시 자료 확인 및 다운로드"
    report = World(tmp_path, lms, scheduler=[raw_page("p1", title)]).compare()
    assert [i.scheduler.state for i in report.items] == ["ambiguous"] * 3

    (tmp_path / "second").mkdir()
    pages = [raw_page("p1", title, url=f"{HOST}/mod/ubfile/view.php?id=31"), raw_page("p2", title, url=f"{HOST}/mod/ubfile/view.php?id=32")]
    report = World(tmp_path / "second", lms, scheduler=pages).compare()
    assert [(i.scheduler.state, i.scheduler.page_id) for i in report.items] == [("registered", "p1"), ("registered", "p2"), ("ambiguous", None)]


@pytest.mark.parametrize(("due", "changed"), [
    ("2026-10-01T23:59:00+09:00", False),
    ("2026-10-01T23:59:59+09:00", False),
    ("2026-10-01T14:59:00+00:00", False),
    ("2026-10-02T00:00:00+09:00", True),
    ("2026-10-01", False),
    ("2026-10-02", True),
    ("2026-09-30", True),
    (None, True),
])
def test_due_date_change_ignores_less_than_a_minute(tmp_path, due, changed):
    match = _scheduler_of(tmp_path, [raw_page("p1", REPORT_TITLE, due=due)])
    assert [c.field for c in match.changes] == (["due_date"] if changed else [])
    if changed:
        assert (match.changes[0].scheduler, match.changes[0].lms) == (match.due_date, "2026-10-01T23:59:00+09:00")


def test_scheduler_deadline_without_a_time_stays_a_date(tmp_path):
    assert _scheduler_of(tmp_path, [raw_page("p1", REPORT_TITLE, due="2026-10-01")]).due_date == "2026-10-01"


@pytest.mark.parametrize("day", ["2026-10-01", "2026-10-02"])
def test_midnight_deadline_agrees_with_either_way_to_write_the_day(tmp_path, day):
    lms = _with(activity("vod", 21, "예시 영상", closes="2026-10-02 00:00:00"))
    pages = [raw_page("p1", "[예과] 5주차 1차시 강의 시청", due=day)]
    assert _scheduler_of(tmp_path, pages, "21", lms).changes == []


def test_removed_lms_deadline_is_a_change_only_when_it_is_certain(tmp_path):
    lms = {**_with(activity("vod", 21, "예시 영상"), activity("assign", 23, "예시 보고서")), ASSIGN: assign_index(assign_row(23, "예시 보고서")),
           REPORT: completion_report(("5", "예시 영상", ""))}
    due = "2026-10-08T23:59:00+09:00"
    pages = [raw_page("p1", "[예과] 5주차 1차시 강의 시청", due=due), raw_page("p2", REPORT_TITLE, due=due)]
    items = _by_key(World(tmp_path, lms, scheduler=pages).compare())
    assert [c.model_dump() for c in items["21"].scheduler.changes] == [{"field": "due_date", "scheduler": due, "lms": None}]
    assert (items["23"].needs_detail, items["23"].scheduler.changes) == (True, [])


def test_undated_introduction_video_can_still_be_found_by_address(tmp_path):
    lms = {**_with(), SECTIONS: course_page(section(0, BOARDS[0], activity("vod", 21, "오리엔테이션"), heading="강의 개요")),
           REPORT: completion_report(("1", "오리엔테이션", ""))}
    pages = [raw_page("p0", ""), raw_page("p1", "내 제목", url=f"{HOST}/mod/vod/view.php?id=21")]
    match = _scheduler_of(tmp_path, pages, "21", lms)
    assert (match.state, match.page_id, match.changes) == ("registered", "p1", [])


def test_a_page_with_an_option_of_the_user_costs_nothing(tmp_path):
    pages = [raw_page("p1", "개인 일", status="보류", priority="나중에"), raw_page("p2", REPORT_TITLE, status="보류")]
    report = World(tmp_path, scheduler=pages).compare()
    match = _by_key(report)["23"].scheduler
    assert (report.status, match.state, match.status) == ("success", "registered", "보류")


OLD = "2026-07-02"
RECENT = "2026-07-03"


@pytest.mark.parametrize(("due", "status", "state"), [
    (OLD, "완료", "not_registered"), (RECENT, "완료", "registered"), (OLD, "시작 전", "registered"), (OLD, "폐기", "registered"), (None, "완료", "not_registered"),
], ids=["old-finished", "recent-finished", "old-open", "old-discarded", "undated-finished"])
def test_a_title_is_looked_up_only_among_the_pages_sync_sees(tmp_path, due, status, state):
    """Courses repeat titles such as "1주차 1차시 강의 시청" every term, and sync does not read old finished pages."""
    assert _scheduler_of(tmp_path, [raw_page("p1", REPORT_TITLE, due=due, status=status)]).state == state


def test_an_old_finished_page_is_still_found_by_its_address_and_never_blocks_a_new_one(tmp_path):
    other = f"{HOST}/mod/assign/view.php?id=99"
    pages = [raw_page("p1", REPORT_TITLE, due=OLD, status="완료", url=other), raw_page("p2", REPORT_TITLE, due="2026-10-01")]
    assert _scheduler_of(tmp_path, pages).page_id == "p2"
    (tmp_path / "second").mkdir()
    match = _scheduler_of(tmp_path / "second", [raw_page("p1", REPORT_TITLE, due=OLD, status="완료", url=REPORT_URL)])
    assert (match.state, match.matched_by, match.page_id) == ("registered", "url", "p1")


def test_scheduler_page_without_a_title_is_skipped_with_a_notice(tmp_path):
    report = World(tmp_path, scheduler=[raw_page("p1", "", url=REPORT_URL)]).compare()
    assert _by_key(report)["23"].scheduler.state == "not_registered"
    assert [n.code for n in report.notices] == ["SCHEDULER_PAGE_WITHOUT_TITLE"]
    assert report.status == "success"


def _broken(world: World) -> None:
    world.sdk.data_sources = MagicMock()
    world.sdk.data_sources.retrieve.side_effect = RuntimeError("비밀 값")


@pytest.mark.parametrize("configured", [False, True], ids=["not-configured", "failing"])
def test_lms_data_survives_without_notion(tmp_path, configured):
    world = World(tmp_path, scheduler=[] if configured else None)
    if configured:
        _broken(world)
    report = world.compare()
    assert (report.status, report.scheduler.status, report.scheduler.page_count) == ("partial_success", "unavailable", 0)
    assert len(report.items) == 4 and len(report.posts) == 3
    assert {i.scheduler.state for i in report.items} == {"unavailable"}
    assert [e.scope for e in report.errors] == ["notion"]
    assert "비밀 값" not in report.model_dump_json()
    assert [c.status for c in report.courses] == ["ok"]


def test_notion_is_only_read(tmp_path):
    world = World(tmp_path, scheduler=[raw_page("p1", "옛 제목", due="2026-01-01", url=REPORT_URL)])
    report = world.compare()
    assert report.scheduler.model_dump() == {"status": "ok", "page_count": 1}
    assert {call for call, _ in world.sdk.calls} == {"databases.retrieve", "data_sources.retrieve", "data_sources.query"}


# --- Posts ------------------------------------------------------------------


def test_posts_of_every_board_are_listed_with_the_board_kind(tmp_path):
    report = World(tmp_path, {OTHER: grid_list(grid_post("예시 팀 글", bwid="103"))}).compare()
    assert [(p.board_id, p.board_name, p.board_type.value, p.post_id, p.title, p.is_answered, p.is_secret) for p in report.posts] == [
        ("11", "공지사항", "notice", "101", "예시 공지", None, False),
        ("12", "질의응답", "qna", "102", "예시 질문", True, False),
        ("12", "질의응답", "qna", None, "비밀글입니다.", False, True),
        ("13", "팀 게시판", "other", "103", "예시 팀 글", None, False),
    ]
    post = report.posts[0]
    assert (post.course_id, post.course_name, post.author, post.created_at) == ("1", "예시 과목", "예시교수", "2026-09-07 10:20:30")


def test_posts_of_later_pages_are_listed(tmp_path):
    pages = {NOTICE: grid_list(grid_post("새 글", bwid="101"), pages=2), f"{NOTICE}&page=2": grid_list(grid_post("옛 글", bwid="100"), page=2, pages=2)}
    report = World(tmp_path, pages).compare()
    assert [p.title for p in report.posts if p.board_id == "11"] == ["새 글", "옛 글"]


def test_only_web_addresses_are_reported(tmp_path):
    """A caller may show these fields as links."""
    script = "javascript:alert(1)//view.php?id="
    video = VIDEO.replace(f"{HOST}/mod/vod/view.php?id=21", f"{script}21")
    pages = {
        **UNDATED, SECTIONS: UNDATED[SECTIONS].replace(VIDEO, video), REPORT_URL: assignment_page(DESCRIPTION, ATTACHMENT.replace(HOST, "javascript:alert(1)//")),
        NOTICE: PAGES[NOTICE].replace("https://example.invalid/mod/ubboard/article.php", "javascript:alert(1)//article.php"),
    }
    report = World(tmp_path, pages, scheduler=[raw_page("p1", "내 제목", url=f"{HOST}/mod/vod/view.php?id=21")]).compare(detail_ids=["23"])
    items = _by_key(report)
    assert (items["21"].url, items["21"].scheduler.state) == (f"{HOST}/mod/vod/view.php?id=21", "registered")
    assert ([a.url for a in items["23"].detail.attachments], report.posts[0].post_id, report.posts[0].url) == ([""], "101", "")
    assert "javascript:" not in report.model_dump_json()


def test_board_the_student_cannot_open_is_told(tmp_path):
    locked = activity("ubboard", 14, "조별 게시판", link=False)
    world = World(tmp_path, {SECTIONS: COURSE.replace(BOARDS[2], BOARDS[2] + locked)})
    report = world.compare()
    assert (report.status, len(report.posts)) == ("success", 3)
    assert [n.code for n in report.notices] == ["BOARD_NOT_AVAILABLE"]
    assert "예시 과목" in report.notices[0].message and "조별 게시판" in report.notices[0].message


def test_a_course_whose_only_board_is_locked_is_no_failure(tmp_path):
    pages = {**_with(), SECTIONS: course_page(section(5, activity("ubboard", 14, "조별 게시판", link=False), MATERIAL))}
    report = World(tmp_path, pages).compare()
    assert (report.status, report.errors, [n.code for n in report.notices]) == ("success", [], ["BOARD_NOT_AVAILABLE"])


def test_course_without_a_board_is_an_error_but_keeps_its_activities(tmp_path):
    report = World(tmp_path, {**_with(), SECTIONS: course_page(section(5, VIDEO))}).compare()
    assert [i.key for i in report.items] == ["21"]
    assert (report.status, [c.status for c in report.courses]) == ("partial_success", ["error"])


# --- Assignment details -----------------------------------------------------

UNDATED = {ASSIGN: assign_index(assign_row(23, "예시 보고서")), SECTIONS: COURSE.replace('<span class="timeclose">2026-10-01 23:59:00</span>', "")}
DESCRIPTION = "<p>두 쪽 이내로 쓰세요.</p><p>제출 기한: 2026-10-08 18:00</p>"
ATTACHMENT = f'<a href="{HOST}/pluginfile.php/1/mod_assign/introattachment/0/a.pdf">예시 양식.pdf (12KB)</a>'


def test_only_undated_assignments_need_detail(tmp_path):
    items = _by_key(World(tmp_path, UNDATED).compare())
    assert {k: (i.needs_detail, i.detail) for k, i in items.items()} == {"21": (False, None), "22": (False, None), "23": (True, None), "24": (False, None)}


def test_detail_opens_only_the_requested_assignment(tmp_path):
    world = World(tmp_path, {**UNDATED, REPORT_URL: assignment_page(DESCRIPTION, ATTACHMENT)})
    report = world.compare(detail_ids=["23"])
    item = _by_key(report)["23"]
    assert [url for url in world.requested if "/view.php" in url and "/mod/ubboard/" not in url and "/course/" not in url] == [REPORT_URL]
    assert "두 쪽 이내로 쓰세요." in item.detail.description
    assert [(a.filename, a.url.startswith(HOST), a.filesize) for a in item.detail.attachments] == [("예시 양식.pdf", True, "12KB")]
    assert (item.due_date, item.detail.due_date_from_text, item.needs_detail) == (datetime(2026, 10, 8, 18, 0, tzinfo=KST), True, False)
    assert report.status == "success"


def test_detail_without_a_deadline_settles_that_there_is_none(tmp_path):
    pages = {**UNDATED, REPORT_URL: assignment_page("<p>자유롭게 쓰세요.</p>")}
    due = "2026-10-08T23:59:00+09:00"
    item = _by_key(World(tmp_path, pages, scheduler=[raw_page("p1", REPORT_TITLE, due=due)]).compare(detail_ids=["23"]))["23"]
    assert (item.due_date, item.needs_detail, item.detail.due_date_from_text) == (None, False, False)
    assert [(c.field, c.lms) for c in item.scheduler.changes] == [("due_date", None)]


def test_detail_never_replaces_the_official_deadline(tmp_path):
    item = _by_key(World(tmp_path, {REPORT_URL: assignment_page(DESCRIPTION)}).compare(detail_ids=["23"]))["23"]
    assert (item.due_date, item.detail.due_date_from_text) == (datetime(2026, 10, 1, 23, 59, tzinfo=KST), False)


@pytest.mark.parametrize(("module_id", "code"), [("21", "DETAIL_NOT_ASSIGNMENT"), ("24", "DETAIL_NOT_ASSIGNMENT"), ("77", "DETAIL_NOT_FOUND")])
def test_detail_is_refused_for_anything_but_a_listed_assignment(tmp_path, module_id, code):
    world = World(tmp_path)
    report = world.compare(detail_ids=[module_id])
    assert not [url for url in world.requested if url.endswith(f"view.php?id={module_id}")]
    assert [(e.code, e.module_id) for e in report.errors] == [(code, module_id)]
    assert (report.status, [c.status for c in report.courses], len(report.items)) == ("partial_success", ["ok"], 4)


def test_detail_of_an_assignment_that_is_not_open_is_an_error(tmp_path):
    """Such an assignment does not ask for its detail, and its unknown deadline is not a removed one."""
    pages = {**_with(activity("assign", 23, "예시 보고서", link=False)), ASSIGN: assign_index()}
    world = World(tmp_path, pages, scheduler=[raw_page("p1", REPORT_TITLE, due="2026-10-08")])
    report = world.compare(detail_ids=["23"])
    item = _by_key(report)["23"]
    assert (item.is_available, item.needs_detail, item.scheduler.state, item.scheduler.changes) == (False, False, "registered", [])
    assert REPORT_URL not in world.requested
    assert [(e.code, e.module_id) for e in report.errors] == [("DETAIL_NOT_AVAILABLE", "23")]


@pytest.mark.parametrize("address", [ASSIGN, HOME], ids=["index", "course"])
def test_detail_of_a_number_that_could_not_be_looked_up_is_not_called_missing(tmp_path, address):
    report = World(tmp_path, {address: 500}).compare(detail_ids=["23"])
    assert [(e.code, e.module_id) for e in report.errors if e.module_id] == [("DETAIL_NOT_READ", "23")]


def test_files_the_student_handed_in_are_not_attachments(tmp_path):
    handed_in = "".join(
        f'<a href="{HOST}/pluginfile.php/1/{area}/3/mine.hwp">내 파일.hwp</a>'
        for area in ("assignsubmission_file/submission_files", "assignfeedback_editpdf/download")
    )
    page = assignment_page(DESCRIPTION, ATTACHMENT).replace("</body>", f"<table><tr><td>{handed_in}</td></tr></table></body>")
    item = _by_key(World(tmp_path, {**UNDATED, REPORT_URL: page}).compare(detail_ids=["23"]))["23"]
    assert [a.filename for a in item.detail.attachments] == ["예시 양식.pdf"]


@pytest.mark.parametrize("answer", [LOGIN_PAGE, UNKNOWN_PAGE, 500], ids=["login", "unknown", "500"])
def test_unreadable_detail_is_an_error_and_is_still_needed(tmp_path, answer):
    report = World(tmp_path, {**UNDATED, REPORT_URL: answer}).compare(detail_ids=["23"])
    item = _by_key(report)["23"]
    assert (item.needs_detail, item.detail) == (True, None)
    assert [(e.course_id, e.module_id) for e in report.errors] == [("1", "23")]
    assert [c.status for c in report.courses] == ["error"]


@pytest.mark.parametrize(("text", "due"), [
    ("제출 기한: 2026-10-08 24:00", datetime(2026, 10, 8, 23, 59, 59, tzinfo=KST)), ("2월 30일 23:59까지", None),
])
def test_impossible_time_in_the_text_costs_nothing(tmp_path, text, due):
    report = World(tmp_path, {**UNDATED, REPORT_URL: assignment_page(f"<p>{text}</p>")}).compare(detail_ids=["23"])
    assert (set(_by_key(report)), len(report.posts), report.errors) == ({"21", "22", "23", "24"}, 3, [])
    assert (_by_key(report)["23"].due_date, _by_key(report)["23"].detail.due_date_from_text) == (due, due is not None)


def test_failed_detail_costs_only_the_detail(tmp_path):
    """A half-read assignment page must not change what the lists say."""
    def fail_half_way(item, *_, **__):
        item.description_text, item.due_date = "제출 기한: 2026-10-08 18:00", NOW
        raise ValueError("예시")

    world = World(tmp_path, {**UNDATED, REPORT_URL: assignment_page(DESCRIPTION)})
    with patch("coursepilot.compare.collector.enrich_assessment_detail", fail_half_way):
        report = world.compare(detail_ids=["23"])
    item = _by_key(report)["23"]
    assert (len(report.items), len(report.posts), item.due_date, item.detail, item.needs_detail) == (4, 3, None, None, True)
    assert [e.module_id for e in report.errors] == ["23"]


# --- Summary ----------------------------------------------------------------


def test_summary_counts_what_the_lists_contain(tmp_path):
    report = World(tmp_path, UNDATED, scheduler=[raw_page("p1", "옛 제목", url=f"{HOST}/mod/quiz/view.php?id=24")]).compare()
    summary = report.summary
    assert (summary.course_count, summary.error_course_count, summary.item_count, summary.post_count, summary.error_count) == (1, 0, 4, 3, 0)
    assert summary.items_by_type.model_dump() == {"vod": 1, "material": 1, "assignment": 1, "quiz": 1}
    assert summary.items_by_state.model_dump() == {"registered": 1, "not_registered": 3, "ambiguous": 0, "unavailable": 0}
    assert (summary.changed_count, summary.due_today_count, summary.needs_detail_count) == (1, 0, 1)
