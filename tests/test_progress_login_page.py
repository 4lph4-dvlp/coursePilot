"""An expired session answers with a login page and HTTP 200; progress must not report that as 0 items."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from coursepilot.config import Settings
from coursepilot.progress import runner
from coursepilot.progress.runner import run_progress_pipeline
from coursepilot.scraper.models import CourseItem
from tests.board_pages import LOGIN_PAGE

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
    UBLOGS: "<html><body></body></html>",
    ASSIGN: "<html><body></body></html>",
    QUIZ_INDEX: "<html><body></body></html>",
    QUIZ: "<html><body></body></html>",
}


def _run(tmp_path: Path, pages: dict[str, str], valid_session: str = "old", browser_session: str = "old"):
    def answer(request: httpx.Request) -> httpx.Response:
        if f"MoodleSession={valid_session}" not in request.headers.get("cookie", ""):
            return httpx.Response(200, text=LOGIN_PAGE)
        return httpx.Response(200, text=pages[str(request.url)])

    client = httpx.Client(transport=httpx.MockTransport(answer), cookies={"MoodleSession": "old"})
    settings = Settings(
        lms_url=HOST,
        session_cache_path=tmp_path / "session.json",
        course_mappings_path=tmp_path / "course_mappings.json",
    )
    page = MagicMock()
    page.context.cookies.return_value = [{"name": "MoodleSession", "value": browser_session}]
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


def test_progress_uses_the_session_renewed_by_the_browser(tmp_path):
    report = _run(tmp_path, PAGES, valid_session="new", browser_session="new")
    assert (report.status, len(report.courses[0].all_items)) == ("success", 2)
