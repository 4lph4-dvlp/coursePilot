"""Unit tests for WatchStateManager and watch state/history persistence."""

import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from coursepilot.player.models import WatchHistoryRecord, WatchState
from coursepilot.player.state import WatchStateManager


def test_pid_liveness_tracks_a_real_child_process(tmp_path: Path):
    manager = WatchStateManager(cache_dir=tmp_path)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
    try:
        assert manager._is_pid_alive(child.pid) is True
        child.wait(timeout=10)
        assert manager._is_pid_alive(child.pid) is False
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


def test_watch_state_lifecycle(tmp_path: Path):
    manager = WatchStateManager(cache_dir=tmp_path)

    # Initial state should be None
    assert manager.read_state() is None

    # Write running state
    state = WatchState(
        status="running",
        course_name="기초전자실험",
        course_id="1103",
        target_week="2주차",
        video_index=1,
        total_videos=2,
        current_video_title="2주차 1차시 실험",
        duration=300.0,
        current_time=150.0,
        progress_percent=50.0,
        remaining_seconds=150.0,
        pid=12345,
    )
    manager.write_state(state)

    # Read back
    read_back = manager.read_state()
    assert read_back is not None
    assert read_back.status == "running"
    assert read_back.course_name == "기초전자실험"
    assert read_back.video_index == 1
    assert read_back.progress_percent == 50.0
    assert read_back.pid == 12345

    # Clear state
    manager.clear_state()
    assert manager.read_state() is None


def test_watch_state_corrupted_file(tmp_path: Path):
    manager = WatchStateManager(cache_dir=tmp_path)
    state_file = manager.get_state_file_path()
    state_file.write_text("invalid json content", encoding="utf-8")

    assert manager.read_state() is None


def test_watch_history_recording_and_sync(tmp_path: Path):
    manager = WatchStateManager(cache_dir=tmp_path)

    # Empty history initially
    assert manager.get_recent_history() == []

    # Record 2 completed videos
    manager.record_completed_video(
        course_id="1103",
        course_name="기초전자실험",
        target_week="2주차",
        video_title="2주차 1차시",
        task_title="[기전실] 2주차 1차시 강의 시청",
        notion_completed=False,
    )
    manager.record_completed_video(
        course_id="1113",
        course_name="디지털시스템설계",
        target_week="3주차",
        video_title="3주차 1차시",
        task_title="[디시설] 3주차 1차시 강의 시청",
        notion_completed=False,
    )

    uncompleted = manager.get_recent_history(uncompleted_only=True)
    assert len(uncompleted) == 2

    # Query with course filter
    filtered = manager.get_recent_history(course_query="디시설")
    assert len(filtered) == 1
    assert filtered[0].course_name == "디지털시스템설계"

    # Mark first task as synced in Notion
    manager.mark_history_notion_synced(uncompleted[:1])

    # Check uncompleted again
    uncompleted_after = manager.get_recent_history(uncompleted_only=True)
    assert len(uncompleted_after) == 1
    assert uncompleted_after[0].task_title == "[디시설] 3주차 1차시 강의 시청"

    # Check all history
    all_history = manager.get_recent_history(uncompleted_only=False)
    assert len(all_history) == 2
    assert all_history[0].notion_completed is True
    assert all_history[1].notion_completed is False


def test_stop_running_process_active(tmp_path: Path, monkeypatch):
    manager = WatchStateManager(cache_dir=tmp_path)

    state = WatchState(
        status="running",
        course_name="기초전자실험",
        pid=99999,
    )
    manager.write_state(state)

    # Mock _is_pid_alive: first True, then False after termination
    alive_calls = [True, False]
    monkeypatch.setattr(manager, "_is_pid_alive", lambda pid: alive_calls.pop(0) if alive_calls else False)
    mock_term = MagicMock(return_value=True)
    monkeypatch.setattr(manager, "_terminate_pid", mock_term)

    stopped = manager.stop_running_process()
    assert stopped is True
    mock_term.assert_called_once_with(99999)

    final_state = manager.read_state()
    assert final_state is not None
    assert final_state.status == "stopped"


def test_stop_running_process_inactive(tmp_path: Path, monkeypatch):
    manager = WatchStateManager(cache_dir=tmp_path)

    state = WatchState(
        status="running",
        course_name="기초전자실험",
        pid=88888,
    )
    manager.write_state(state)

    # Process already dead
    monkeypatch.setattr(manager, "_is_pid_alive", lambda pid: False)
    mock_term = MagicMock()
    monkeypatch.setattr(manager, "_terminate_pid", mock_term)

    stopped = manager.stop_running_process()
    assert stopped is False
    assert mock_term.call_count == 0

    final_state = manager.read_state()
    assert final_state is not None
    assert final_state.status == "stopped"


def _exited_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait(timeout=10)
    return child.pid


def test_watch_is_running_only_while_its_process_lives(tmp_path: Path):
    manager = WatchStateManager(cache_dir=tmp_path)
    assert manager.is_watch_running() is False

    manager.write_state(WatchState(status="running", pid=os.getpid()))
    assert manager.is_watch_running() is True

    manager.write_state(WatchState(status="completed", pid=os.getpid()))
    assert manager.is_watch_running() is False

    manager.write_state(WatchState(status="running", pid=_exited_pid()))
    assert manager.is_watch_running() is False


@pytest.mark.skipif(os.name != "nt", reason="process start time is read on Windows only")
def test_crashed_watch_does_not_count_when_another_process_took_its_pid(tmp_path: Path):
    manager = WatchStateManager(cache_dir=tmp_path)
    before_this_process = datetime.now() - timedelta(days=30)
    manager.write_state(WatchState(status="running", pid=os.getpid(), updated_at=before_this_process))
    assert manager.is_watch_running() is False


@pytest.mark.skipif(os.name != "nt", reason="process start time is read on Windows only")
def test_a_process_windows_does_not_let_us_open_is_not_our_watch(tmp_path: Path, monkeypatch):
    """After a restart the stale PID can belong to a system service, which would block every comparison."""
    manager = WatchStateManager(cache_dir=tmp_path)
    manager.write_state(WatchState(status="running", pid=99999))
    monkeypatch.setattr(manager, "_is_pid_alive", lambda pid: True)
    monkeypatch.setattr(manager, "_process_started_at", lambda pid: None)
    assert manager.is_watch_running() is False
    monkeypatch.setattr("coursepilot.player.state.os.name", "posix")
    assert manager.is_watch_running() is True


def test_a_crashed_watch_is_reported_as_an_error(tmp_path: Path):
    manager = WatchStateManager(cache_dir=tmp_path)
    assert manager.read_live_state() is None

    manager.write_state(WatchState(status="running", pid=os.getpid(), course_name="예시 과목"))
    assert manager.read_live_state().status == "running"

    manager.write_state(WatchState(status="running", pid=_exited_pid(), course_name="예시 과목", current_time=42.0))
    state = manager.read_live_state()
    assert (state.status, state.course_name, state.current_time) == ("error", "예시 과목", 42.0)
    assert "종료" in state.error_message
    assert manager.read_state().status == "running", "reading must not change the file"


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to replace a file that is open")
def test_a_state_is_not_lost_while_another_program_reads_the_file(tmp_path: Path):
    manager = WatchStateManager(cache_dir=tmp_path)
    manager.write_state(WatchState(status="running", pid=os.getpid()))
    reader = manager.get_state_file_path().open(encoding="utf-8")
    release = threading.Timer(0.15, reader.close)
    release.start()
    try:
        manager.write_state(WatchState(status="completed", pid=os.getpid()))
    finally:
        release.join()
    assert manager.read_state().status == "completed"
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to replace a file that is open")
def test_a_finished_video_is_not_lost_while_another_program_reads_the_history(tmp_path: Path):
    manager = WatchStateManager(cache_dir=tmp_path)
    video = {"course_id": "1", "course_name": "예시", "target_week": "1주차", "video_title": "v"}
    manager.record_completed_video(**video, task_title="첫 영상")
    reader = manager.get_history_file_path().open(encoding="utf-8")
    release = threading.Timer(0.15, reader.close)
    release.start()
    try:
        manager.record_completed_video(**video, task_title="둘째 영상")
    finally:
        release.join()
    assert [record.task_title for record in manager.get_recent_history()] == ["첫 영상", "둘째 영상"]


def test_marking_one_video_leaves_another_with_the_same_title(tmp_path: Path):
    """Titles are numbered by position, so a video that is added later can take over a title."""
    manager = WatchStateManager(cache_dir=tmp_path)
    for module_id in ("10", "12"):
        manager.record_completed_video(
            course_id="1", course_name="예시", target_week="4주차", video_title="v", task_title="4주차 1차시",
            source_url=f"https://example.invalid/mod/vod/view.php?id={module_id}",
        )
    manager.mark_history_notion_synced(manager.get_recent_history()[:1])
    assert [record.source_url[-2:] for record in manager.get_recent_history()] == ["12"]
