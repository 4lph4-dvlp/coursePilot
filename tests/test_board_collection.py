"""Boards are read from the current course layout, and a failure never looks like an empty board."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from coursepilot.board import runner
from coursepilot.board.runner import run_board_pipeline, view_board_article
from coursepilot.config import Settings
from coursepilot.scraper.models import CourseItem
from tests.board_pages import EMPTY_ROW, LOGIN_PAGE, grid_list, grid_post

HOST = "https://example.invalid"
HOME = f"{HOST}/course/view.php?id=1"
SECTIONS = f"{HOST}/course/view.php?id=1&mode=sections"
NOTICE = f"{HOST}/mod/ubboard/view.php?id=11"
QNA = f"{HOST}/mod/ubboard/view.php?id=12"
ARTICLE = f"{HOST}/mod/ubboard/article.php?keyfield&keyword&listsize=15&page=1&categoryid&bwid={{}}&id=1"

NEW_HOME = '<html><body><div class="coursemos-course-main"><a href="/mod/ubboard/view.php?id=11">더보기</a></div></body></html>'
ARTICLE_PAGE = '<div class="ubboard_view"><div class="subject">안내</div><div class="content"><p>본문</p></div></div>'


def _course_page(*boards: tuple[int, str]) -> str:
    items = "".join(
        f'<li class="activity ubboard modtype_ubboard" id="module-{i}"><a href="/mod/ubboard/view.php?id={i}">{name}</a></li>'
        for i, name in boards
    )
    return f'<html><body><ul><li class="activity vod modtype_vod" id="module-90"></li>{items}</ul></body></html>'


NOTICE_ONLY = _course_page((11, "공지사항"))
BOTH = _course_page((11, "공지사항"), (12, "질의응답"))


SECRET_ADDRESS = "https://sso.invalid/login?ticket=TICKETVALUE"


class Lms:
    """A fake LMS: known addresses answer with a page or a status code, the rest with 404."""

    def __init__(self, tmp_path: Path, pages: dict[str, str | int]):
        self.pages = pages
        self.requested: list[str] = []
        self.valid_session: str | None = None
        self.settings = Settings(
            lms_url=HOST,
            session_cache_path=tmp_path / "session.json",
            course_mappings_path=tmp_path / "course_mappings.json",
        )
        self.page = MagicMock()
        self.page.locator.return_value.first.count.return_value = 0
        self.page.context.cookies.return_value = []

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requested.append(str(request.url))
        if self.valid_session and f"MoodleSession={self.valid_session}" not in request.headers.get("cookie", ""):
            return httpx.Response(200, text=LOGIN_PAGE)
        page = self.pages.get(str(request.url), 404)
        if isinstance(page, str) and page.startswith("https://"):
            return httpx.Response(302, headers={"location": page})
        return httpx.Response(page) if isinstance(page, int) else httpx.Response(200, text=page)

    def call(self, function, *args, **kwargs):
        client = httpx.Client(transport=httpx.MockTransport(self._answer), cookies={"MoodleSession": "old"}, follow_redirects=True)
        course = CourseItem(course_id="1", raw_name="예시 과목", clean_name="예시 과목", url=HOME)
        with patch.object(runner, "SessionManager") as manager, patch.object(
            runner, "get_authenticated_httpx_client", return_value=client
        ), patch.object(runner, "extract_courses", return_value=[course]):
            manager.return_value.__enter__.return_value.get_authenticated_page.return_value = self.page
            return function(*args, settings=self.settings, **kwargs)

    def report(self, scope: str = "notices", **kwargs):
        return self.call(run_board_pipeline, command_scope=scope, **kwargs)


def _titles(report) -> list[str]:
    return [p.title for c in report.courses for p in c.notices + c.qna]


def test_boards_are_found_on_the_sections_page(tmp_path):
    lms = Lms(tmp_path, {HOME: NEW_HOME, SECTIONS: NOTICE_ONLY, NOTICE: grid_list(grid_post("새 안내", bwid="5"))})
    report = lms.report()
    assert _titles(report) == ["새 안내"]
    assert report.errors == []


def test_single_post_view_finds_boards_on_the_sections_page(tmp_path):
    lms = Lms(tmp_path, {
        HOME: NEW_HOME, SECTIONS: NOTICE_ONLY,
        NOTICE: grid_list(grid_post("새 안내", bwid="5")), ARTICLE.format(5): ARTICLE_PAGE,
    })
    assert lms.call(view_board_article, "5").content == "본문"


def test_empty_board_is_zero_posts_without_an_error(tmp_path):
    report = Lms(tmp_path, {HOME: NOTICE_ONLY, NOTICE: grid_list(EMPTY_ROW)}).report()
    assert [c.notices for c in report.courses] == [[]]
    assert report.errors == []


@pytest.mark.parametrize("pages", [
    {HOME: _course_page()},
    {HOME: _course_page((12, "질의응답"))},
    {HOME: LOGIN_PAGE},
    {HOME: NOTICE_ONLY, NOTICE: LOGIN_PAGE},
    {HOME: NOTICE_ONLY, NOTICE: "<html><body>새 화면</body></html>"},
], ids=["no-board", "no-notice-board", "login-course", "login-board", "unknown-list"])
def test_course_that_could_not_be_read_is_an_error(tmp_path, pages):
    report = Lms(tmp_path, pages).report()
    assert [(e["course_id"], e["course_name"]) for e in report.errors] == [("1", "예시 과목")]
    assert report.errors[0]["error"]
    assert report.courses == []
    assert report.summary.total_courses == 1


def test_login_page_error_says_how_to_recover(tmp_path):
    report = Lms(tmp_path, {HOME: LOGIN_PAGE}).report()
    assert "로그인" in report.errors[0]["error"]
    assert "--relogin" in report.errors[0]["error"]


def test_course_without_a_qna_board_is_not_an_error_for_qna(tmp_path):
    report = Lms(tmp_path, {HOME: NOTICE_ONLY}).report("qna")
    assert [c.qna for c in report.courses] == [[]]
    assert report.errors == []


def test_unreadable_board_keeps_posts_of_the_other_boards(tmp_path):
    lms = Lms(tmp_path, {HOME: BOTH, NOTICE: grid_list(grid_post("새 안내", bwid="5")), QNA: 500})
    report = lms.report("board")
    assert _titles(report) == ["새 안내"]
    assert [e["board_id"] for e in report.errors] == ["12"]
    assert report.summary.total_courses == 1


def test_single_post_view_skips_an_unreadable_board(tmp_path):
    lms = Lms(tmp_path, {
        HOME: BOTH, NOTICE: 500, QNA: grid_list(grid_post("예시 질문", bwid="7")), ARTICLE.format(7): ARTICLE_PAGE,
    })
    assert lms.call(view_board_article, "7").title == "예시 질문"


def test_boards_use_the_session_renewed_by_the_browser(tmp_path):
    """The client copies cookies before the browser finds the session expired and logs in again."""
    lms = Lms(tmp_path, {HOME: NOTICE_ONLY, NOTICE: grid_list(grid_post("새 안내", bwid="5")), ARTICLE.format(5): ARTICLE_PAGE})
    lms.valid_session = "new"
    lms.page.context.cookies.return_value = [{"name": "MoodleSession", "value": "new", "domain": "example.invalid", "path": "/"}]
    assert _titles(lms.report()) == ["새 안내"]
    assert lms.call(view_board_article, "5").content == "본문"


@pytest.mark.parametrize("answer", [500, LOGIN_PAGE, "<html><body><h2>새 화면</h2></body></html>"], ids=["500", "login", "unknown"])
def test_failed_detail_is_reported_and_not_marked_read(tmp_path, answer):
    lms = Lms(tmp_path, {
        HOME: NOTICE_ONLY,
        NOTICE: grid_list(grid_post("첫 글", bwid="6"), grid_post("둘째 글", bwid="5")),
        ARTICLE.format(6): answer, ARTICLE.format(5): ARTICLE_PAGE,
    })
    report = lms.report(detail=True)
    assert [(p.title, p.content, p.is_read) for p in report.courses[0].notices] == [("첫 글", None, False), ("둘째 글", "본문", True)]
    assert [(e["course_id"], e["board_id"], e["post_id"]) for e in report.errors] == [("1", "11", "6")]


def _numbered_pages(count: int) -> dict[str, str | int]:
    pages: dict[str, str | int] = {HOME: NOTICE_ONLY}
    for n in range(1, count + 1):
        pages[NOTICE if n == 1 else f"{NOTICE}&page={n}"] = grid_list(grid_post(f"{n}쪽 글", bwid=str(n)), page=n, pages=count)
    return pages


def test_all_reads_every_page(tmp_path):
    report = Lms(tmp_path, _numbered_pages(3)).report(fetch_all=True)
    assert _titles(report) == ["1쪽 글", "2쪽 글", "3쪽 글"]
    assert report.errors == []


def test_without_all_only_the_first_page_is_read(tmp_path):
    lms = Lms(tmp_path, _numbered_pages(3))
    assert _titles(lms.report()) == ["1쪽 글"]
    assert lms.requested == [HOME, NOTICE]


def test_all_stops_when_a_page_repeats(tmp_path):
    same = grid_list(grid_post("같은 글", bwid="1"), pages=9)
    lms = Lms(tmp_path, {HOME: NOTICE_ONLY, NOTICE: same, **{f"{NOTICE}&page={n}": same for n in range(2, 10)}})
    report = lms.report(fetch_all=True)
    assert _titles(report) == ["같은 글"]
    assert lms.requested == [HOME, NOTICE, f"{NOTICE}&page=2"]
    assert [e["board_id"] for e in report.errors] == ["11"]


@pytest.mark.parametrize(("page", "old", "new"), [
    (1, '<span class="total">3</span>', '<span class="total">3쪽</span>'), (2, '<span class="total">3</span>', ""),
], ids=["total-with-a-unit", "later-page-without-a-total"])
def test_all_never_stops_early_without_an_error(tmp_path, page, old, new):
    pages = _numbered_pages(3)
    address = NOTICE if page == 1 else f"{NOTICE}&page={page}"
    pages[address] = pages[address].replace(old, new)
    report = Lms(tmp_path, pages).report(fetch_all=True)
    assert _titles(report) == [f"{n}쪽 글" for n in range(1, page + 1)]
    assert [e["board_id"] for e in report.errors] == ["11"]


def test_all_reads_on_when_a_later_page_shows_no_paging(tmp_path):
    pages = _numbered_pages(3)
    pages[f"{NOTICE}&page=2"] = grid_list(grid_post("2쪽 글", bwid="2"), page=2, pages=1)
    report = Lms(tmp_path, pages).report(fetch_all=True)
    assert (_titles(report), report.errors) == (["1쪽 글", "2쪽 글", "3쪽 글"], [])


def test_all_reports_a_board_longer_than_the_page_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "MAX_BOARD_PAGES", 2)
    lms = Lms(tmp_path, _numbered_pages(4))
    report = lms.report(fetch_all=True)
    assert _titles(report) == ["1쪽 글", "2쪽 글"]
    assert [e["board_id"] for e in report.errors] == ["11"]


def test_all_keeps_the_pages_read_before_a_failure(tmp_path):
    pages = _numbered_pages(3)
    pages[f"{NOTICE}&page=2"] = 500
    report = Lms(tmp_path, pages).report(fetch_all=True)
    assert _titles(report) == ["1쪽 글"]
    assert [e["board_id"] for e in report.errors] == ["11"]


def test_single_post_view_searches_later_pages(tmp_path):
    lms = Lms(tmp_path, {**_numbered_pages(3), ARTICLE.format(3): ARTICLE_PAGE})
    assert lms.call(view_board_article, "3").title == "3쪽 글"


@pytest.mark.parametrize("address", [HOME, NOTICE, ARTICLE.format(5)], ids=["course", "board", "post"])
def test_error_shows_the_status_but_never_the_address(tmp_path, capfd, caplog, address):
    """A redirect to a login service can carry a ticket in its address, and the report may be forwarded."""
    pages = {HOME: NOTICE_ONLY, NOTICE: grid_list(grid_post("새 안내", bwid="5")), ARTICLE.format(5): ARTICLE_PAGE, SECRET_ADDRESS: 403}
    report = Lms(tmp_path, {**pages, address: SECRET_ADDRESS}).report(detail=True)
    assert len(report.errors) == 1 and "403" in report.errors[0]["error"]
    output = capfd.readouterr()
    for text in (report.model_dump_json(), output.out, output.err, caplog.text):
        assert "TICKETVALUE" not in text and "sso.invalid" not in text


@pytest.mark.parametrize(("pages", "reason"), [
    ({HOME: LOGIN_PAGE}, "--relogin"), ({HOME: NOTICE_ONLY, NOTICE: LOGIN_PAGE}, "--relogin"), ({HOME: NOTICE_ONLY, NOTICE: SECRET_ADDRESS, SECRET_ADDRESS: 403}, "403"),
], ids=["login-course", "login-board", "refused-board"])
def test_single_post_view_says_what_could_not_be_read(tmp_path, pages, reason):
    with pytest.raises(ValueError, match="'5'를 찾을 수 없습니다") as caught:
        Lms(tmp_path, pages).call(view_board_article, "5")
    assert reason in str(caught.value) and "TICKETVALUE" not in str(caught.value)


def test_single_post_view_of_an_unknown_number_has_no_other_reason(tmp_path):
    with pytest.raises(ValueError) as caught:
        Lms(tmp_path, {HOME: NOTICE_ONLY, NOTICE: grid_list(EMPTY_ROW)}).call(view_board_article, "5")
    assert str(caught.value) == "게시글 ID 또는 번호 '5'를 찾을 수 없습니다."
