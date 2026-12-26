"""Invented board pages that follow the tag structure of the current Coursemos theme."""

_CELLS = ("number", "subject", "writer", "date", "viewcount")
_LABELS = ("번호", "제목", "작성자", "작성일", "조회수")


def grid_post(
    title: str,
    *,
    bwid: str | None = None,
    number: str = "1",
    writer: str = "예시교수",
    created_at: str = "2026-09-07 10:20:30",
    views: int = 7,
    comments: int = 0,
    pinned: bool = False,
) -> str:
    """One list row; a secret post (no bwid) has no link."""
    text = f'<div class="text-truncate text">{title}</div>'
    if bwid:
        text = (
            '<a class="btn-csms-link" href="https://example.invalid/mod/ubboard/article.php'
            f'?keyfield&keyword&listsize=15&page=1&categoryid&bwid={bwid}&id=1">{text}</a>'
        )
    count = f'<span class="comment-count">[{comments}]</span>' if comments else ""
    if pinned:
        number = '<div class="csms-chips csms-chips-tag">공지</div>'
    return f"""
    <div class="grid-row{' grid-row-notice row-fixed' if pinned else ''}">
      <div class="grid-cell grid-cell-number">{number}</div>
      <div class="grid-cell grid-cell-subject">{text}
        <div class="csms-flex-box">{count}<span class="svg-icon"></span></div></div>
      <div class="grid-cell grid-cell-writer"><div class="csms-user-picture">
        <div class="csms-avata csms-avata-3xsm">{writer[0]}</div>
        <div class="text-truncate">{writer}</div></div></div>
      <div class="grid-cell grid-cell-date"><span title="{created_at}">{created_at[:10]}</span></div>
      <div class="grid-cell grid-cell-viewcount"><div class="csms-flex-box">
        <div class="svg-icon"></div><span class="count">{views}</span></div></div>
    </div>"""


EMPTY_ROW = """
    <div class="grid-row grid-row-nodata">
      <div class="grid-cell grid-cell-nodata">등록된 게시글이 없습니다.</div></div>"""


def grid_list(*rows: str, page: int = 1, pages: int = 1) -> str:
    """A whole board list page. Pass EMPTY_ROW for a board without posts."""
    header = "".join(
        f'<div class="grid-cell grid-cell-{c}">{label}</div>' for c, label in zip(_CELLS, _LABELS)
    )
    links = "".join(
        f'<li class="page-item{" active" if n == page else ""}"><a class="page-link" data-pagenum="{n}"'
        f' href="{"#" if n == page else f"https://example.invalid/mod/ubboard/view.php?id=1&page={n}"}">{n}</a></li>'
        for n in range(1, pages + 1)
    )
    return f"""
    <html><body id="page-mod-ubboard-view"><div class="ubboard"><div class="csms-box">
      <div class="csms-box-header"><div class="short-pagination"><div class="page-info">
        <span class="current">{page}</span><span class="current">-</span><span class="total">{pages}</span>
      </div></div></div>
      <form id="ubboard-list-form"><div class="grid-table grid-table-regular">
        <div class="grid-row grid-row-header">{header}</div>{"".join(rows)}
      </div></form>
      <ul class="pagination">{links}</ul>
    </div></div></body></html>"""


LOGIN_PAGE = """
<html><body id="page-login-index" class="pagelayout-login notloggedin">
  <form action="https://example.invalid/login/index.php" method="post">
    <input id="input-username" name="username"><input id="input-password" type="password" name="password">
  </form>
</body></html>"""
