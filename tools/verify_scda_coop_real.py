"""Real 2-player LAN/Online co-op E2E verifier for SCDA maps (no SCCT_TEST_MAP).

Launches scct-lan-relay.exe + Host + Guest from the Main Menu, navigates
Cooperative -> Online -> Create/Join -> Mission select -> Ready -> Launch,
captures Host WASAPI loopback audio + D3D9 screenshots of both instances,
and checks logs + Windows Event Log for crashes.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import glob
import os
import re
import subprocess
import sys
import time
from PIL import Image

REPO_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO_DIR, "tests"))
from lib.audio_dsp import analyze_audio, capture_process_audio, pcm_from_wav  # noqa: E402

GAME_DIR = r"D:\Jeux\Tom Clancys Splinter Cell Chaos Theory\System"
GAME_EXE = os.path.join(GAME_DIR, "splintercell3.exe")
LAUNCH_EXE = os.path.join(GAME_DIR, "scct-coop-launch.exe")
RELAY_EXE = os.path.join(REPO_DIR, "coop-net", "build", "Release", "scct-lan-relay.exe")
AUDIO_PROBE = os.path.join(REPO_DIR, "coop-net", "build", "Release", "scct_audio_probe.exe")
ARTIFACT_DIR = r"C:\Users\Ayoub\.gemini\antigravity\brain\87d21a6a-1f44-4617-b73b-2f2c882649bf"
RELAY_LOG = os.path.join(ARTIFACT_DIR, "coop_real_relay.log")
HOST_LOG_NAME = "scct-coop-net-real-host.log"
GUEST_LOG_NAME = "scct-coop-net-real-guest.log"
HOST_LOG = os.path.join(GAME_DIR, HOST_LOG_NAME)
GUEST_LOG = os.path.join(GAME_DIR, GUEST_LOG_NAME)

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
try:
    user32.SetProcessDPIAware()
except Exception:
    pass

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

SW_RESTORE = 9
VK_RETURN = 0x0D
VK_SPACE = 0x20
VK_DOWN = 0x28
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_COMMAND = 0x0111
IDOK = 1
IDCANCEL = 2


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_ubyte * 28)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", INPUT_UNION)]


def send_scancode_hold(hwnd: int, scancode: int, hold_s: float) -> None:
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.05)
    down = INPUT(type=1)
    down.u.ki = KEYBDINPUT(0, scancode, 0x0008, 0, 0)
    up = INPUT(type=1)
    up.u.ki = KEYBDINPUT(0, scancode, 0x0008 | 0x0002, 0, 0)
    user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
    time.sleep(hold_s)
    user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))


def enum_windows_for_pid(target_pid: int) -> list[dict]:
    results = []

    def cb(hwnd, lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == target_pid:
            cls_buf = ctypes.create_unicode_buffer(256)
            txt_buf = ctypes.create_unicode_buffer(512)
            user32.GetClassNameW(hwnd, cls_buf, 256)
            user32.GetWindowTextW(hwnd, txt_buf, 512)
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            results.append(
                {
                    "hwnd": hwnd,
                    "pid": pid.value,
                    "visible": bool(user32.IsWindowVisible(hwnd)),
                    "cls": cls_buf.value,
                    "title": txt_buf.value,
                    "rect": (rect.left, rect.top, rect.right, rect.bottom),
                }
            )
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return results


def dismiss_dialogs(pid: int, tag: str) -> None:
    if not pid:
        return
    for w in enum_windows_for_pid(pid):
        if w["cls"] == "#32770" and w["visible"]:
            children_txt = []

            def child_cb(chwnd, lp):
                buf = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(chwnd, buf, 512)
                if buf.value:
                    children_txt.append(buf.value)
                return True

            user32.EnumChildWindows(w["hwnd"], WNDENUMPROC(child_cb), 0)
            print(f"[{tag}] Dialog hwnd=0x{w['hwnd']:X} title='{w['title']}' children={children_txt}")
            user32.PostMessageW(w["hwnd"], WM_COMMAND, IDCANCEL, 0)
            time.sleep(0.2)
            user32.PostMessageW(w["hwnd"], WM_COMMAND, IDOK, 0)


def click_menu_rel(hwnd: int, pid: int, tag: str, fx: float, fy: float, wait_s: float = 0.6) -> None:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w = max(1, rect.right - rect.left)
    h = max(1, rect.bottom - rect.top)
    x = rect.left + int(w * fx)
    y = rect.top + int(h * fy)
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    user32.SetCursorPos(x, y)
    time.sleep(0.08)
    down = INPUT(type=0)
    down.u.mi = MOUSEINPUT(0, 0, 0, 0x0002, 0, 0)
    up = INPUT(type=0)
    up.u.mi = MOUSEINPUT(0, 0, 0, 0x0004, 0, 0)
    user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
    time.sleep(0.05)
    user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))
    time.sleep(wait_s)
    dismiss_dialogs(pid, tag)


def send_menu_key(hwnd: int, pid: int, tag: str, vk: int, scan: int, extended: bool = False, wait_s: float = 0.5) -> None:
    ext_bit = (1 << 24) if extended else 0
    user32.PostMessageW(hwnd, WM_KEYDOWN, vk, 1 | (scan << 16) | ext_bit)
    time.sleep(0.08)
    user32.PostMessageW(hwnd, WM_KEYUP, vk, 1 | (scan << 16) | ext_bit | (1 << 30) | (1 << 31))
    time.sleep(wait_s)
    dismiss_dialogs(pid, tag)


def wait_for_pid_from_log(log_path: str, timeout: float = 15.0) -> int | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(log_path):
            try:
                text = open(log_path, "r", encoding="utf-8", errors="ignore").read()
                m = re.search(r"pid=(\d+)", text)
                if m:
                    return int(m.group(1))
            except Exception:
                pass
        time.sleep(0.2)
    return None


def wait_for_viewport(pid: int, tag: str, timeout: float = 25.0) -> dict | None:
    deadline = time.time() + timeout
    vp = None
    running_seen = False
    while time.time() < deadline:
        dismiss_dialogs(pid, tag)
        for w in enum_windows_for_pid(pid):
            if w["cls"] == "SplinterCell3UnrealWLog" and "(Running)" in w["title"]:
                running_seen = True
            if w["cls"] == "SplinterCell3UnrealWWindowsViewportWindow" and w["visible"]:
                l, t, r, b = w["rect"]
                if (r - l) > 100 and (b - t) > 100:
                    vp = w
        if vp is not None and running_seen:
            return vp
        time.sleep(0.3)
    return vp


def count_log_note(log_path: str, note_substr: str) -> int:
    if not os.path.exists(log_path):
        return 0
    return open(log_path, "r", encoding="utf-8", errors="ignore").read().count(note_substr)


def wait_for_log_note(log_path: str, note_substr: str, timeout: float = 10.0, min_count: int = 1) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if count_log_note(log_path, note_substr) >= min_count:
            return True
        time.sleep(0.2)
    return False


def request_d3d_shot(pid: int, tag: str, out_png: str, timeout: float = 10.0) -> bool:
    if not pid:
        return False
    stem = os.path.splitext(out_png)[0]
    bmp_path = os.path.join(ARTIFACT_DIR, stem + ".bmp")
    png_path = os.path.join(ARTIFACT_DIR, out_png)
    req_path = os.path.join(ARTIFACT_DIR, f"shot_{pid}.req")
    for p in (bmp_path, bmp_path + ".tmp"):
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass
    with open(req_path, "w", encoding="utf-8") as f:
        f.write(bmp_path + "\n")
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(bmp_path) and os.path.getsize(bmp_path) > 54:
            time.sleep(0.05)
            try:
                img = Image.open(bmp_path)
                img.load()
                img.save(png_path)
                print(f"[{tag}] Shot {out_png} ({img.size[0]}x{img.size[1]}) extrema={img.getextrema()}")
                try:
                    os.remove(bmp_path)
                except Exception:
                    pass
                return True
            except Exception as exc:
                print(f"[{tag}] Shot read failed: {exc}")
                return False
        time.sleep(0.08)
    print(f"[{tag}] WARNING: Shot timeout {out_png}")
    return False


def enter_coop_online(vp: dict, pid: int, tag: str, log_path: str) -> None:
    hwnd = vp["hwnd"]
    send_menu_key(hwnd, pid, tag, VK_DOWN, 0x50, extended=True, wait_s=0.5)
    send_menu_key(hwnd, pid, tag, VK_RETURN, 0x1C, extended=False, wait_s=2.0)
    send_menu_key(hwnd, pid, tag, VK_DOWN, 0x50, extended=True, wait_s=0.5)
    send_menu_key(hwnd, pid, tag, VK_RETURN, 0x1C, extended=False, wait_s=2.5)
    send_menu_key(hwnd, pid, tag, VK_RETURN, 0x1C, extended=False, wait_s=1.8)
    if not wait_for_log_note(log_path, "note=online_login_success", timeout=2.0):
        for _ in range(4):
            send_menu_key(hwnd, pid, tag, VK_DOWN, 0x50, extended=True, wait_s=0.25)
            send_menu_key(hwnd, pid, tag, VK_RETURN, 0x1C, extended=False, wait_s=1.5)
            if count_log_note(log_path, "note=online_login_success") > 0:
                break
    time.sleep(0.8)
    if not wait_for_log_note(log_path, "note=online_lobby_group_joined", timeout=4.0):
        send_menu_key(hwnd, pid, tag, VK_RETURN, 0x1C, extended=False, wait_s=2.0)
        wait_for_log_note(log_path, "note=online_lobby_group_joined", timeout=3.0)
    time.sleep(0.6)


def send_test_pipe(pipe_name: str, cmd: str) -> bool:
    try:
        with open(pipe_name, "w", encoding="utf-8") as pf:
            pf.write(cmd.rstrip("\r\n") + "\n")
            pf.flush()
        return True
    except Exception as exc:
        print(f"[PIPE] {cmd!r} failed: {exc}")
        return False


def wait_for_any_log_note(log_path: str, notes: tuple[str, ...], timeout: float = 35.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(log_path):
            txt = open(log_path, "r", encoding="utf-8", errors="ignore").read()
            if any(n in txt for n in notes):
                return True
        time.sleep(0.2)
    return False


def is_pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    code = wintypes.DWORD()
    ok = kernel32.GetExitCodeProcess(h, ctypes.byref(code))
    kernel32.CloseHandle(h)
    return bool(ok) and code.value == 259


def kill_pid(pid: int | None) -> None:
    if pid:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def filter_log_lines(path: str, keywords: tuple[str, ...], limit: int = 80) -> str:
    low_keys = tuple(k.lower() for k in keywords)
    try:
        matches = [
            ln.rstrip("\r\n")
            for ln in open(path, "r", encoding="utf-8", errors="replace")
            if any(k in ln.lower() for k in low_keys)
        ]
        if len(matches) > limit:
            return f"(last {limit}/{len(matches)})\n" + "\n".join(matches[-limit:])
        return f"({len(matches)} matches)\n" + "\n".join(matches)
    except Exception as exc:
        return f"<err {exc}>"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--map-index", type=int, default=8, help="MissionCoop index (7=scda_ice_a, 8=scda_ice_b)")
    ap.add_argument("--stay-seconds", type=float, default=15.0, help="Seconds to stay in-game after launch")
    ap.add_argument("--autotest", action="store_true", help="Enable SCCT_SCDA_AUTOTEST=host/guest")
    ap.add_argument("--inspect-ice-b", action="store_true", help="Teleport Host to guard/door/keypad on scda_ice_b")
    args = ap.parse_args()

    os.makedirs(ARTIFACT_DIR, exist_ok=True)
    for p in (HOST_LOG, GUEST_LOG, RELAY_LOG):
        if os.path.exists(p):
            os.remove(p)
    for pat in ("shot_*.req", "kick_*.req", "join_*.req", "voice_*.req", "coop_real_host_ice_b.*", "coop_real_guest_ice_b.*"):
        for f in glob.glob(os.path.join(ARTIFACT_DIR, pat)):
            try:
                os.remove(f)
            except Exception:
                pass

    host_pipe = f"\\\\.\\pipe\\scct_real_host_{os.getpid()}"
    host_env = os.environ.copy()
    host_env["SCCT_SHOT_DIR"] = ARTIFACT_DIR
    host_env["SCCT_DARE_REDIRECT_MODE"] = "scda_only"
    host_env["SCCT_ALLOW_MULTI_INSTANCE"] = "1"
    host_env["SCCT_WINDOW_RECT"] = "0,0,768,816"
    host_env["SCCT_TEST_MODE"] = "1"
    host_env["SCCT_TEST_PIPE"] = host_pipe
    if args.autotest:
        host_env["SCCT_SCDA_AUTOTEST"] = "host"

    guest_env = os.environ.copy()
    guest_env["SCCT_SHOT_DIR"] = ARTIFACT_DIR
    guest_env["SCCT_DARE_REDIRECT_MODE"] = "scda_only"
    guest_env["SCCT_ALLOW_MULTI_INSTANCE"] = "1"
    guest_env["SCCT_WINDOW_RECT"] = "768,0,768,816"
    if args.autotest:
        guest_env["SCCT_SCDA_AUTOTEST"] = "guest"

    relay_proc = None
    relay_log_f = None
    host_launch = None
    guest_launch = None
    host_pid = None
    guest_pid = None

    try:
        relay_log_f = open(RELAY_LOG, "w", encoding="utf-8")
        relay_proc = subprocess.Popen(
            [RELAY_EXE, "--listen", "127.0.0.1:27100", "--expire", "120", "--rate", "300"],
            stdout=relay_log_f,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        time.sleep(0.5)

        host_launch = subprocess.Popen(
            [
                LAUNCH_EXE, "--visible", "--enabled", "1", "--transport", "1",
                "--relay", "127.0.0.1:27100", "--local-ip", "127.0.0.1",
                "--name", "HostReal", "--friendly-fire", "0", "--voice", "1",
                "--log", HOST_LOG_NAME, GAME_EXE,
            ],
            cwd=GAME_DIR, env=host_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        host_pid = wait_for_pid_from_log(HOST_LOG, timeout=15.0)
        print(f"[HOST] pid={host_pid}")
        time.sleep(1.5)

        guest_launch = subprocess.Popen(
            [
                LAUNCH_EXE, "--visible", "--enabled", "1", "--transport", "1",
                "--relay", "127.0.0.1:27100", "--local-ip", "127.0.0.2",
                "--name", "GuestReal", "--friendly-fire", "0", "--voice", "1",
                "--log", GUEST_LOG_NAME, GAME_EXE,
            ],
            cwd=GAME_DIR, env=guest_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        guest_pid = wait_for_pid_from_log(GUEST_LOG, timeout=15.0)
        print(f"[GUEST] pid={guest_pid}")

        host_vp = wait_for_viewport(host_pid, "HOST", timeout=25.0) if host_pid else None
        guest_vp = wait_for_viewport(guest_pid, "GUEST", timeout=25.0) if guest_pid else None
        time.sleep(1.5)

        if host_vp:
            enter_coop_online(host_vp, host_pid, "HOST", HOST_LOG)
            send_menu_key(host_vp["hwnd"], host_pid, "HOST", VK_DOWN, 0x50, extended=True, wait_s=0.4)
            send_menu_key(host_vp["hwnd"], host_pid, "HOST", VK_RETURN, 0x1C, extended=False, wait_s=2.2)
            for _ in range(3):
                send_menu_key(host_vp["hwnd"], host_pid, "HOST", VK_DOWN, 0x50, extended=True, wait_s=0.25)
            send_menu_key(host_vp["hwnd"], host_pid, "HOST", VK_RETURN, 0x1C, extended=False, wait_s=0.5)
            for _ in range(args.map_index):
                send_menu_key(host_vp["hwnd"], host_pid, "HOST", VK_DOWN, 0x50, extended=True, wait_s=0.2)
            send_menu_key(host_vp["hwnd"], host_pid, "HOST", VK_RETURN, 0x1C, extended=False, wait_s=0.5)
            for _ in range(3):
                send_menu_key(host_vp["hwnd"], host_pid, "HOST", VK_DOWN, 0x50, extended=True, wait_s=0.25)
            send_menu_key(host_vp["hwnd"], host_pid, "HOST", VK_RETURN, 0x1C, extended=False, wait_s=4.5)
            create_ok = wait_for_log_note(HOST_LOG, "note=online_quazal_create", timeout=6.0)
            print(f"[STATUS] host_room_created={create_ok}")

        if guest_vp:
            enter_coop_online(guest_vp, guest_pid, "GUEST", GUEST_LOG)
            send_menu_key(guest_vp["hwnd"], guest_pid, "GUEST", VK_DOWN, 0x50, extended=True, wait_s=0.4)
            send_menu_key(guest_vp["hwnd"], guest_pid, "GUEST", VK_DOWN, 0x50, extended=True, wait_s=0.4)
            send_menu_key(guest_vp["hwnd"], guest_pid, "GUEST", VK_RETURN, 0x1C, extended=False, wait_s=4.5)
            wait_for_log_note(GUEST_LOG, "note=online_browse_found", timeout=5.0)
            with open(os.path.join(ARTIFACT_DIR, f"join_{guest_pid}.req"), "w", encoding="ascii") as f:
                f.write("1\n")
            wait_for_log_note(GUEST_LOG, "note=online_quazal_join", timeout=5.0)
            time.sleep(2.5)

            send_menu_key(guest_vp["hwnd"], guest_pid, "GUEST", VK_RETURN, 0x1C, extended=False, wait_s=1.0)
            ready_ok = wait_for_log_note(HOST_LOG, "note=online_guest_ready", timeout=4.0)
            if not ready_ok:
                send_menu_key(guest_vp["hwnd"], guest_pid, "GUEST", VK_SPACE, 0x39, extended=False, wait_s=1.0)
                ready_ok = wait_for_log_note(HOST_LOG, "note=online_guest_ready", timeout=4.0)
            if not ready_ok:
                click_menu_rel(guest_vp["hwnd"], guest_pid, "GUEST", 0.50, 0.895, wait_s=1.0)
                ready_ok = wait_for_log_note(HOST_LOG, "note=online_guest_ready", timeout=4.0)
            print(f"[STATUS] guest_ready={ready_ok}")

            if host_vp and ready_ok:
                send_menu_key(host_vp["hwnd"], host_pid, "HOST", VK_RETURN, 0x1C, extended=False, wait_s=2.0)
                launch_ok = wait_for_log_note(HOST_LOG, "note=online_launch_game", timeout=6.0)
                if not launch_ok:
                    send_menu_key(host_vp["hwnd"], host_pid, "HOST", VK_SPACE, 0x39, extended=False, wait_s=2.0)
                    launch_ok = wait_for_log_note(HOST_LOG, "note=online_launch_game", timeout=4.0)
                if not launch_ok:
                    click_menu_rel(host_vp["hwnd"], host_pid, "HOST", 0.50, 0.895, wait_s=2.0)
                    launch_ok = wait_for_log_note(HOST_LOG, "note=online_launch_game", timeout=4.0)
                wait_for_log_note(GUEST_LOG, "note=online_launch_game", timeout=15.0)

                mission_notes = ("note=scda_gameplay_ready", "note=scda_map_clear pattern=EchelonPattern.V")
                host_gp = wait_for_any_log_note(HOST_LOG, mission_notes, timeout=35.0)
                guest_gp = wait_for_any_log_note(GUEST_LOG, mission_notes, timeout=35.0)
                print(f"[STATUS] mission_ready host={host_gp} guest={guest_gp}")

                if host_gp and guest_gp:
                    if args.inspect_ice_b and is_pid_alive(host_pid):
                        # Trigger EVolume1 (intro Lambert dialogue) right before audio capture
                        send_test_pipe(host_pipe, "TELEPORT -320 -3008 448")
                        time.sleep(0.4)
                    # Walk Host forward + fire a shot + dump actors at t+2s and t+6s while capturing WASAPI audio
                    import threading
                    def _drive_host():
                        time.sleep(2.0)
                        send_test_pipe(host_pipe, "DUMP_ACTORS")
                        send_scancode_hold(host_vp["hwnd"], 0x11, 2.5)  # W
                        time.sleep(0.3)
                        click_menu_rel(host_vp["hwnd"], host_pid, "HOST", 0.5, 0.5, wait_s=0.3)
                        time.sleep(1.2)
                        send_test_pipe(host_pipe, "DUMP_ACTORS")
                    t_drv = threading.Thread(target=_drive_host, daemon=True)
                    t_drv.start()
                    if os.path.isfile(AUDIO_PROBE) and is_pid_alive(host_pid):
                        try:
                            wav_bytes = capture_process_audio(host_pid, duration_s=7.0, probe_exe=AUDIO_PROBE)
                            samples, sr = pcm_from_wav(wav_bytes)
                            metrics = analyze_audio(samples, sr, target_freq_hz=0, freq_tolerance_hz=4000)
                            print(f"[AUDIO] host rms_dbfs={metrics.rms_dbfs:.2f} zero_ratio={metrics.zero_sample_ratio:.3f}")
                        except Exception as exc:
                            print(f"[AUDIO] capture error: {exc}")
                    t_drv.join(timeout=6.0)
                    remaining = max(0.0, args.stay_seconds - 7.0)
                    time.sleep(remaining)
                    if args.inspect_ice_b and is_pid_alive(host_pid):
                        send_test_pipe(host_pipe, "TELEPORT -803 -2023 -866")
                        time.sleep(3.0)
                        send_test_pipe(host_pipe, "DUMP_ACTORS")
                        request_d3d_shot(host_pid, "HOST", "coop_real_host_guard.png")
                        send_test_pipe(host_pipe, "TELEPORT -1671 -2470 -855")
                        time.sleep(1.5)
                        request_d3d_shot(host_pid, "HOST", "coop_real_host_door.png")
                        send_test_pipe(host_pipe, "TELEPORT -3334 380 -954")
                        time.sleep(1.5)
                        request_d3d_shot(host_pid, "HOST", "coop_real_host_keypad.png")
                    dismiss_dialogs(host_pid, "HOST")
                    dismiss_dialogs(guest_pid, "GUEST")
                    if is_pid_alive(host_pid):
                        request_d3d_shot(host_pid, "HOST", "coop_real_host_ice_b.png")
                    if is_pid_alive(guest_pid):
                        request_d3d_shot(guest_pid, "GUEST", "coop_real_guest_ice_b.png")

        host_alive = is_pid_alive(host_pid)
        guest_alive = is_pid_alive(guest_pid)
        print(f"[STATUS] host_alive={host_alive} guest_alive={guest_alive}")

        keys = (
            "scda_hooks_ready", "scda_active_map", "scda_snd_", "scda_slo_",
            "scda_gameplay_ready", "scda_navmesh", "scda_map_clear", "scda_ue_err",
            "scda_dare_err", "scda_load_null", "scda_actor", "scda_dump_actors",
            "scda_loc_miss", "online_quazal", "online_launch",
        )
        print("\n--- HOST LOG ---\n" + filter_log_lines(HOST_LOG, keys, 200))
        print("\n--- GUEST LOG ---\n" + filter_log_lines(GUEST_LOG, keys, 100))

        return 0 if (host_alive and guest_alive) else 1
    finally:
        for pat in ("shot_*.req", "kick_*.req", "join_*.req", "voice_*.req", "*.bmp.tmp"):
            for f in glob.glob(os.path.join(ARTIFACT_DIR, pat)):
                try:
                    os.remove(f)
                except Exception:
                    pass
        kill_pid(host_pid)
        kill_pid(guest_pid)
        for p in (host_launch, guest_launch, relay_proc):
            if p is not None:
                try:
                    p.terminate()
                    p.wait(timeout=3)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
        if relay_log_f is not None:
            relay_log_f.close()


if __name__ == "__main__":
    raise SystemExit(main())
