"""Unit tests for materials downloader module."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch
import httpx
import pytest

from coursepilot.config import Settings
from coursepilot.materials.downloader import (
    ViewOnlyMaterialError,
    download_material_file,
    download_material_via_browser,
    get_authenticated_httpx_client,
    mark_material_viewed,
    use_browser_session,
)
from coursepilot.materials.models import MaterialItem


@pytest.fixture
def sample_item() -> MaterialItem:
    return MaterialItem(
        course_id="101",
        course_name="자료구조",
        week_number=1,
        module_id="8001",
        title="1주차 강의자료.pdf",
        url="https://lxp.kau.ac.kr/mod/ubfile/view.php?id=8001",
    )


def test_mark_material_viewed_success(sample_item):
    mock_client = MagicMock(spec=httpx.Client)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_client.get.return_value = mock_resp

    result = mark_material_viewed(mock_client, sample_item)
    assert result is True
    mock_client.get.assert_called_once_with(sample_item.url)


def test_mark_material_viewed_failure(sample_item):
    mock_client = MagicMock(spec=httpx.Client)
    mock_resp = MagicMock()
    mock_resp.status_code = 404
    mock_client.get.return_value = mock_resp

    result = mark_material_viewed(mock_client, sample_item)
    assert result is False


def test_download_material_file_direct_binary(tmp_path: Path, sample_item):
    mock_client = MagicMock(spec=httpx.Client)
    mock_response = MagicMock()
    mock_response.url = "https://lxp.kau.ac.kr/pluginfile.php/123/mod_ubfile/content/1/lecture.pdf"
    mock_response.headers = {
        "content-type": "application/pdf",
        "content-disposition": 'attachment; filename="lecture.pdf"',
        "content-length": "12",
    }
    mock_response.iter_bytes.return_value = [b"hello ", b"world!"]
    mock_response.raise_for_status.return_value = None

    # Context manager for client.stream
    mock_client.stream.return_value.__enter__.return_value = mock_response

    target_dir = tmp_path / "자료구조" / "W1"
    saved_path, size, is_skipped = download_material_file(mock_client, sample_item, target_dir)

    assert saved_path == target_dir / "lecture.pdf"
    assert saved_path.exists()
    assert saved_path.read_bytes() == b"hello world!"
    assert size == 12
    assert is_skipped is False


def test_download_material_file_skip_duplicate(tmp_path: Path, sample_item):
    mock_client = MagicMock(spec=httpx.Client)
    target_dir = tmp_path / "자료구조" / "W1"
    target_dir.mkdir(parents=True, exist_ok=True)
    existing_file = target_dir / "lecture.pdf"
    existing_file.write_bytes(b"1234567890")

    mock_response = MagicMock()
    mock_response.url = "https://lxp.kau.ac.kr/pluginfile.php/123/mod_ubfile/content/1/lecture.pdf"
    mock_response.headers = {
        "content-type": "application/pdf",
        "content-disposition": 'attachment; filename="lecture.pdf"',
        "content-length": "10",
    }
    mock_response.raise_for_status.return_value = None
    mock_client.stream.return_value.__enter__.return_value = mock_response

    saved_path, size, is_skipped = download_material_file(mock_client, sample_item, target_dir)

    assert saved_path == existing_file
    assert size == 10
    assert is_skipped is True
    # iter_bytes should not be called when skipped
    mock_response.iter_bytes.assert_not_called()


def test_download_material_file_overwrite_different_size(tmp_path: Path, sample_item):
    mock_client = MagicMock(spec=httpx.Client)
    target_dir = tmp_path / "자료구조" / "W1"
    target_dir.mkdir(parents=True, exist_ok=True)
    existing_file = target_dir / "lecture.pdf"
    existing_file.write_bytes(b"old")  # length 3 != 10

    mock_response = MagicMock()
    mock_response.url = "https://lxp.kau.ac.kr/pluginfile.php/123/mod_ubfile/content/1/lecture.pdf"
    mock_response.headers = {
        "content-type": "application/pdf",
        "content-disposition": 'attachment; filename="lecture.pdf"',
        "content-length": "10",
    }
    mock_response.iter_bytes.return_value = [b"0123456789"]
    mock_response.raise_for_status.return_value = None
    mock_client.stream.return_value.__enter__.return_value = mock_response

    saved_path, size, is_skipped = download_material_file(mock_client, sample_item, target_dir)

    assert saved_path == existing_file
    assert size == 10
    assert is_skipped is False
    assert saved_path.read_bytes() == b"0123456789"


def test_download_material_file_embedded_html_viewer(tmp_path: Path, sample_item):
    mock_client = MagicMock(spec=httpx.Client)

    # First call: HTML page with iframe
    html_content = '<iframe src="https://lxp.kau.ac.kr/pluginfile.php/456/slides.pdf"></iframe>'
    resp_html = MagicMock()
    resp_html.url = "https://lxp.kau.ac.kr/mod/ubfile/view.php?id=8001"
    resp_html.headers = {"content-type": "text/html; charset=utf-8"}
    resp_html.read.return_value = html_content.encode("utf-8")
    resp_html.raise_for_status.return_value = None

    # Second call: Binary stream
    resp_bin = MagicMock()
    resp_bin.url = "https://lxp.kau.ac.kr/pluginfile.php/456/slides.pdf"
    resp_bin.headers = {
        "content-type": "application/pdf",
        "content-disposition": 'attachment; filename="slides.pdf"',
        "content-length": "6",
    }
    resp_bin.iter_bytes.return_value = [b"slides"]
    resp_bin.raise_for_status.return_value = None

    cm_html = MagicMock()
    cm_html.__enter__.return_value = resp_html
    cm_bin = MagicMock()
    cm_bin.__enter__.return_value = resp_bin

    mock_client.stream.side_effect = [cm_html, cm_bin]

    target_dir = tmp_path / "자료구조" / "W1"
    saved_path, size, is_skipped = download_material_file(mock_client, sample_item, target_dir)

    assert saved_path.name == "slides.pdf"
    assert is_skipped is False
    assert mock_client.stream.call_count == 2


def test_coursemos_document_viewer_reports_no_original_file(tmp_path: Path, sample_item):
    client = MagicMock(spec=httpx.Client)
    page = MagicMock()
    page.url = sample_item.url
    page.headers = {"content-type": "text/html"}
    page.read.return_value = b'<a href="/mod/ubfile/viewer.php?id=8001">View</a>'
    page.raise_for_status.return_value = None
    client.stream.return_value.__enter__.return_value = page
    viewer = MagicMock()
    viewer.url = "https://lxp.kau.ac.kr/local/csmsdoc/?id=8001"
    viewer.headers = {"content-type": "text/html"}
    viewer.text = "<html><body>Document viewer</body></html>"
    viewer.raise_for_status.return_value = None
    client.get.return_value = viewer

    target = tmp_path / "W1"
    with pytest.raises(ViewOnlyMaterialError, match="브라우저에서 확인"):
        download_material_file(client, sample_item, target)
    assert not target.exists()


def test_coursemos_document_viewer_button_saves_file(tmp_path: Path, sample_item):
    page = MagicMock()
    viewer_page = page.context.new_page.return_value
    viewer_page.url = sample_item.url
    button = MagicMock()
    button.count.side_effect = [0, 1]
    viewer_link = MagicMock()
    viewer_link.count.return_value = 1
    viewer_link.first.get_attribute.return_value = "/mod/ubfile/viewer.php?id=8001"
    viewer_page.locator.side_effect = [button, viewer_link, button]
    download = viewer_page.expect_download.return_value.__enter__.return_value.value
    download.suggested_filename = "lecture.pdf"
    download.failure.return_value = None
    download.save_as.side_effect = lambda path: Path(path).write_bytes(b"real pdf bytes")

    saved_path, size, skipped = download_material_via_browser(
        page, sample_item, tmp_path / "W1"
    )

    assert saved_path.read_bytes() == b"real pdf bytes"
    assert size == 14
    assert skipped is False
    assert not saved_path.with_suffix(".pdf.tmp").exists()
    viewer_page.goto.assert_any_call(
        "https://lxp.kau.ac.kr/mod/ubfile/viewer.php?id=8001",
        wait_until="domcontentloaded",
    )
    button.first.click.assert_called_once()
    viewer_page.close.assert_called_once()


def test_download_material_file_cleanup_on_error(tmp_path: Path, sample_item):
    mock_client = MagicMock(spec=httpx.Client)
    mock_response = MagicMock()
    mock_response.url = "https://lxp.kau.ac.kr/pluginfile.php/123/mod_ubfile/content/1/lecture.pdf"
    mock_response.headers = {
        "content-type": "application/pdf",
        "content-disposition": 'attachment; filename="lecture.pdf"',
        "content-length": "100",
    }
    mock_response.iter_bytes.side_effect = IOError("Network drop")
    mock_response.raise_for_status.return_value = None
    mock_client.stream.return_value.__enter__.return_value = mock_response

    target_dir = tmp_path / "자료구조" / "W1"
    with pytest.raises(IOError, match="Network drop"):
        download_material_file(mock_client, sample_item, target_dir)

    # .tmp file must be cleaned up
    tmp_files = list(target_dir.glob("*.tmp"))
    assert len(tmp_files) == 0


def test_get_authenticated_httpx_client(tmp_path: Path):
    cache_file = tmp_path / "session.json"
    cache_file.write_text(
        json.dumps({
            "cookies": [
                {"name": "MoodleSession", "value": "test_moodle_session_val", "domain": "lxp.kau.ac.kr", "path": "/"},
                {"name": "OTHER", "value": "xyz", "domain": ".kau.ac.kr", "path": "/"},
            ]
        }),
        encoding="utf-8",
    )

    settings = Settings(session_cache_path=cache_file, lms_url="https://lxp.kau.ac.kr")
    client = get_authenticated_httpx_client(settings)

    assert client.cookies.get("MoodleSession") == "test_moodle_session_val"
    assert client.headers["referer"] == "https://lxp.kau.ac.kr"


COOKIES = [
    {"name": "MoodleSession", "value": "old", "domain": "lms.example.invalid", "path": "/"},
    {"name": "LANG", "value": "ko", "domain": ".example.invalid", "path": "/"},
    {"name": "SSO", "value": "ticket", "domain": "sso.invalid", "path": "/"},
]


def _sent_cookies(client: httpx.Client, url: str) -> str:
    """The Cookie header the client would send to this address."""
    return client.build_request("GET", url).headers.get("cookie", "")


def _client_from(cookies: list[dict], tmp_path: Path, cached: bool) -> httpx.Client:
    settings = Settings(session_cache_path=tmp_path / "session.json", lms_url="https://lms.example.invalid")
    manager = MagicMock()
    manager.get_authenticated_page.return_value.context.cookies.return_value = cookies
    if cached:
        settings.session_cache_path.write_text(json.dumps({"cookies": cookies}), encoding="utf-8")
    return get_authenticated_httpx_client(settings, session_manager=manager)


@pytest.mark.parametrize("cached", [True, False], ids=["cache", "browser"])
def test_every_cookie_goes_only_to_its_own_site(tmp_path, cached):
    client = _client_from(COOKIES, tmp_path, cached)
    assert _sent_cookies(client, "https://lms.example.invalid/course/view.php?id=1") == "MoodleSession=old; LANG=ko"
    assert _sent_cookies(client, "https://sso.invalid/login") == "SSO=ticket"
    for foreign in ("https://other.invalid/", "https://lms.example.invalid.other.invalid/", "https://notlms.example.invalid.evil/"):
        assert _sent_cookies(client, foreign) == ""


def test_the_browser_session_replaces_the_expired_one(tmp_path):
    client = _client_from(COOKIES, tmp_path, cached=True)
    page = MagicMock()
    page.context.cookies.return_value = [{**COOKIES[0], "value": "new"}, COOKIES[2]]
    use_browser_session(client, page)
    assert _sent_cookies(client, "https://lms.example.invalid/") == "MoodleSession=new"
    assert _sent_cookies(client, "https://other.invalid/") == ""
