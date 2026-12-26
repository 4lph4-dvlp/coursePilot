"""Invented course, index and report pages that follow the tag structure of the current Coursemos theme."""

HOST = "https://example.invalid"
NEW_HOME = '<html><body><div class="coursemos-course-main"></div></body></html>'


def activity(
    kind: str,
    module_id: int,
    title: str,
    *,
    done: bool | None = None,
    opens: str = "",
    closes: str = "",
    link: bool = True,
) -> str:
    """One activity of a week; `link=False` is an activity the LMS shows but does not let the student open."""
    mark = {True: " activity-completed", False: " activity-incomplete", None: ""}[done]
    dates = (f'<span class="timeopen">{opens}</span>' if opens else "") + (
        f'<span class="timeclose">{closes}</span>' if closes else ""
    )
    body = f"""
      <div class="activity-name-area"><div class="activitytitle"><div class="activityname">
        <span class="instancename">{title}<span class="accesshide"> 활동</span></span></div></div>
        <div class="activity-extend-info"><div class="activity-dates">{dates}</div></div></div>"""
    if link:
        body = f'<a class="activity-container-link" href="{HOST}/mod/{kind}/view.php?id={module_id}">{body}</a>'
    return f'<li class="activity activity-wrapper {kind} modtype_{kind}{mark}" id="module-{module_id}">{body}</li>'


def section(number: int, *activities: str, heading: str | None = None) -> str:
    name = heading if heading is not None else f"{number}주차"
    return (
        f'<li class="section course-section" id="section-{number}"><h3 class="sectionname">{name}</h3>'
        f'<ul>{"".join(activities)}</ul></li>'
    )


def course_page(*sections: str) -> str:
    return f'<html><body id="page-course-view-topics"><ul class="topics">{"".join(sections)}</ul></body></html>'


def _index(kind: str, headers: tuple[str, ...], rows: tuple[str, ...]) -> str:
    head = "".join(f'<th class="header">{h}</th>' for h in headers)
    body = f"<tbody>{''.join(rows)}</tbody>" if rows else '<tbody class="empty"><tr><td colspan="5"></td></tr></tbody>'
    return (
        f'<html><body id="page-mod-{kind}-index"><div id="region-main"><table class="generaltable">'
        f"<thead><tr>{head}</tr></thead>{body}</table></div></body></html>"
    )


def assign_row(module_id: int | None, title: str, *, week: str = "1", due: str = "-", status: str = "제출 안 함", grade: str = "-") -> str:
    name = f'<a href="view.php?id={module_id}">{title}</a>' if module_id else title
    return "".join(["<tr>", *(f"<td>{c}</td>" for c in (week, name, due, status, grade)), "</tr>"])


def quiz_row(module_id: int, title: str, *, week: str = "1", due: str = "", grade: str = "") -> str:
    name = f'<a href="view.php?id={module_id}">{title}</a>'
    return "".join(["<tr>", *(f"<td>{c}</td>" for c in (week, name, due, grade)), "</tr>"])


def assign_index(*rows: str) -> str:
    """Without rows this is the empty table the LMS shows when every assignment is hidden."""
    return _index("assign", ("주", "과제들", "종료 일시", "제출물", "성적"), rows)


def quiz_index(*rows: str) -> str:
    return _index("quiz", ("주", "이름", "퀴즈 마감", "성적"), rows)


NO_ASSIGNMENTS = """<html><body id="page-mod-assign-index"><div id="region-main">
  <div class="alert alert-danger">이 강좌에는 과제물들가 없습니다.</div></div></body></html>"""
NO_QUIZZES = """<html><body id="page-mod-quiz-index"><div id="region-main">
  <div id="notice" class="box py-3 generalbox">이 강좌에는 시험가 없습니다.</div></div></body></html>"""


def report_row(week: str, title: str, status: str, activity: str = "") -> str:
    """One activity of the completion report; `activity` such as "vod/21" adds the link of the current theme."""
    if activity:
        kind, module_id = activity.split("/")
        title = (
            f'<a class="btn-csms-link" href="{HOST}/mod/{kind}/view.php?id={module_id}">'
            f'<div class="activity-chip"><img alt="" src=""><div class="name">{title}</div></div></a>'
        )
    return f'<tr><td>{week}주</td><td class="td-activity">{title}</td><td class="td-status">{status}</td><td></td></tr>'


def completion_report(*rows: tuple[str, ...]) -> str:
    """Rows of (week, activity title, status), or with the activity as a fourth value."""
    body = "".join(report_row(*row) for row in rows)
    return (
        '<html><body><table class="table table-coursemos table-learning-student-activity"><thead><tr><th>주차</th>'
        f"<th>학습활동명</th><th>완료 상태</th><th>완료 시간</th></tr></thead><tbody>{body}</tbody></table></body></html>"
    )


def assignment_page(description: str = "", attachment: str = "") -> str:
    intro = f'<div id="intro" class="activity-description">{description}{attachment}</div>' if description else ""
    return f'<html><body id="page-mod-assign-view"><div id="region-main">{intro}</div></body></html>'
