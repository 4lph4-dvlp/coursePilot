"""The read-only Scheduler path returns every page in any status and can never write."""

from unittest.mock import MagicMock, patch

import pytest

from coursepilot.config import Settings
from coursepilot.exceptions import ConfigError, NotionSchemaError, NotionTransportError
from coursepilot.notion.client import NotionClient
from coursepilot.notion.reader import read_scheduler_pages
from tests.scheduler_fakes import ReadOnlySdk, WriteAttempted, raw_page

SETTINGS = Settings(notion_token="예시", notion_database_id="database-1", _env_file=None)
PAGES = [
    raw_page("p1", "[예시] 1주차 보고서 제출", due="2026-03-05T23:59:00+09:00", status="완료"),
    raw_page("p2", "[예시] 버린 일", status="폐기"),
    raw_page("p3", "[예시] 새 일", due="2026-10-01"),
]


def _client(sdk: ReadOnlySdk) -> NotionClient:
    return NotionClient(settings=SETTINGS, sdk=sdk, sleep_fn=lambda _: None)


def test_every_page_is_read_in_any_status_and_without_a_filter():
    sdk = ReadOnlySdk(PAGES)
    pages = read_scheduler_pages(SETTINGS, client=_client(sdk))
    assert [(p.page_id, p.status) for p in pages] == [("p1", "완료"), ("p2", "폐기"), ("p3", "시작 전")]
    assert pages[0].due_date.isoformat() == "2026-03-05T23:59:00+09:00"
    queries = [kwargs for call, kwargs in sdk.calls if call == "data_sources.query"]
    assert len(queries) == 2 and all("filter" not in kwargs for kwargs in queries)


def test_reading_never_uses_a_write_method():
    client = MagicMock(wraps=_client(ReadOnlySdk(PAGES)))
    for name in ("create_page", "update_page", "mark_task_completed"):
        getattr(client, name).side_effect = WriteAttempted(name)
    pages = read_scheduler_pages(SETTINGS, client=client)
    assert {type(page).__name__ for page in pages} == {"ExistingPage"}
    assert {call[0] for call in client.method_calls} == {"resolve_target", "validate_scheduler_schema", "query_all_pages"}


def test_the_fake_sdk_really_refuses_writes():
    with pytest.raises(WriteAttempted):
        _client(ReadOnlySdk([])).mark_task_completed("p1")


def test_missing_notion_settings_are_an_error_before_any_request():
    with patch("coursepilot.notion.reader.NotionClient") as client, pytest.raises(ConfigError, match="NOTION_TOKEN"):
        read_scheduler_pages(Settings(_env_file=None))
    client.assert_not_called()


def test_failed_read_is_an_error():
    client = MagicMock()
    client.query_all_pages.side_effect = NotionTransportError("예시 실패")
    with pytest.raises(NotionTransportError):
        read_scheduler_pages(SETTINGS, client=client)


def test_options_that_the_user_added_do_not_hide_the_scheduler():
    pages = [raw_page("p1", "개인 일", status="보류"), raw_page("p2", "다른 일", priority="나중에"), raw_page("p3", "예시", priority="🔴 긴급 (P1)")]
    read = read_scheduler_pages(SETTINGS, client=_client(ReadOnlySdk(pages)))
    assert [(p.page_id, p.status, p.priority) for p in read] == [("p1", "보류", None), ("p2", "시작 전", None), ("p3", "시작 전", "P1")]


@pytest.mark.parametrize("page", [raw_page("p1", "개인 일", status="보류"), raw_page("p1", "개인 일", priority="나중에")], ids=["status", "priority"])
def test_sync_still_refuses_options_it_does_not_know(page):
    """sync writes the priority, so it must not take an unknown one for an empty one."""
    with pytest.raises(ValueError):
        _client(ReadOnlySdk([page])).query_existing_pages("source-1")


def test_schema_is_checked_before_any_page_is_read():
    sdk = ReadOnlySdk(PAGES)
    with patch.dict("tests.scheduler_fakes.SCHEMA", {"상태": {"type": "select", "select": {"options": []}}}), pytest.raises(NotionSchemaError):
        read_scheduler_pages(SETTINGS, client=_client(sdk))
    assert "data_sources.query" not in {call for call, _ in sdk.calls}
