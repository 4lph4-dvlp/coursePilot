"""A login page or an unknown page comes with HTTP 200; progress must not report that as 0 items."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from coursepilot.config import Settings
from coursepilot.progress import runner
from coursepilot.progress.runner import run_progress_pipeline
from coursepilot.scraper.models import CourseItem
from tests.board_pages import LOGIN_PAGE
from tests.lms_pages import NO_ASSIGNMENTS, completion_report, quiz_index, quiz_row

HOST = "https://example.invalid"
HOME = f"{HOST}/course/view.php?id=1"
SECTIONS = f"{HOST}/course/view.php?id=1&mode=sections"
UBLOGS = f"{HOST}/report/ublogs/completion.php?id=1"
ASSIGN = f"{HOST}/mod/assign/index.php?id=1"
QUIZ_INDEX = f"{HOST}/mod/quiz/index.php?id=1"
QUIZ = f"{HOST}/mod/quiz/view.php?id=30"

NEW_HOME = '<html><body><div class="coursemos-course-main"></div></body></html>'
COURSE_PAGE = """
<html><body><ul><li class="section" id="section-1"><h3 class="sectionname">1주차</h3><ul>
  <li class="activity vod modtype_vod" id="module-10"><a href="/mod/vod/view.php?id=10">
    <span class="instancename">예시 영상</span></a></li>
  <li class="activity quiz modtype_quiz" id="module-30"><a href="/mod/quiz/view.php?id=30">
    <span class="instancename">예시 퀴즈</span></a></li>
</ul></li></ul></body></html>"""
PAGES = {
    HOME: NEW_HOME,
    SECTIONS: COURSE_PAGE,
    UBLOGS: completion_report(("1", "예시 영상", "완료", "vod/10")),
    ASSIGN: NO_ASSIGNMENTS,
    QUIZ_INDEX: quiz_index(quiz_row(30, "예시 퀴즈")),
    QUIZ: "<html><body></body></html>",
}


def _run(tmp_path: Path, pages: dict[str, str | int], valid_session: str = "old", browser_session: str = "old"):
    def answer(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(HOST) and f"MoodleSession={valid_session}" not in request.headers.get("cookie", ""):
            return httpx.Response(200, text=LOGIN_PAGE)
        page = pages[str(request.url)]
        if isinstance(page, str) and page.startswith("https://"):
            return httpx.Response(302, headers={"location": page})
        return httpx.Response(page) if isinstance(page, int) else httpx.Response(200, text=page)

    client = httpx.Client(transport=httpx.MockTransport(answer), cookies={"MoodleSession": "old"}, follow_redirects=True)
    settings = Settings(
        lms_url=HOST,
        session_cache_path=tmp_path / "session.json",
        course_mappings_path=tmp_path / "course_mappings.json",
    )
    page = MagicMock()
    page.context.cookies.return_value = [
        {"name": "MoodleSession", "value": browser_session, "domain": "example.invalid", "path": "/"}
    ]
    course = CourseItem(course_id="1", raw_name="예시 과목", clean_name="예시 과목", url=HOME)
    with patch.object(runner, "SessionManager") as manager, patch.object(
        runner, "get_authenticated_httpx_client", return_value=client
    ), patch.object(runner, "extract_courses", return_value=[course]):
        manager.return_value.__enter__.return_value.get_authenticated_page.return_value = page
        return run_progress_pipeline(settings=settings)


def test_readable_course_is_ok(tmp_path):
    report = _run(tmp_path, PAGES)
    assert (report.status, report.errors, len(report.courses[0].all_items)) == ("success", [], 2)


@pytest.mark.parametrize("address", [HOME, SECTIONS, UBLOGS, ASSIGN, QUIZ_INDEX, QUIZ],
                         ids=["home", "sections", "ublogs", "assign", "quiz-index", "quiz"])
def test_login_page_is_an_error(tmp_path, address):
    report = _run(tmp_path, {**PAGES, address: LOGIN_PAGE})
    assert report.status == "error"
    assert [c.status for c in report.courses] == ["error"]
    assert [e.course_id for e in report.errors] == ["1"]


@pytest.mark.parametrize("answer", [
    "<html><body><p>점검 중</p></body></html>",
    '<html><body><form><input name="userPw" type="password"></form></body></html>',
], ids=["maintenance", "single-sign-on"])
@pytest.mark.parametrize("address", [HOME, SECTIONS, ASSIGN, QUIZ_INDEX], ids=["home", "sections", "assign", "quiz-index"])
def test_unknown_page_is_an_error(tmp_path, address, answer):
    report = _run(tmp_path, {**PAGES, address: answer})
    assert (report.status, [c.status for c in report.courses], [e.course_id for e in report.errors]) == ("error", ["error"], ["1"])


@pytest.mark.parametrize("answer", ["<html><body><p>점검 중</p></body></html>", 500], ids=["unknown", "500"])
def test_unreadable_completion_report_is_told_when_a_video_depends_on_it(tmp_path, answer):
    report = _run(tmp_path, {**PAGES, UBLOGS: answer})
    assert (report.status, report.errors, len(report.courses[0].all_items)) == ("partial_success", [], 2)
    assert [n.code for n in report.notices] == ["COMPLETION_REPORT_UNREADABLE"]
    assert "예시 과목" in report.notices[0].message and "1개" in report.notices[0].message

    marked = COURSE_PAGE.replace("activity vod", "activity activity-incomplete vod")
    report = _run(tmp_path, {**PAGES, UBLOGS: answer, SECTIONS: marked})
    assert (report.status, report.notices) == ("success", [])


def test_completion_report_without_rows_is_no_failure(tmp_path):
    report = _run(tmp_path, {**PAGES, UBLOGS: completion_report()})
    assert (report.status, report.notices) == ("success", [])


def test_error_never_shows_the_address_of_the_request(tmp_path, caplog):
    address = "https://sso.invalid/login?ticket=TICKETVALUE"
    report = _run(tmp_path, {**PAGES, HOME: address, address: 403})
    assert "403" in report.errors[0].message and "403" in report.courses[0].error_message
    assert "TICKETVALUE" not in report.model_dump_json() + caplog.text


def test_progress_uses_the_session_renewed_by_the_browser(tmp_path):
    report = _run(tmp_path, PAGES, valid_session="new", browser_session="new")
    assert (report.status, len(report.courses[0].all_items)) == ("success", 2)
