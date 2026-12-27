"""Unit and integration tests for watch runner and CLI watch command."""

import json
import os
from unittest.mock import MagicMock
import pytest
from click.testing import CliRunner

from coursepilot.cli import cli
from coursepilot.config import Settings
from coursepilot.notion.models import ExistingPage
from coursepilot.player.models import PlaybackProgress, WatchHistoryRecord, WatchState
from coursepilot.player.runner import (
    WatchResult,
    find_target_course,
    resolve_candidate_vods,
    watch_course_vods,
)
from coursepilot.player.state import WatchStateManager
from coursepilot.player.vod_player import VodPlayer
from coursepilot.scraper.models import AttendanceStatus, CourseItem, LectureItem


@pytest.fixture
def sample_courses():
    return [
        CourseItem(course_id="1113", clean_name="디지털시스템설계", raw_name="디지털시스템설계(01분반)", url="https://lxp.kau.ac.kr/course/view.php?id=1113"),
        CourseItem(course_id="1103", clean_name="기초전자실험", raw_name="기초전자실험(02분반)", url="https://lxp.kau.ac.kr/course/view.php?id=1103"),
    ]


@pytest.fixture
def course_mapping_file(tmp_path):
    path = tmp_path / "course_mappings.json"
    path.write_text(json.dumps({"디지털시스템설계": "디시설", "기초전자실험": "기전실"}, ensure_ascii=False), encoding="utf-8")
    return path


def test_find_target_course(sample_courses):
    mappings = {"디지털시스템설계": "디시설", "기초전자실험": "기전실"}
    
    # 1. Exact match
    c1 = find_target_course(sample_courses, "기초전자실험", mappings)
    assert c1 is not None and c1.course_id == "1103"

    # 2. Abbr match
    c2 = find_target_course(sample_courses, "디시설", mappings)
    assert c2 is not None and c2.course_id == "1113"

    # 3. Substring match
    c3 = find_target_course(sample_courses, "전자실험", mappings)
    assert c3 is not None and c3.course_id == "1103"

    # 4. Unknown
    c4 = find_target_course(sample_courses, "우주물리학", mappings)
    assert c4 is None

    # 5. Fuzzy matching (D-12-03): "기초전자정보실험" -> "기초전자실험"
    c5 = find_target_course(sample_courses, "기초전자정보실험", mappings)
    assert c5 is not None and c5.course_id == "1103"


def test_resolve_candidate_vods():
    lectures = [
        LectureItem(course_id="1", week_number=0, clip_number=1, title="OT 안내 영상", full_title="OT", link="https://lxp.kau.ac.kr/mod/vod/view.php?id=1", status=AttendanceStatus.INCOMPLETE),
        LectureItem(course_id="1", week_number=1, clip_number=1, title="1주차 1차시", full_title="1-1", link="https://lxp.kau.ac.kr/mod/vod/view.php?id=2", status=AttendanceStatus.COMPLETED),
        LectureItem(course_id="1", week_number=2, clip_number=1, title="2주차 1차시", full_title="2-1", link="https://lxp.kau.ac.kr/mod/vod/view.php?id=3", status=AttendanceStatus.INCOMPLETE),
        LectureItem(course_id="1", week_number=2, clip_number=2, title="2주차 2차시", full_title="2-2", link="https://lxp.kau.ac.kr/mod/vod/view.php?id=4", status=AttendanceStatus.INCOMPLETE),
        LectureItem(course_id="1", week_number=3, clip_number=1, title="3주차 1차시", full_title="3-1", link="https://lxp.kau.ac.kr/mod/vod/view.php?id=5", status=AttendanceStatus.INCOMPLETE),
    ]

    # "current" week should pick week 2 (earliest incomplete regular week)
    label, vods, skipped = resolve_candidate_vods(lectures, "current")
    assert label == "2주차"
    assert len(vods) == 2
    assert [v.clip_number for v in vods] == [1, 2]

    # specific week "3"
    label3, vods3, skipped3 = resolve_candidate_vods(lectures, "3")
    assert label3 == "3주차"
    assert len(vods3) == 1

    # week "all"
    label_all, vods_all, skipped_all = resolve_candidate_vods(lectures, "all")
    assert label_all == "전체 주차"
    assert len(vods_all) == 3  # weeks 2 (2) + 3 (1)
    assert skipped_all == 1   # week 1 was completed

    # D-12-02: precision video_index filtering
    label_idx1, vods_idx1, skipped_idx1 = resolve_candidate_vods(lectures, "2", video_index=1)
    assert len(vods_idx1) == 1
    assert vods_idx1[0].clip_number == 1
    assert skipped_idx1 == 1

    label_idx2, vods_idx2, skipped_idx2 = resolve_candidate_vods(lectures, "2", video_index=2)
    assert len(vods_idx2) == 1
    assert vods_idx2[0].clip_number == 2
    assert skipped_idx2 == 1


def test_watch_course_vods_dry_run(monkeypatch, sample_courses, course_mapping_file):
    settings = Settings(lms_username="test", lms_password="pwd", course_mappings_path=course_mapping_file)
    mock_session = MagicMock()
    mock_page = MagicMock()
    mock_session.get_authenticated_page.return_value = mock_page

    monkeypatch.setattr("coursepilot.player.runner.extract_courses", lambda page, url: sample_courses)
    
    lectures = [
        LectureItem(course_id="1113", week_number=4, clip_number=1, title="4주차 1차시", full_title="[디시설] 4주차 1차시", link="https://lxp.kau.ac.kr/mod/vod/view.php?id=10", status=AttendanceStatus.INCOMPLETE)
    ]
    monkeypatch.setattr("coursepilot.player.runner.scrape_course", lambda page, course, nav: (lectures, []))

    mock_player = MagicMock()
    result = watch_course_vods(
        settings=settings,
        course_query="디시설",
        week_query="4",
        dry_run=True,
        player=mock_player,
        session_manager=mock_session,
    )

    assert result.dry_run is True
    assert result.course_name == "디지털시스템설계"
    assert result.target_week == "4주차"
    assert result.total_vods == 1
    assert mock_player.play_vod.call_count == 0

    unmatched = watch_course_vods(
        settings=settings,
        course_query="디시설",
        week_query="4",
        task_title="[디시설] 4주차 2차시 강의 시청",
        dry_run=True,
        player=mock_player,
        session_manager=mock_session,
    )
    assert unmatched.total_vods == 0
    mock_player.play_vod.assert_not_called()


@pytest.mark.parametrize("playback_completed", [True, False])
def test_watch_course_vods_playback_and_notion_update(monkeypatch, sample_courses, tmp_path, course_mapping_file, playback_completed):
    settings = Settings(
        lms_username="test",
        lms_password="pwd",
        notion_token="test_token",
        notion_database_id="db_id",
        session_cache_path=tmp_path / "session.json",
        course_mappings_path=course_mapping_file,
    )
    mock_session = MagicMock()
    mock_page = MagicMock()
    mock_session.get_authenticated_page.return_value = mock_page

    monkeypatch.setattr("coursepilot.player.runner.extract_courses", lambda page, url: sample_courses)
    
    lectures = [
        LectureItem(course_id="1113", week_number=4, clip_number=1, title="4주차 1차시", full_title="[디시설] 4주차 1차시", link="https://lxp.kau.ac.kr/mod/vod/view.php?id=10", status=AttendanceStatus.INCOMPLETE)
    ]
    monkeypatch.setattr("coursepilot.player.runner.scrape_course", lambda page, course, nav: (lectures, []))

    mock_player = MagicMock()
    mock_player.play_vod.return_value = PlaybackProgress(
        vod_url="https://lxp.kau.ac.kr/mod/vod/view.php?id=10",
        title="4주차 1차시",
        duration=60.0,
        current_time=60.0,
        progress_percent=100.0,
        is_completed=playback_completed,
    )

    mock_notion_client = MagicMock()
    mock_notion_page = ExistingPage(page_id="page_123", title="[디시설] 4주차 1차시 강의 시청")
    
    # Task title: "[디시설] 4주차 1차시 강의 시청"
    mock_notion_client.query_existing_pages.return_value = [mock_notion_page]
    monkeypatch.setattr("coursepilot.player.runner.NotionClient", lambda settings: mock_notion_client)

    result = watch_course_vods(
        settings=settings,
        course_query="디시설",
        week_query="4",
        dry_run=False,
        update_notion=True,
        player=mock_player,
        session_manager=mock_session,
    )

    assert result.completed_vods == int(playback_completed)
    assert mock_player.play_vod.call_count == 1
    assert result.notion_updated_count == int(playback_completed)
    if playback_completed:
        mock_notion_client.mark_task_completed.assert_called_once_with("page_123")
    else:
        mock_notion_client.mark_task_completed.assert_not_called()


def test_scheduler_tasks_lists_only_unique_incomplete_lecture_pages(monkeypatch):
    settings = Settings(notion_token="test_token", notion_database_id="db_id", _env_file=None)
    monkeypatch.setattr("coursepilot.cli.get_settings", lambda: settings)
    notion_client = MagicMock()
    notion_client.query_existing_pages.return_value = [
        ExistingPage(page_id="p1", title="[디시설] 4주차 1차시 강의 시청", status="진행 전"),
        ExistingPage(page_id="p2", title="[디시설] 4주차 2차시 강의 시청", status="완료"),
        ExistingPage(page_id="p3", title="[공수2] 3주차 1차시 강의 시청"),
        ExistingPage(page_id="p4", title="[공수2] 3주차 1차시 강의 시청"),
        ExistingPage(page_id="p5", title="[디시설] 4주차 과제 제출"),
    ]
    monkeypatch.setattr("coursepilot.cli.NotionClient", lambda settings: notion_client)

    result = CliRunner().invoke(cli, ["watch", "scheduler-tasks", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["read_only"] is True
    assert data["count"] == 1
    assert data["tasks"][0] == {"title": "[디시설] 4주차 1차시 강의 시청", "course_abbr": "디시설", "week": 4, "clip": 1}
    assert data["ambiguous_tasks"] == ["[공수2] 3주차 1차시 강의 시청"]
    notion_client.mark_task_completed.assert_not_called()


def test_explicit_notion_completion_requires_configuration_before_playback(monkeypatch):
    settings = Settings(notion_token="", notion_database_id="", _env_file=None)
    monkeypatch.setattr("coursepilot.cli.get_settings", lambda: settings)
    result = CliRunner().invoke(cli, ["watch", "--course", "Example", "--update-notion", "--json"])
    assert result.exit_code == 2
    assert "~/.coursepilot/.env" in result.output


def test_cli_watch_command_dry_run_json(monkeypatch, sample_courses):
    monkeypatch.setattr("coursepilot.player.runner.extract_courses", lambda page, url: sample_courses)
    lectures = [
        LectureItem(course_id="1103", week_number=3, clip_number=1, title="W03 실험 강의", full_title="[기초전자실험] W03 실험 강의", link="https://lxp.kau.ac.kr/mod/vod/view.php?id=20", status=AttendanceStatus.INCOMPLETE)
    ]
    monkeypatch.setattr("coursepilot.player.runner.scrape_course", lambda page, course, nav: (lectures, []))
    
    mock_session = MagicMock()
    monkeypatch.setattr("coursepilot.player.runner.SessionManager", lambda *args, **kwargs: mock_session)

    runner = CliRunner()
    res = runner.invoke(cli, ["watch", "--course", "기초전자실험", "--week", "3", "--dry-run", "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["course_name"] == "기초전자실험"
    assert data["target_week"] == "3주차"
    assert data["total_vods"] == 1
    assert data["dry_run"] is True


def test_cli_watch_command_with_video_index(monkeypatch, sample_courses):
    monkeypatch.setattr("coursepilot.player.runner.extract_courses", lambda page, url: sample_courses)
    lectures = [
        LectureItem(course_id="1103", week_number=3, clip_number=1, title="W03 1차시", full_title="1차시", link="https://lxp.kau.ac.kr/mod/vod/view.php?id=21", status=AttendanceStatus.INCOMPLETE),
        LectureItem(course_id="1103", week_number=3, clip_number=2, title="W03 2차시", full_title="2차시", link="https://lxp.kau.ac.kr/mod/vod/view.php?id=22", status=AttendanceStatus.INCOMPLETE),
    ]
    monkeypatch.setattr("coursepilot.player.runner.scrape_course", lambda page, course, nav: (lectures, []))

    mock_session = MagicMock()
    monkeypatch.setattr("coursepilot.player.runner.SessionManager", lambda *args, **kwargs: mock_session)

    runner = CliRunner()
    res = runner.invoke(cli, ["watch", "--course", "기초전자실험", "--week", "3", "--video-index", "2", "--dry-run", "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["total_vods"] == 1
    assert data["skipped_vods"] == 1


def test_cli_watch_status_command(monkeypatch, tmp_path):
    sm = WatchStateManager(cache_dir=tmp_path)
    monkeypatch.setattr("coursepilot.player.state.WatchStateManager", lambda: sm)

    runner = CliRunner()

    # 1. Idle status
    res_idle = runner.invoke(cli, ["watch", "status", "--json"])
    assert res_idle.exit_code == 0
    assert json.loads(res_idle.output)["status"] == "idle"

    # 2. Running status
    sm.write_state(
        WatchState(
            status="running",
            course_name="기초전자실험",
            target_week="2주차",
            video_index=1,
            total_videos=2,
            current_video_title="2주차 1차시",
            duration=300.0,
            current_time=150.0,
            progress_percent=50.0,
            remaining_seconds=150.0,
            pid=os.getpid(),
        )
    )

    res_run_text = runner.invoke(cli, ["watch", "status"])
    assert res_run_text.exit_code == 0
    assert "기초전자실험" in res_run_text.output
    assert "50.0%" in res_run_text.output

    res_run_json = runner.invoke(cli, ["watch", "status", "--json"])
    assert res_run_json.exit_code == 0
    data = json.loads(res_run_json.output)
    assert data["status"] == "running"
    assert data["pid"] == os.getpid()

    # 3. The recorded process is gone
    monkeypatch.setattr(sm, "_is_pid_alive", lambda pid: False)
    res_dead = runner.invoke(cli, ["watch", "status", "--json"])
    assert json.loads(res_dead.output)["status"] == "error"
    assert "[오류]" in runner.invoke(cli, ["watch", "status"]).output


def test_cli_watch_stop_command(monkeypatch, tmp_path):
    sm = WatchStateManager(cache_dir=tmp_path)
    monkeypatch.setattr("coursepilot.player.state.WatchStateManager", lambda: sm)

    runner = CliRunner()

    # 1. Stop when no process running
    res_no = runner.invoke(cli, ["watch", "stop", "--json"])
    assert res_no.exit_code == 0
    assert json.loads(res_no.output)["stopped"] is False

    # 2. Stop when running
    sm.write_state(WatchState(status="running", pid=54321))
    monkeypatch.setattr(sm, "_is_pid_alive", lambda pid: True)
    monkeypatch.setattr(sm, "_terminate_pid", lambda pid: True)

    res_stop = runner.invoke(cli, ["watch", "stop", "--json"])
    assert res_stop.exit_code == 0
    assert json.loads(res_stop.output)["stopped"] is True
    assert json.loads(res_stop.output)["pid"] == 54321


def test_cli_watch_sync_notion_command(monkeypatch, tmp_path):
    sm = WatchStateManager(cache_dir=tmp_path)
    monkeypatch.setattr("coursepilot.player.state.WatchStateManager", lambda: sm)

    # Record completed watch
    sm.record_completed_video(
        course_id="1103",
        course_name="기초전자실험",
        target_week="2주차",
        video_title="2주차 1차시",
        task_title="[기전실] 2주차 1차시 강의 시청",
        notion_completed=False,
    )
    sm.record_completed_video(
        course_id="1103",
        course_name="기초전자실험",
        target_week="2주차",
        video_title="2주차 2차시",
        task_title="[기전실] 2주차 2차시 강의 시청",
        notion_completed=False,
    )

    settings = Settings(
        lms_username="test",
        lms_password="pwd",
        notion_token="test_token",
        notion_database_id="db_id",
        session_cache_path=tmp_path / "session.json",
    )
    monkeypatch.setattr("coursepilot.cli.get_settings", lambda: settings)

    mock_notion_client = MagicMock()
    mock_notion_client.query_existing_pages.return_value = [
        ExistingPage(page_id="p_99", title="[기전실] 2주차 1차시 강의 시청"),
        ExistingPage(page_id="p_100", title="[기전실] 2주차 2차시 강의 시청"),
    ]
    monkeypatch.setattr("coursepilot.cli.NotionClient", lambda settings: mock_notion_client)

    runner = CliRunner()
    selected = "[기전실] 2주차 1차시 강의 시청"
    preview = runner.invoke(cli, ["watch", "sync-notion", "--course", "기초전자실험", "--task-title", selected, "--dry-run", "--json"])
    assert preview.exit_code == 0, preview.output
    preview_data = json.loads(preview.output)
    assert preview_data["dry_run"] is True
    assert preview_data["planned_count"] == 1
    assert preview_data["planned_tasks"] == [selected]
    assert preview_data["synced_count"] == 0
    mock_notion_client.mark_task_completed.assert_not_called()
    assert len(sm.get_recent_history(uncompleted_only=True)) == 2

    res = runner.invoke(cli, ["watch", "sync-notion", "--course", "기초전자실험", "--task-title", selected, "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["synced_count"] == 1
    assert data["synced_tasks"] == ["[기전실] 2주차 1차시 강의 시청"]
    mock_notion_client.mark_task_completed.assert_called_once_with("p_99")

    # History should now be marked as synced
    uncompleted = sm.get_recent_history(uncompleted_only=True)
    assert [rec.task_title for rec in uncompleted] == ["[기전실] 2주차 2차시 강의 시청"]


LMS_VOD = "https://lxp.kau.ac.kr/mod/vod/view.php?id="


@pytest.fixture
def run_watch(monkeypatch, sample_courses, tmp_path, course_mapping_file):
    """Plays invented videos (LMS numbers 10, 11, ...) and returns the result, the Notion fake and the state manager."""
    settings = Settings(
        lms_username="test", lms_password="pwd", notion_token="test_token", notion_database_id="db_id",
        session_cache_path=tmp_path / "session.json", course_mappings_path=course_mapping_file, _env_file=None,
    )
    notion, manager = MagicMock(), WatchStateManager(cache_dir=tmp_path)
    monkeypatch.setattr("coursepilot.player.runner.extract_courses", lambda page, url: sample_courses)
    monkeypatch.setattr("coursepilot.player.runner.NotionClient", lambda settings: notion)

    def run(answers=(), completed=(True,), course="디시설"):
        """`answers` are the Scheduler pages, or the error, that Notion gives after each finished video."""
        lectures = [
            LectureItem(
                course_id="1113", week_number=4, clip_number=n + 1, title=f"4주차 {n + 1}차시",
                full_title=f"[디시설] 4주차 {n + 1}차시", link=f"{LMS_VOD}{10 + n}", status=AttendanceStatus.INCOMPLETE,
            )
            for n in range(len(completed))
        ]
        monkeypatch.setattr("coursepilot.player.runner.scrape_course", lambda page, course, nav: (lectures, []))
        outcomes = iter(completed)

        def play(**kwargs):
            # Whatever was read before the first video is too old.
            notion.query_existing_pages.side_effect = notion.query_existing_pages.side_effect or list(answers)
            return PlaybackProgress(vod_url=kwargs["vod_url"], is_completed=next(outcomes))

        result = watch_course_vods(
            settings=settings, course_query=course, week_query="4", update_notion=True,
            player=MagicMock(play_vod=play), session_manager=MagicMock(), state_manager=manager,
        )
        return result, notion, manager

    run.manager, run.notion = manager, notion
    return run


def _page(page_id, title, module_id=None):
    memo = f"LMS 바로가기: {LMS_VOD}{module_id}" if module_id else ""
    return ExistingPage(page_id=page_id, title=title, memo=memo)


def test_completion_finds_a_task_that_was_registered_during_playback(run_watch):
    result, notion, _ = run_watch([[_page("new", "[디시설] 4주차 1차시 강의 시청", "10")]])
    assert result.notion_updated_count == 1
    notion.mark_task_completed.assert_called_once_with("new")


def test_completion_finds_a_renamed_task_by_its_lms_address(run_watch):
    result, notion, manager = run_watch([[_page("renamed", "내가 고친 제목", "10")]])
    assert result.notion_updated_count == 1
    notion.mark_task_completed.assert_called_once_with("renamed")
    assert manager.get_recent_history(uncompleted_only=False)[0].source_url == LMS_VOD + "10"


@pytest.mark.parametrize("pages", [
    [_page("other", "[디시설] 4주차 1차시 강의 시청", "99")],
    [_page("a", "[디시설] 4주차 1차시 강의 시청"), _page("b", "[디시설] 4주차 1차시 강의 시청")],
], ids=["another activity", "two pages"])
def test_completion_never_guesses_between_tasks(run_watch, pages):
    result, notion, manager = run_watch([pages])
    assert (result.completed_vods, result.notion_updated_count) == (1, 0)
    notion.mark_task_completed.assert_not_called()
    assert manager.get_recent_history(uncompleted_only=True), "sync-notion must still offer it"


@pytest.mark.parametrize("course_query", ["없는 과목", "기초전자실험"], ids=["unknown course", "unreadable course"])
def test_a_failed_preview_does_not_touch_a_running_watch(sample_courses, monkeypatch, tmp_path, course_query):
    monkeypatch.setattr("coursepilot.player.runner.extract_courses", lambda page, url: sample_courses)
    monkeypatch.setattr("coursepilot.player.runner.scrape_course", MagicMock(side_effect=RuntimeError("unreadable")))
    manager = WatchStateManager(cache_dir=tmp_path)
    manager.write_state(WatchState(status="running", pid=os.getpid(), course_name="재생 중인 과목"))
    before = manager.get_state_file_path().read_bytes()

    result = watch_course_vods(
        settings=Settings(lms_username="t", lms_password="p", _env_file=None), course_query=course_query,
        dry_run=True, player=MagicMock(), session_manager=MagicMock(), state_manager=manager,
    )
    assert result.error_message
    assert manager.get_state_file_path().read_bytes() == before


def test_sync_notion_matches_by_lms_address_first(monkeypatch, tmp_path):
    manager = WatchStateManager(cache_dir=tmp_path)
    monkeypatch.setattr("coursepilot.player.state.WatchStateManager", lambda: manager)
    for title, module_id in (("이름이 바뀐 영상", "10"), ("다른 활동의 제목", "11"), ("주소가 없는 옛 기록", ""), ("주소가 없는 옛 기록 2", "")):
        manager.record_completed_video(
            course_id="1", course_name="예시", target_week="1주차", video_title=title, task_title=title,
            source_url=LMS_VOD + module_id if module_id else "",
        )
    settings = Settings(notion_token="test_token", notion_database_id="db_id", _env_file=None)
    monkeypatch.setattr("coursepilot.cli.get_settings", lambda: settings)
    notion = MagicMock()
    notion.query_existing_pages.return_value = [
        _page("p1", "내가 고친 제목", "10"), _page("p2", "다른 활동의 제목", "99"),
        _page("p3", "주소가 없는 옛 기록"), _page("p4", "주소가 없는 옛 기록 2", "12"),
    ]
    monkeypatch.setattr("coursepilot.cli.NotionClient", lambda settings: notion)

    data = json.loads(CliRunner().invoke(cli, ["watch", "sync-notion", "--json"]).output)

    assert data["synced_tasks"] == ["이름이 바뀐 영상", "주소가 없는 옛 기록"]
    assert data["ambiguous_tasks"] == ["다른 활동의 제목", "주소가 없는 옛 기록 2"]
    assert [call.args for call in notion.mark_task_completed.call_args_list] == [("p1",), ("p3",)]


def test_sync_notion_keeps_two_videos_with_one_title_apart(monkeypatch, tmp_path):
    """Video 10 was the first clip; video 12 was then put before it and got the same title."""
    manager = WatchStateManager(cache_dir=tmp_path)
    monkeypatch.setattr("coursepilot.player.state.WatchStateManager", lambda: manager)
    for module_id in ("10", "12"):
        manager.record_completed_video(
            course_id="1", course_name="예시", target_week="4주차", video_title="v", task_title="같은 제목",
            source_url=LMS_VOD + module_id,
        )
    settings = Settings(notion_token="test_token", notion_database_id="db_id", _env_file=None)
    monkeypatch.setattr("coursepilot.cli.get_settings", lambda: settings)
    notion = MagicMock()
    notion.query_existing_pages.return_value = [_page("p10", "같은 제목", "10")]
    monkeypatch.setattr("coursepilot.cli.NotionClient", lambda settings: notion)

    data = json.loads(CliRunner().invoke(cli, ["watch", "sync-notion", "--json"]).output)

    notion.mark_task_completed.assert_called_once_with("p10")
    assert (data["synced_count"], data["ambiguous_tasks"]) == (1, ["같은 제목"])
    assert [record.source_url for record in manager.get_recent_history()] == [LMS_VOD + "12"]


def test_a_notion_failure_does_not_stop_the_next_video(run_watch):
    page = _page("second", "[디시설] 4주차 2차시 강의 시청", "11")
    result, notion, manager = run_watch([RuntimeError("down"), [page]], completed=(True, True))
    assert (result.completed_vods, result.notion_updated_count, result.error_message) == (2, 1, None)
    notion.mark_task_completed.assert_called_once_with("second")
    assert [record.task_title for record in manager.get_recent_history()] == ["[디시설] 4주차 1차시 강의 시청"]


def test_a_finished_video_is_recorded_before_notion_is_read(run_watch):
    with pytest.raises(KeyboardInterrupt):
        run_watch([KeyboardInterrupt()])
    assert [record.source_url for record in run_watch.manager.get_recent_history()] == [LMS_VOD + "10"]


@pytest.mark.parametrize("completed, status", [((True, True), "completed"), ((True, False), "error")])
def test_only_a_watch_that_finished_every_video_is_completed(run_watch, completed, status):
    _, _, manager = run_watch([[], []], completed=completed)
    state = manager.read_state()
    assert state.status == status
    assert (state.progress_percent == 100.0) == (status == "completed")
    assert status == "completed" or "2개 중 1개" in state.error_message


def test_an_unknown_course_ends_a_real_watch_with_a_plain_error(run_watch):
    result, _, manager = run_watch(course="없는 과목")
    assert "없는 과목" in result.error_message
    assert manager.read_state().status == "error"
