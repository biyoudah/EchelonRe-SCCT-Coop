"""Dual-instance game orchestrator for ScctCoopNet.dll test automation.

Drives two splintercell3.exe instances via named pipes when SCCT_TEST_MODE=1,
parses JSONL telemetry, and provides scripted input (DirectInput 8 override).
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import win32pipe
import win32file
import pywintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .win_job import TestProcessJob

_VALID_OR_LONE_BS_RE = re.compile(r'\\(["\\/bfnrt]|u[0-9a-fA-F]{4})|\\')


def _get_desktop_size() -> tuple[int, int]:
    """Return primary desktop (width, height) in pixels, with a safe fallback."""
    try:
        user32 = ctypes.windll.user32
        w = int(user32.GetSystemMetrics(0))
        h = int(user32.GetSystemMetrics(1))
        if w > 0 and h > 0:
            return w, h
    except Exception:
        pass
    return 1920, 1080


def _default_window_rects() -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Compute desktop-safe side-by-side (host_rect, guest_rect) within visible screen bounds."""
    screen_w, screen_h = _get_desktop_size()
    w = min(960, max(640, screen_w // 2))
    h = min(1040, max(480, screen_h - 40))
    w = min(w, screen_w)
    h = min(h, screen_h)
    guest_x = min(w, max(0, screen_w - w))
    return (0, 0, w, h), (guest_x, 0, w, h)


def _sanitize_jsonl_backslashes(line: str) -> str:
    """Escape lone Windows backslashes not followed by a valid JSON escape."""
    return _VALID_OR_LONE_BS_RE.sub(
        lambda m: m.group(0) if m.group(1) is not None else r"\\",
        line,
    )


@dataclass
class GameInstance:
    role: str  # "host" or "guest"
    pid: int
    proc: subprocess.Popen
    pipe_path: str
    jsonl_path: str
    window_rect: tuple[int, int, int, int] = (0, 0, 960, 1040)
    events: list[dict] = field(default_factory=list)
    _pipe: object = None
    _jsonl_fh: object = None
    _jsonl_pos: int = 0
    _stop: threading.Event = field(default_factory=threading.Event)

    def send_cmd(self, cmd: str) -> None:
        """Send a single-line command to the game's named pipe."""
        if self._pipe is None:
            self._pipe = win32file.CreateFile(
                self.pipe_path,
                win32file.GENERIC_WRITE,
                0,
                None,
                win32file.OPEN_EXISTING,
                0,
                None,
            )
        payload = (cmd + "\n").encode("utf-8")
        win32file.WriteFile(self._pipe, payload)

    def key_tap(self, dik_code: int, hold_ms: int = 100) -> None:
        self.send_cmd(f"KEY_TAP {dik_code} {hold_ms}")

    def key_hold(self, dik_code: int, total_ms: int, pause_ms: int = 30) -> None:
        """Hold a DirectInput key across <=450 ms chunks to respect the 500 ms C++ clamp."""
        remaining = max(0, int(total_ms))
        while remaining > 0:
            chunk = min(450, remaining)
            self.key_tap(dik_code, chunk)
            time.sleep((chunk + max(0, pause_ms)) / 1000.0)
            remaining -= chunk

    def mouse_click(self, x: int, y: int) -> None:
        self.send_cmd(f"MOUSE_CLICK {x} {y}")

    def teleport(self, x: float, y: float, z: float) -> None:
        self.send_cmd(f"TELEPORT {x:.1f} {y:.1f} {z:.1f}")

    def capture_frame(self, path: str) -> None:
        self.send_cmd(f"CAPTURE_FRAME {path}")

    def voice_tone(self, hz: int, duration_ms: int) -> None:
        self.send_cmd(f"VOICE_TONE {hz} {duration_ms}")

    def voice_mute(self) -> None:
        self.send_cmd("VOICE_MUTE")

    def query_state(self) -> None:
        self.send_cmd("QUERY_STATE")

    def read_events(self) -> list[dict]:
        """Read complete newline-terminated JSONL events since last call."""
        if self._jsonl_fh is None:
            if not os.path.isfile(self.jsonl_path):
                return []
            self._jsonl_fh = open(self.jsonl_path, "rb")
            self._jsonl_pos = 0
        self._jsonl_fh.seek(self._jsonl_pos)
        chunk = self._jsonl_fh.read()
        if not chunk:
            return []
        last_nl = chunk.rfind(b"\n")
        if last_nl == -1:
            return []
        consumed = chunk[: last_nl + 1]
        self._jsonl_pos += len(consumed)

        new_events = []
        for raw_line in consumed.splitlines():
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                new_events.append(json.loads(line))
            except json.JSONDecodeError:
                sanitized = _sanitize_jsonl_backslashes(line)
                try:
                    new_events.append(json.loads(sanitized))
                except json.JSONDecodeError:
                    pass
        self.events.extend(new_events)
        return new_events

    def wait_for_event(self, event_name: str, timeout: float = 30.0, from_index: int = 0) -> Optional[dict]:
        """Block until a specific event appears in the JSONL stream."""
        for ev in self.events[from_index:]:
            if ev.get("event") == event_name:
                return ev
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for ev in self.read_events():
                if ev.get("event") == event_name:
                    return ev
            time.sleep(0.1)
        return None

    def wait_for_note(self, substr: str, timeout: float = 30.0, from_index: int = 0) -> Optional[dict]:
        """Block until an scda_note event containing substr appears."""
        for ev in self.events[from_index:]:
            if ev.get("event") == "scda_note" and substr in ev.get("note", ""):
                return ev
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for ev in self.read_events():
                if ev.get("event") == "scda_note" and substr in ev.get("note", ""):
                    return ev
            time.sleep(0.1)
        return None

    def wait_for_file(self, path: str, timeout: float = 5.0) -> bool:
        """Wait until a file written by CAPTURE_FRAME exists, is non-empty, and has no .tmp sibling."""
        deadline = time.monotonic() + timeout
        tmp_path = path + ".tmp"
        while time.monotonic() < deadline:
            if os.path.isfile(path) and os.path.getsize(path) > 0 and not os.path.exists(tmp_path):
                return True
            time.sleep(0.05)
        return os.path.isfile(path) and os.path.getsize(path) > 0 and not os.path.exists(tmp_path)

    def has_event(self, event_name: str) -> bool:
        self.read_events()
        return any(ev.get("event") == event_name for ev in self.events)

    def child_pid(self) -> Optional[int]:
        """Return the child splintercell3.exe PID spawned by scct-coop-launch.exe, if found."""
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        TH32CS_SNAPPROCESS = 0x00000002
        kernel32 = ctypes.windll.kernel32
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == wintypes.HANDLE(-1).value:
            return None
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
                return None
            while True:
                if entry.th32ParentProcessID == self.pid:
                    return int(entry.th32ProcessID)
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
        finally:
            kernel32.CloseHandle(snap)
        return None

    def cleanup(self) -> None:
        self._stop.set()
        if self._pipe:
            try:
                self._pipe.close()
            except Exception:
                pass
        if self._jsonl_fh:
            try:
                self._jsonl_fh.close()
            except Exception:
                pass


class GameOrchestrator:
    """Spawns and manages two splintercell3.exe instances for co-op testing."""

    def __init__(
        self,
        host_exe: str,
        guest_exe: str,
        launch_exe: str = "scct-coop-launch.exe",
        relay_addr: str = "127.0.0.1:27100",
        test_dir: Optional[str] = None,
        dare_redirect_mode: str = "scda_only",
        map_name: Optional[str] = None,
    ):
        self.host_exe = Path(host_exe)
        self.guest_exe = Path(guest_exe)
        self.launch_exe = launch_exe
        self.relay_addr = relay_addr
        self._owns_test_dir = test_dir is None
        self.test_dir = test_dir or tempfile.mkdtemp(prefix="scct_test_")
        self.dare_redirect_mode = dare_redirect_mode
        self.map_name = map_name
        self.job = TestProcessJob()
        self.host: Optional[GameInstance] = None
        self.guest: Optional[GameInstance] = None
        self._relay_proc: Optional[subprocess.Popen] = None

    def __enter__(self) -> "GameOrchestrator":
        self.job.__enter__()
        return self

    def __exit__(self, *args) -> None:
        self.cleanup()
        self.job.__exit__(*args)

    def _ensure_relay(self) -> None:
        if self._relay_proc is not None:
            return
        repo_root = Path(__file__).resolve().parent.parent.parent
        relay_exe = repo_root / "coop-net" / "build" / "Release" / "scct-lan-relay.exe"
        if relay_exe.is_file():
            self._relay_proc = self.job.spawn(
                [str(relay_exe), "--listen", self.relay_addr],
                env=os.environ.copy(),
                cwd=str(relay_exe.parent),
            )
            time.sleep(0.5)

    def _spawn(self, role: str, exe_path: Path, player_name: str, window_rect: str, local_ip: str,
               extra_env: dict | None = None) -> GameInstance:
        game_dir = str(exe_path.parent)
        jsonl_path = os.path.join(self.test_dir, f"scct_test_{role}.jsonl")
        pipe_path = rf"\\.\pipe\scct_test_cmd_{role}_{os.getpid()}"

        env = os.environ.copy()
        env["SCCT_TEST_MODE"] = "1"
        env["SCCT_TEST_ROLE"] = role
        env["SCCT_TEST_PIPE"] = pipe_path
        env["SCCT_TEST_JSONL"] = jsonl_path
        env["SCCT_ALLOW_MULTI_INSTANCE"] = "1"
        env["SCCT_WINDOW_RECT"] = window_rect
        env["SCCT_NAME"] = player_name
        env["SCCT_VOICE"] = "1"
        env["SCCT_MAX_FPS"] = "60"
        env["SCCT_DARE_REDIRECT_MODE"] = self.dare_redirect_mode
        if self.map_name:
            env["SCCT_TEST_MAP"] = self.map_name
        if extra_env:
            env.update(extra_env)

        args = [
            os.path.join(game_dir, self.launch_exe),
            "--visible",
            "--enabled", "1",
            "--transport", "1",
            "--relay", self.relay_addr,
            "--local-ip", local_ip,
            "--name", player_name,
            "--voice", "1",
            str(exe_path),
        ]

        proc = self.job.spawn(args, env=env, cwd=game_dir)

        # Keep the command pipe open. Closing it makes the server recycle the
        # instance, and the next CreateFile can miss the name entirely.
        deadline = time.monotonic() + 30.0
        pipe_handle = None
        while time.monotonic() < deadline:
            try:
                pipe_handle = win32file.CreateFile(
                    pipe_path,
                    win32file.GENERIC_WRITE,
                    0,
                    None,
                    win32file.OPEN_EXISTING,
                    0,
                    None,
                )
                break
            except pywintypes.error:
                time.sleep(0.2)

        if pipe_handle is None:
            proc.kill()
            raise TimeoutError(f"Named pipe {pipe_path} did not appear within 30 s")

        rect_parts = tuple(int(v) for v in window_rect.split(","))
        default_host_rect, _ = _default_window_rects()
        rect_tuple = rect_parts if len(rect_parts) == 4 else default_host_rect
        inst = GameInstance(
            role=role,
            pid=proc.pid,
            proc=proc,
            pipe_path=pipe_path,
            jsonl_path=jsonl_path,
            window_rect=rect_tuple,
        )
        inst._pipe = pipe_handle
        return inst

    def start(self, host_name: str = "HostAgent", guest_name: str = "GuestAgent",
              host_env: dict | None = None, guest_env: dict | None = None,
              start_relay: bool = True) -> None:
        """Launch local relay (if available and start_relay=True) and both game instances."""
        if start_relay:
            self._ensure_relay()
        host_rect, guest_rect = _default_window_rects()
        self.host = self._spawn(
            "host",
            self.host_exe,
            host_name,
            ",".join(str(v) for v in host_rect),
            "127.0.0.1",
            extra_env=host_env,
        )
        self.guest = self._spawn(
            "guest",
            self.guest_exe,
            guest_name,
            ",".join(str(v) for v in guest_rect),
            "127.0.0.2",
            extra_env=guest_env,
        )

    def mouse_click_window(self, role: str, rel_x: float = 0.5, rel_y: float = 0.5) -> None:
        """Send MOUSE_CLICK at normalized coordinates clamped inside the given role's visible SCCT_WINDOW_RECT."""
        inst = self.host if role == "host" else self.guest
        if inst is None:
            raise RuntimeError(f"GameInstance '{role}' is not started")
        wx, wy, ww, wh = inst.window_rect
        screen_w, screen_h = _get_desktop_size()
        abs_x = max(0, min(screen_w - 1, int(wx + ww * rel_x)))
        abs_y = max(0, min(screen_h - 1, int(wy + wh * rel_y)))
        inst.mouse_click(abs_x, abs_y)

    def navigate_lan_lobby(self) -> None:
        """Main menu to LAN co-op lobby, using the sequence that reaches Create/Join Match."""
        if self.host is None or self.guest is None:
            raise RuntimeError("navigate_lan_lobby requires start()")
        time.sleep(6.0)
        for inst in (self.host, self.guest):
            inst.send_cmd("KEY_TAP 208 150")
            time.sleep(0.2)
            inst.send_cmd("KEY_TAP 208 150")
            time.sleep(0.2)
            inst.send_cmd("KEY_TAP 28 200")
        time.sleep(3.0)
        for inst in (self.host, self.guest):
            inst.send_cmd("KEY_TAP 208 150")
            time.sleep(0.2)
            inst.send_cmd("KEY_TAP 28 200")
        time.sleep(2.5)
        self.host.send_cmd("KEY_TAP 28 200")
        time.sleep(0.3)
        self.guest.send_cmd("KEY_TAP 208 150")
        time.sleep(0.2)
        self.guest.send_cmd("KEY_TAP 28 200")
        time.sleep(4.0)

    def wait_for_both_events(self, event_name: str, timeout: float = 60.0) -> bool:
        """Block until both instances have logged a specific event."""
        if self.host is None or self.guest is None:
            return False
        h_ok = self.host.wait_for_event(event_name, timeout) is not None
        g_ok = self.guest.wait_for_event(event_name, timeout) is not None
        return h_ok and g_ok

    def cleanup(self) -> None:
        for inst in (self.host, self.guest):
            if inst:
                inst.cleanup()
                try:
                    inst.proc.kill()
                    inst.proc.wait(timeout=3)
                except Exception:
                    pass
        if self._relay_proc is not None:
            try:
                self._relay_proc.terminate()
                self._relay_proc.wait(timeout=2)
            except Exception:
                try:
                    self._relay_proc.kill()
                except Exception:
                    pass
            self._relay_proc = None
        if self._owns_test_dir and self.test_dir and os.path.isdir(self.test_dir):
            shutil.rmtree(self.test_dir, ignore_errors=True)
        self.host = None
        self.guest = None
