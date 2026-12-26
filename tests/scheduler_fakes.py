"""An invented Notion Scheduler that can be read but raises on every write."""

from typing import Any


class WriteAttempted(AssertionError):
    """A read-only command tried to change Notion."""


def _options(*names: str) -> dict[str, Any]:
    return {"options": [{"name": name} for name in names]}


SCHEMA = {
    "이름": {"type": "title", "title": {}},
    "구분": {"type": "multi_select", "multi_select": _options("학업")},
    "tag": {"type": "multi_select", "multi_select": _options()},
    "DueDate": {"type": "date", "date": {}},
    "Plan": {"type": "date", "date": {}},
    "우선순위": {"type": "select", "select": _options("🔴 긴급 (P1)", "🟡 중요 (P2)", "🔵 보통 (P3)", "⚪ 낮음 (P4)")},
    "상태": {"type": "status", "status": _options("시작 전", "진행 중", "완료", "폐기")},
    "메모": {"type": "rich_text", "rich_text": {}},
}


def raw_page(
    page_id: str, title: str, *, due: str | None = None, status: str = "시작 전", url: str = "", priority: str = ""
) -> dict:
    """One page as the Notion API returns it; `url` is the LMS link that sync writes into the memo."""
    return {
        "id": page_id,
        "properties": {
            "이름": {"title": [{"plain_text": title}] if title else []},
            "DueDate": {"date": {"start": due} if due else None},
            "상태": {"status": {"name": status}},
            "우선순위": {"select": {"name": priority} if priority else None},
            "메모": {"rich_text": [{"plain_text": f"LMS 바로가기: {url}"}] if url else []},
        },
    }


class ReadOnlySdk:
    """The three read calls work and are recorded; any other SDK call raises."""

    def __init__(self, pages: list[dict]) -> None:
        self._rows = pages
        self.calls: list[tuple[str, dict]] = []
        self.databases = _Endpoint(self, "databases", retrieve=self._database)
        self.data_sources = _Endpoint(self, "data_sources", retrieve=lambda **_: {"properties": SCHEMA}, query=self._query)
        self.pages = _Endpoint(self, "pages")

    def _database(self, **_: Any) -> dict:
        return {"title": [{"plain_text": "예시 일정"}], "data_sources": [{"id": "source-1", "name": "예시 일정"}]}

    def _query(self, *, start_cursor: str | None = None, **_: Any) -> dict:
        start = int(start_cursor or 0)
        more = start + 2 < len(self._rows)
        return {"results": self._rows[start:start + 2], "has_more": more, "next_cursor": str(start + 2) if more else None}


class _Endpoint:
    def __init__(self, sdk: ReadOnlySdk, name: str, **reads: Any) -> None:
        self._sdk, self._name, self._reads = sdk, name, reads

    def __getattr__(self, call: str) -> Any:
        if call not in self._reads:
            raise WriteAttempted(f"{self._name}.{call}")

        def read(**kwargs: Any) -> Any:
            self._sdk.calls.append((f"{self._name}.{call}", kwargs))
            return self._reads[call](**kwargs)

        return read
