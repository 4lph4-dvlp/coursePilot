"""State management and persistence for VOD playback lifecycle and history."""

from __future__ import annotations

import json
import logging
import os
import signal
import time
from datetime import datetime
from pathlib import Path

from coursepilot.config import Settings, get_settings, resolve_data_path
from coursepilot.player.models import WatchHistoryRecord, WatchState

logger = logging.getLogger(__name__)


def _replace_file(source: Path, target: Path) -> None:
    """Replaces a file; Windows refuses that while another program has the old one open, so wait a moment."""
    for _ in range(5):
        try:
            source.replace(target)
            return
        except PermissionError:
            time.sleep(0.1)
    source.replace(target)


class WatchStateManager:
    """Manages atomic state tracking, stop signals, and completed watch history."""

    def __init__(self, cache_dir: Path | None = None, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.cache_dir = resolve_data_path(Path(cache_dir)) if cache_dir else self.settings.session_cache_path.parent

    def get_state_file_path(self) -> Path:
        """Returns the file path for real-time watch state."""
        return self.cache_dir / "watch_state.json"

    def get_history_file_path(self) -> Path:
        """Returns the file path for persistent watch history."""
        return self.cache_dir / "watch_history.json"

    def write_state(self, state: WatchState) -> None:
        """Atomically writes current watch state to JSON using a temp file and replace (D-12-04)."""
        path = self.get_state_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(".tmp")
        try:
            temp_path.write_text(state.model_dump_json(indent=2), encoding="utf-8")
            _replace_file(temp_path, path)
        except Exception as e:
            logger.error(f"Failed to write watch state: {e}")
            if temp_path.exists():
                temp_path.unlink(missing_ok=True)

    def read_state(self) -> WatchState | None:
        """Reads and parses current watch state; returns None if missing or corrupted."""
        path = self.get_state_file_path()
        if not path.exists():
            return None
        try:
            content = path.read_text(encoding="utf-8")
            return WatchState.model_validate_json(content)
        except Exception as e:
            logger.debug(f"Failed to parse watch state: {e}")
            return None

    def clear_state(self) -> None:
        """Cleans up the state file or resets state to idle."""
        path = self.get_state_file_path()
        if path.exists():
            try:
                path.unlink(missing_ok=True)
            except Exception as e:
                logger.debug(f"Failed to unlink state file: {e}")

    def record_completed_video(
        self,
        course_id: str,
        course_name: str,
        target_week: str,
        video_title: str,
        task_title: str,
        notion_completed: bool = False,
        source_url: str = "",
    ) -> WatchHistoryRecord:
        """Appends a completed video playback record to watch_history.json (D-12-07)."""
        history_path = self.get_history_file_path()
        history_path.parent.mkdir(parents=True, exist_ok=True)

        records: list[dict] = []
        if history_path.exists():
            try:
                data = json.loads(history_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    records = data
            except Exception as e:
                logger.warning(f"Failed to load existing watch history: {e}")
                records = []

        new_record = WatchHistoryRecord(
            course_id=course_id,
            course_name=course_name,
            target_week=target_week,
            video_title=video_title,
            task_title=task_title,
            source_url=source_url,
            watched_at=datetime.now(),
            notion_completed=notion_completed,
        )
        records.append(new_record.model_dump(mode="json"))

        temp_path = history_path.with_suffix(".tmp")
        try:
            temp_path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
            _replace_file(temp_path, history_path)
            logger.info(f"Recorded completed video to history: {video_title}")
        except Exception as e:
            logger.error(f"Failed to save watch history: {e}")
            if temp_path.exists():
                temp_path.unlink(missing_ok=True)
        return new_record

    def get_recent_history(
        self,
        course_query: str | None = None,
        uncompleted_only: bool = True,
    ) -> list[WatchHistoryRecord]:
        """Reads history records, optionally filtering by course query and completion status."""
        history_path = self.get_history_file_path()
        if not history_path.exists():
            return []

        try:
            data = json.loads(history_path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                return []
            parsed = [WatchHistoryRecord.model_validate(item) for item in data]
        except Exception as e:
            logger.error(f"Failed to read watch history: {e}")
            return []

        results = []
        q = course_query.strip().lower() if course_query else None

        for rec in parsed:
            if uncompleted_only and rec.notion_completed:
                continue
            if q:
                if q not in rec.course_name.lower() and q not in rec.task_title.lower():
                    continue
            results.append(rec)

        return results

    def mark_history_notion_synced(self, records: list[WatchHistoryRecord]) -> None:
        """Marks these videos in watch_history.json as completed in Notion.

        The LMS address is part of the identity, because titles are numbered by position and can move.
        """
        history_path = self.get_history_file_path()
        if not history_path.exists() or not records:
            return

        synced = {(record.task_title, record.source_url) for record in records}
        try:
            data = json.loads(history_path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                return
            updated = False
            for item in data:
                if (item.get("task_title"), item.get("source_url", "")) in synced:
                    item["notion_completed"] = True
                    updated = True

            if updated:
                temp_path = history_path.with_suffix(".tmp")
                temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                _replace_file(temp_path, history_path)
        except Exception as e:
            logger.error(f"Failed to update watch history sync status: {e}")

    def _is_pid_alive(self, pid: int) -> bool:
        """Checks if a process with given PID is currently active."""
        if pid <= 0:
            return False
        if os.name == "nt":
            # Windows does not support POSIX signal 0 as a liveness probe.
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: process exists
            try:
                exit_code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return exit_code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    def _process_started_at(self, pid: int) -> float | None:
        """Start time of a process as a timestamp, or None where it cannot be read."""
        if os.name != "nt":
            return None
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not kernel32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return None
            # FILETIME counts 100 ns steps from 1601-01-01 UTC.
            return ((created.dwHighDateTime << 32) + created.dwLowDateTime) / 10_000_000 - 11_644_473_600
        finally:
            kernel32.CloseHandle(handle)

    def is_watch_running(self) -> bool:
        """Whether a watch is really playing now; a crashed watch leaves a stale 'running' behind."""
        state = self.read_state()
        return state is not None and state.status == "running" and self._is_playing(state)

    def read_live_state(self) -> WatchState | None:
        """The recorded state, but a watch whose process is gone is an error instead of 'running'."""
        state = self.read_state()
        if state is None or state.status != "running" or self._is_playing(state):
            return state
        message = "시청 프로그램이 끝까지 재생하지 못하고 종료되었습니다."
        return state.model_copy(update={"status": "error", "error_message": message})

    def _is_playing(self, state: WatchState) -> bool:
        """Whether the process that wrote a 'running' state still exists."""
        if not self._is_pid_alive(state.pid):
            return False
        started_at = self._process_started_at(state.pid)
        if started_at is None:
            # Windows lets us open a watch of the same user, so this is a system process with its old PID.
            return os.name != "nt"
        # A process younger than the last state update is another program that got the same PID.
        return started_at <= state.updated_at.timestamp()

    def _terminate_pid(self, pid: int) -> bool:
        """Sends termination signal to the process."""
        if pid <= 0:
            return False
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except OSError:
            return False

    def stop_running_process(self) -> bool:
        """Terminates the active playback process if running and updates state (D-12-06)."""
        state = self.read_state()
        if not state or not state.pid:
            return False

        if not self._is_pid_alive(state.pid):
            if state.status == "running":
                state.status = "stopped"
                self.write_state(state)
            return False

        success = self._terminate_pid(state.pid)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if not self._is_pid_alive(state.pid):
                break
            time.sleep(0.2)

        state.status = "stopped"
        self.write_state(state)
        return success
