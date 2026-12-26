"""Collects one course from its list pages; an activity page is opened only on request."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
import logging

from bs4 import BeautifulSoup
import httpx

from coursepilot.board.runner import iter_board_pages
from coursepilot.compare.matching import is_due_today
from coursepilot.compare.models import (
    AssignmentDetail,
    CompareCourse,
    CompareError,
    CompareItem,
    ComparePost,
    CompletionSignals,
    DetailAttachment,
)
from coursepilot.config import Settings
from coursepilot.course_mapping import get_abbreviation
from coursepilot.domain.models import SyncTask
from coursepilot.domain.transformer import (
    transform_assessment_to_task,
    transform_lecture_to_task,
    transform_material_to_task,
)
from coursepilot.errors import safe_cli_error
from coursepilot.exceptions import ActivityCollectionError, BoardCollectionError
from coursepilot.materials.downloader import fetch_course_page, fetch_lms_page
from coursepilot.progress.models import ActivityType
from coursepilot.report_models import ReportNotice
from coursepilot.scraper.assessment_parser import (
    enrich_assessment_detail,
    merge_section_assessments,
    parse_assessment_list,
    validate_assessment_index,
)
from coursepilot.scraper.board_parser import extract_board_modules, locked_board_titles
from coursepilot.scraper.course_sections import CourseActivity, other_activity_titles, parse_course_activities
from coursepilot.scraper.lecture_parser import (
    is_empty_ublogs_report,
    match_ublogs_records,
    merge_ublogs_completion,
    parse_lectures_from_course_sections,
    parse_ublogs_completion,
)
from coursepilot.scraper.material_parser import parse_materials_from_course_sections
from coursepilot.scraper.models import (
    AssessmentItem,
    AssessmentType,
    AttendanceStatus,
    CourseItem,
    LectureItem,
    SubmissionStatus,
)

logger = logging.getLogger(__name__)

_SUBMITTED = (SubmissionStatus.SUBMITTED, SubmissionStatus.GRADED)


def _web_url(url: str, otherwise: str = "") -> str:
    """The address if it is a web address; a caller may show it as a link."""
    return url if url.lower().startswith(("http://", "https://")) else otherwise


class CourseCollector:
    """Reads one course; a page that cannot be read costs only what depends on it and becomes an error."""

    def __init__(
        self,
        client: httpx.Client,
        course: CourseItem,
        settings: Settings,
        mappings: dict[str, str],
        now: datetime,
        detail_ids: set[str],
    ) -> None:
        self._client = client
        self._course = course
        self._base_url = settings.lms_url.rstrip("/")
        self._mappings = mappings
        self._now = now
        self._detail_ids = detail_ids
        self._identity = {
            "course_id": course.course_id,
            "course_name": course.clean_name,
            "course_abbr": get_abbreviation(course.clean_name, mappings),
        }
        self._activities: dict[str, CourseActivity] = {}
        self.items: list[tuple[CompareItem, SyncTask | None]] = []
        self.posts: list[ComparePost] = []
        self.errors: list[CompareError] = []
        self.notices: list[ReportNotice] = []
        self.assignments_read = False

    @contextmanager
    def _reading(self, what: str, **where: str) -> Iterator[None]:
        """Turns a failure while reading `what` into an error of this course."""
        try:
            yield
        except Exception as error:
            logger.warning("%s 수집 실패: course_id=%s (%s)", what, self._course.course_id, type(error).__name__)
            safe = safe_cli_error(
                error, scope="course", course_id=self._course.course_id, course_name=self._course.clean_name
            )
            self.errors.append(CompareError(**{**safe.model_dump(), "message": f"{what}: {safe.message}"}, **where))

    def collect(self) -> None:
        with self._reading("강의실"):
            html = fetch_course_page(self._client, self._course)
            self._activities = {a.module_id: a for a in parse_course_activities(html, self._course)}
            self._collect_lectures(html)
            self._collect_materials(html)
            self._collect_assessments(html)
            self._collect_posts(html)

    def summary(self) -> CompareCourse:
        return CompareCourse(
            **self._identity,
            status="error" if self.errors else "ok",
            message=" / ".join(dict.fromkeys(error.message for error in self.errors)) or None,
            item_count=len(self.items),
            post_count=len(self.posts),
        )

    def _add(
        self,
        kind: ActivityType,
        module_id: str,
        source,
        task: SyncTask | None,
        *,
        completed: bool,
        in_list: bool | None = None,
        submission: SubmissionStatus | None = None,
        detail: AssignmentDetail | None = None,
    ) -> None:
        activity = self._activities.get(module_id)
        due_date = task.due_date if task else source.due_date
        item = CompareItem(
            key=module_id,
            type=kind,
            **self._identity,
            week_number=activity.stated_week if activity else source.week_number,
            title=activity.title if activity else source.title,
            url=_web_url(
                activity.url if activity else source.url,
                f"{self._base_url}/mod/{activity.module_type}/view.php?id={module_id}" if activity else "",
            ),
            start_date=source.start_date,
            due_date=due_date,
            due_today=is_due_today(due_date, self._now),
            is_available=source.is_available,
            completed=completed,
            completion=CompletionSignals(
                course_page=activity.is_completed if activity and activity.completion_known else None,
                list=in_list,
                submission_status=submission.value if submission else None,
            ),
            needs_detail=(
                kind == ActivityType.ASSIGNMENT and source.is_available and due_date is None and detail is None
            ),
            detail=detail,
        )
        self.items.append((item, task))

    def _collect_lectures(self, html: str) -> None:
        lectures = parse_lectures_from_course_sections(html, self._course)
        if not lectures:
            return
        in_report: dict[str | None, bool] = {}
        with self._reading("동영상 완료 보고서"):
            url = f"{self._base_url}/report/ublogs/completion.php?id={self._course.course_id}"
            report = fetch_lms_page(self._client, url)
            records = parse_ublogs_completion(report)
            if not records and not is_empty_ublogs_report(report):
                raise ActivityCollectionError("완료 보고서의 표를 찾지 못했습니다.")
            others = other_activity_titles(html, self._course)
            in_report = {
                lectures[i].module_id: record.is_completed
                for i, record in match_ublogs_records(lectures, records, others).items()
                if "완료" in record.status
            }
            lectures = merge_ublogs_completion(lectures, records, now=self._now, other_titles=others)
        for lecture in lectures:
            self._add(
                ActivityType.VOD,
                lecture.module_id,
                lecture,
                self._task(transform_lecture_to_task, lecture),
                completed=lecture.status == AttendanceStatus.COMPLETED,
                in_list=in_report.get(lecture.module_id),
            )

    def _collect_materials(self, html: str) -> None:
        for material in parse_materials_from_course_sections(html, self._course):
            self._add(
                ActivityType.MATERIAL,
                material.module_id,
                material,
                self._task(transform_material_to_task, material),
                completed=material.is_completed,
            )

    def _collect_assessments(self, html: str) -> None:
        listed: list[AssessmentItem] = []
        read_types: set[AssessmentType] = set()
        for item_type, module in ((AssessmentType.ASSIGNMENT, "assign"), (AssessmentType.QUIZ, "quiz")):
            with self._reading("과제 목록" if module == "assign" else "퀴즈 목록"):
                listed += self._read_index(item_type, module)
                read_types.add(item_type)
        self.assignments_read = AssessmentType.ASSIGNMENT in read_types
        in_list = {a.item_id: a.status for a in listed if a.status_known}

        for assessment in merge_section_assessments(listed, html, self._course):
            if assessment.item_type not in read_types:
                continue
            detail = None
            if assessment.item_type == AssessmentType.ASSIGNMENT and assessment.item_id in self._detail_ids:
                assessment, detail = self._read_detail(assessment)
            submission = in_list.get(assessment.item_id)
            self._add(
                ActivityType(assessment.item_type.value),
                assessment.item_id,
                assessment,
                self._task(transform_assessment_to_task, assessment),
                completed=assessment.status in _SUBMITTED,
                in_list=submission in _SUBMITTED if submission else None,
                submission=submission,
                detail=detail,
            )

    def _task(self, transform, source) -> SyncTask | None:
        """The task `sync` would write; its title and deadline are what the Scheduler is compared with."""
        return transform(self._course, source, self._mappings, now=self._now)

    def _read_index(self, item_type: AssessmentType, module: str) -> list[AssessmentItem]:
        url = f"{self._base_url}/mod/{module}/index.php?id={self._course.course_id}"
        html = fetch_lms_page(self._client, url)
        items = parse_assessment_list(html, course_id=self._course.course_id, item_type=item_type, base_url=url)
        validate_assessment_index(html, items)
        # A row without a link has no module id; it is usable only when the course page lists the same activity.
        on_course_page = {a.title for a in self._activities.values() if a.module_type == module}
        if any(not item.item_id.isdigit() and item.title not in on_course_page for item in items):
            raise ActivityCollectionError("목록에 번호를 알 수 없는 활동이 있습니다.")
        return [item for item in items if item.item_id.isdigit()]

    def _read_detail(self, assignment: AssessmentItem) -> tuple[AssessmentItem, AssignmentDetail | None]:
        """Opens one assignment page, which the LMS may record as a view; a failure leaves the assignment as listed."""
        if not assignment.is_available:
            return assignment, None
        with self._reading("과제 본문", module_id=assignment.item_id):
            html = fetch_lms_page(self._client, assignment.url)
            if not BeautifulSoup(html, "lxml").select_one("body[id^='page-mod-assign-']"):
                raise ActivityCollectionError("과제 화면이 아닙니다.")
            enriched = assignment.model_copy()
            enrich_assessment_detail(enriched, html, base_url=assignment.url)
            task = self._task(transform_assessment_to_task, enriched)
            return enriched, AssignmentDetail(
                description=enriched.description_text,
                attachments=[
                    DetailAttachment(filename=a.filename, url=_web_url(a.url), filesize=a.filesize)
                    for a in enriched.attachments
                ],
                due_date_from_text=enriched.due_date is None and task.due_date is not None,
            )
        return assignment, None

    def _collect_posts(self, html: str) -> None:
        boards = extract_board_modules(html, self._course.url)
        locked = locked_board_titles(html)
        if locked:
            self.notices.append(
                ReportNotice(
                    code="BOARD_NOT_AVAILABLE",
                    message=f"{self._course.clean_name}: 아직 열 수 없는 게시판이 있어 그 글은 뺐습니다: {', '.join(locked)}",
                )
            )
        with self._reading("게시판"):
            if not boards and not locked:
                raise BoardCollectionError("강의실에서 게시판을 찾지 못했습니다.")
        for board in boards:
            with self._reading("게시판", board_id=board.module_id):
                for posts in iter_board_pages(self._client, board):
                    self.posts += [
                        ComparePost(
                            **self._identity,
                            board_id=board.module_id,
                            board_name=board.title,
                            board_type=board.board_type,
                            post_id=post.bwid,
                            title=post.title,
                            author=post.author,
                            created_at=post.created_at,
                            url=_web_url(post.url),
                            is_secret=post.is_secret,
                            is_answered=post.is_answered,
                        )
                        for post in posts
                    ]
