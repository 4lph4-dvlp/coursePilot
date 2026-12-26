"""Doc/code consistency checks for the JSON contract doc, README agent table, and SKILL.md pointer (D-13, D-20)."""

from __future__ import annotations

import json
import re
import typing
from pathlib import Path

from pydantic import BaseModel

from coursepilot.installer import AGENT_SKILL_PATHS
from coursepilot.report_models import CheckReport, SyncReport
from coursepilot.progress.models import ProgressReport
from coursepilot.board.models import BoardReport
from coursepilot.compare.models import CompareReport
from coursepilot.materials.models import MaterialsRunResult
from coursepilot.stream.models import VodDownloadRunResult
from coursepilot.player.runner import WatchResult

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT_DOC = REPO_ROOT / "skills" / "coursepilot" / "JSON_CONTRACT.md"
SKILL_MD = REPO_ROOT / "skills" / "coursepilot" / "SKILL.md"
README = REPO_ROOT / "README.md"


def _unwrap_annotation(annotation: object) -> list[object]:
    """Flattens a type annotation (Optional/Union/list/...) into its leaf types."""
    args = typing.get_args(annotation)
    if args:
        leaves: list[object] = []
        for arg in args:
            leaves.extend(_unwrap_annotation(arg))
        return leaves
    return [annotation]


def _collect_model_field_names(
    model: type[BaseModel], seen: set[type[BaseModel]] | None = None
) -> set[str]:
    """Recursively collects every field name from `model` and any nested BaseModel fields."""
    if seen is None:
        seen = set()
    if model in seen:
        return set()
    seen.add(model)

    names: set[str] = set()
    for field_name, field in model.model_fields.items():
        names.add(field_name)
        for leaf in _unwrap_annotation(field.annotation):
            if isinstance(leaf, type) and issubclass(leaf, BaseModel):
                names |= _collect_model_field_names(leaf, seen)
    return names


def test_json_contract_doc_lists_every_field() -> None:
    """Every CheckReport/SyncReport field (recursively) appears backtick-wrapped in the doc."""
    content = CONTRACT_DOC.read_text(encoding="utf-8")
    field_names = _collect_model_field_names(CheckReport) | _collect_model_field_names(SyncReport)

    missing = sorted(name for name in field_names if f"`{name}`" not in content)
    assert not missing, f"JSON_CONTRACT.md is missing backtick-wrapped field(s): {missing}"


def _extract_json_blocks(content: str) -> list[str]:
    return re.findall(r"```json\n(.*?)\n```", content, flags=re.DOTALL)


def test_json_contract_doc_examples_validate() -> None:
    """The check example validates as CheckReport; the sync example validates as SyncReport."""
    content = CONTRACT_DOC.read_text(encoding="utf-8")
    blocks = _extract_json_blocks(content)
    assert len(blocks) >= 2, "Expected at least a check example and a sync example json block"

    parsed = [json.loads(block) for block in blocks]
    check_payloads = [p for p in parsed if p.get("command") == "check"]
    sync_payloads = [p for p in parsed if p.get("command") == "sync"]

    assert check_payloads, "No example payload with command == 'check' found"
    assert sync_payloads, "No example payload with command == 'sync' found"

    for payload in check_payloads:
        CheckReport.model_validate(payload)
    for payload in sync_payloads:
        SyncReport.model_validate(payload)

    progress_payloads = [p for p in parsed if p.get("command") == "progress"]
    assert {p["status"] for p in progress_payloads} >= {"success", "partial_success"}
    for payload in progress_payloads:
        assert payload["schema_version"] == 1
        ProgressReport.model_validate(payload)

    for command in ("board", "notices", "qna"):
        board_payloads = [p for p in parsed if p.get("command") == command]
        assert len(board_payloads) >= 2, command
        for payload in board_payloads:
            BoardReport.model_validate(payload)

    material_payloads = [p for p in parsed if "total_materials" in p]
    vod_payloads = [p for p in parsed if "courses" in p and "total_vods" in p and "course_id" not in p]
    watch_payloads = [p for p in parsed if "playback_results" in p or ("course_id" in p and "total_vods" in p and "downloaded_count" not in p)]
    assert len(material_payloads) >= 2
    assert len(vod_payloads) >= 2
    assert len(watch_payloads) >= 2
    for payload in material_payloads:
        assert "schema_version" not in payload and "command" not in payload
        MaterialsRunResult.model_validate(payload)
    for payload in vod_payloads:
        assert "schema_version" not in payload and "command" not in payload
        VodDownloadRunResult.model_validate(payload)
    for payload in watch_payloads:
        WatchResult.model_validate(payload)


def test_new_contract_sections_cover_models() -> None:
    content = CONTRACT_DOC.read_text(encoding="utf-8")
    for command in ("progress", "board", "notices", "qna", "materials", "download-vod", "watch"):
        assert f"## `{command}`" in content
    models = (ProgressReport, BoardReport, MaterialsRunResult, VodDownloadRunResult, WatchResult)
    fields = set().union(*(_collect_model_field_names(model) for model in models))
    missing = sorted(name for name in fields if f"`{name}`" not in content)
    assert not missing, missing


def test_compare_contract_covers_the_model_and_its_examples_validate() -> None:
    content = CONTRACT_DOC.read_text(encoding="utf-8")
    section = content.split("## `compare`", 1)[1].split("\n## ", 1)[0]
    named = section.replace("[]`", "`")  # lists are written as `items[]`
    missing = sorted(name for name in _collect_model_field_names(CompareReport) if f"`{name}`" not in named)
    assert not missing, missing

    reports = [CompareReport.model_validate(json.loads(block)) for block in _extract_json_blocks(section)]
    assert {r.status for r in reports} == {"success", "partial_success", "error"}
    for report in reports:
        assert report.summary.item_count == len(report.items) == sum(report.summary.items_by_state.model_dump().values())
        assert report.summary.post_count == len(report.posts)
        assert report.summary.error_count == len(report.errors)


def test_compare_is_documented_as_read_only_with_the_view_record_warning() -> None:
    for doc in (README, SKILL_MD, CONTRACT_DOC):
        content = doc.read_text(encoding="utf-8")
        assert "compare --json" in content, doc.name
        assert "--detail-id" in content and "열람 기록" in content, doc.name


def test_progress_skill_route_and_failure_guard() -> None:
    body = SKILL_MD.read_text(encoding="utf-8")
    assert "progress --refresh --json" in body
    assert "check --json" in body
    assert "이번 주 학업 현황" in body
    assert "CourseProgress.status" in body
    assert "모두 완료" in body


def test_board_download_and_scheduler_skill_routes() -> None:
    body = SKILL_MD.read_text(encoding="utf-8")
    for route in ("notices --json", "qna --json", "board --json", "materials --course", "download-vod --course"):
        assert route in body
    for status in ("downloaded", "skipped", "viewed_only", "failed", "planned"):
        assert f"`{status}`" in body
    assert "saved_path" in body and "실제 존재" in body
    assert "notionScheduler" in body
    assert "../notionScheduler" not in body


def test_json_contract_readme_lists_every_agent() -> None:
    """README.md's install table lists every AGENT_SKILL_PATHS agent id and its skills_dir path."""
    content = README.read_text(encoding="utf-8")

    missing: list[str] = []
    for agent_id, target in AGENT_SKILL_PATHS.items():
        if agent_id not in content:
            missing.append(f"agent id {agent_id!r}")
        skills_dir_path = "/".join(target.skills_dir)
        if skills_dir_path not in content:
            missing.append(f"skills_dir path {skills_dir_path!r}")

    assert not missing, f"README.md is missing: {missing}"


def test_json_contract_skill_md_points_to_contract() -> None:
    """SKILL.md mentions JSON_CONTRACT.md so agents know where to find the field reference."""
    content = SKILL_MD.read_text(encoding="utf-8")
    assert "JSON_CONTRACT.md" in content


def test_contract_names_every_code_of_compare_and_progress():
    source = REPO_ROOT / "src" / "coursepilot"
    files = [*(source / "compare").glob("*.py"), source / "progress" / "runner.py"]
    codes = {code for path in files for code in re.findall(r'"([A-Z]+(?:_[A-Z]+)+)"', path.read_text(encoding="utf-8"))}
    assert "DETAIL_NOT_FOUND" in codes
    text = CONTRACT_DOC.read_text(encoding="utf-8")
    assert sorted(code for code in codes if code not in text) == []


def test_docs_do_not_promise_that_the_lms_records_nothing():
    """Opening a course or a board list is a normal visit, which the LMS may record."""
    for path in (README, SKILL_MD, CONTRACT_DOC):
        text = path.read_text(encoding="utf-8")
        assert "열람 기록이 남지 않습니다" not in text and "강의실이나 게시판을 방문한 기록" in text, path.name
