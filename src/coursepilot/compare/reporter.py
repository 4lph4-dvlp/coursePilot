"""Rich console view for the comparison: one row per course, then errors and notices."""

from collections import Counter

from rich.console import Console
from rich.table import Table
from rich.text import Text

from coursepilot.compare.models import CompareReport

_TYPE_LABELS = {"vod": "영상", "material": "자료", "assignment": "과제", "quiz": "퀴즈"}
_STATE_LABELS = {"registered": "등록", "not_registered": "미등록", "ambiguous": "모호", "unavailable": "확인 불가"}


def render_compare_report(report: CompareReport, console: Console) -> None:
    """Prints counts only; --json carries every item and post."""
    table = Table(title="LMS·Scheduler 비교")
    table.add_column("과목")
    for label in (*_TYPE_LABELS.values(), *_STATE_LABELS.values(), "게시글"):
        table.add_column(label, justify="right")
    table.add_column("상태")
    for course in report.courses:
        items = [item for item in report.items if item.course_id == course.course_id]
        types = Counter(item.type.value for item in items)
        states = Counter(item.scheduler.state for item in items)
        table.add_row(
            Text(course.course_name),
            *(str(types[key]) for key in _TYPE_LABELS),
            *(str(states[key]) for key in _STATE_LABELS),
            str(course.post_count),
            Text("정상", style="green") if course.status == "ok" else Text("오류", style="red"),
        )
    console.print(table)

    summary = report.summary
    states = summary.items_by_state.model_dump()
    lines = [
        f"활동 {summary.item_count}개: "
        + ", ".join(f"{label} {states[key]}" for key, label in _STATE_LABELS.items() if states[key]),
        f"바뀐 항목 {summary.changed_count} | 오늘 마감 {summary.due_today_count} | "
        f"본문 확인 필요 {summary.needs_detail_count} | 게시글 {summary.post_count}",
        *(
            f"[오류] {error.course_name + ' - ' if error.course_name else ''}{error.message}"
            for error in report.errors
        ),
        *(f"[안내] {notice.message}" for notice in report.notices),
    ]
    for line in lines:
        console.print(line, markup=False, highlight=False)
