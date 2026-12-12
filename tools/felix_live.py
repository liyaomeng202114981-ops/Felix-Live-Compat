#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright 2026 Felix Li, with OpenAI Codex assistance.
"""Install and run the official Windows client in a new Felix compatibility prefix."""

import argparse
import hashlib
import json
import tempfile
from contextlib import suppress
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import time

from assets import obtain
from desktop import application_id, desktop_path, instance_key, register_desktop
from preflight import check_dependencies
from wine_runtime import install_wine_modules


KIT = Path(__file__).resolve().parents[1]
COMPATIBILITY = KIT / "compatibility.json"
VERSION_DIR = re.compile(r"^\d+(?:\.\d+){2,}$")
SOURCE = KIT / "src/wgc-compat"
sys.path.insert(0, str(SOURCE))
from install_trial import stage_capture

RUNNER_NAME = "felix-proton-uu-test-0.1.0-test.1"
MARKER = ".felix-live-compat"
WINDOW_CLASS = "直播伴侣.exe".encode()
LAUNCHER = "直播伴侣 Launcher.exe"
DISPLAY_ENV = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR",
               "XDG_SESSION_TYPE", "DBUS_SESSION_BUS_ADDRESS", "XDG_CURRENT_DESKTOP",
               "PIPEWIRE_RUNTIME_DIR", "PIPEWIRE_REMOTE", "DESKTOP_STARTUP_ID",
               "WINE_X11_INVISIBLE_DECORATION", "WINE_X11_NO_SYNC_REQUEST",
               "FELIX_NO_GRAB", "FELIX_NATIVE_RESIZE", "FELIX_WINE_WAYLAND")
PREFIX_ENV = {"WINEDEBUG": "-all", "PROTON_LOG": "0", "PROTON_NVIDIA_NVENC": "1",
              "PROTON_FORCE_NVAPI": "1"}
# Renderer backends for the official client. ``default`` is the shipped, fully
# validated pair; ``vulkan`` drives the UI through ANGLE's Vulkan backend and
# cuts the resize content-latency roughly in half in the local black-box
# benchmark, but the sharing/recording/audio/broadcast paths have not been
# re-validated with it, so it stays opt-in (see docs/UI_RESIZE_ASSESSMENT.md).
UI_RENDERERS = {
    "default": (),
    "vulkan": ("--use-angle=vulkan",),
    "sw": ("--disable-gpu", "--disable-gpu-compositing"),
}


def wine_command(root, *args):
    wayland = ["--wayland"] if os.environ.get("FELIX_WINE_WAYLAND") == "1" else []
    return [root / "shorin-proton-wrapper", *wayland, "--prefix", root / "prefix",
            "--runner", root / "runner/proton", *args]


def find_launcher(root):
    drive = root / "prefix/pfx/drive_c"
    for directory in ("Program Files (x86)", "Program Files"):
        app = drive / directory / "webcast_mate" / LAUNCHER
        if app.is_file():
            return app
    raise FileNotFoundError("Official launcher missing from the default installation path")


def installed_app_version(root):
    """Return the newest installed webcast_mate version directory."""
    drive = root / "prefix/pfx/drive_c"
    versions = []
    for directory in ("Program Files (x86)", "Program Files"):
        base = drive / directory / "webcast_mate"
        if not base.is_dir():
            continue
        for entry in base.iterdir():
            if (entry.is_dir() and VERSION_DIR.fullmatch(entry.name)
                    and (entry / "直播伴侣.exe").is_file()):
                versions.append(entry.name)
    if not versions:
        return None
    return max(versions, key=lambda value: tuple(int(part) for part in value.split(".")))


def compatibility_status(root):
    """Read the tested-version manifest; unknown versions still use generic detection."""
    version = installed_app_version(root)
    try:
        data = json.loads(COMPATIBILITY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return version, "manifest-missing"
    for item in data.get("versions", []):
        if item.get("version") == version:
            return version, item.get("status", "tested")
    return version, "unverified"


def write_picker_labels(runtime):
    """Let a new client UI wording be handled without rebuilding the helper."""
    try:
        data = json.loads(COMPATIBILITY.read_text(encoding="utf-8"))
        labels = data.get("helper_anchors", {}).get("picker_labels", [])
        labels = [label for label in labels if isinstance(label, str) and label.strip()]
        if labels:
            (runtime / "picker-labels").write_text("\n".join(labels) + "\n", encoding="utf-8")
    except (OSError, ValueError):
        pass


def install(root, installer, assets, interactive):
    if not installer.is_file() or installer.suffix.lower() != ".exe":
        raise ValueError("Supply the official Windows .exe installer")
    if installer.is_relative_to(root):
        raise ValueError("Keep the official installer outside the new installation directory")
    check_dependencies()
    if os.path.lexists(desktop_path(root)):
        raise FileExistsError(f"Desktop entry already exists: {desktop_path(root)}")
    built = KIT / "payload"
    subprocess.run(["sha256sum", "--strict", "--check", "SHA256SUMS"], cwd=built, check=True)
    root.mkdir(mode=0o700, parents=True)
    with obtain("runner", assets) as archive:
        subprocess.run(["tar", "--zstd", "-xf", archive, "--no-same-owner", "-C", root], check=True)
    (root / RUNNER_NAME).rename(root / "runner")
    install_wine_modules(built, root / "runner")
    with obtain("wrapper", assets) as wrapper:
        target = root / "shorin-proton-wrapper"
        shutil.copyfile(wrapper, target)
        target.chmod(0o700)
    payload = root / "payload"
    shutil.copytree(built, payload)
    shutil.copy2(payload / "window-stream", payload / "window-stream-interactive")
    env = os.environ | PREFIX_ENV | {"WINEDLLOVERRIDES": "winemenubuilder.exe=d"}
    subprocess.run(wine_command(root, "--init"), env=env, check=True)
    arguments = () if interactive else ("/S",)
    subprocess.run(wine_command(root, installer, *arguments), env=env, check=True)
    launcher = find_launcher(root)
    stage_capture(payload, root / "prefix", root / "runner", root / "shorin-proton-wrapper",
                  wine_env=env)
    for name in ("tools", "src"):
        shutil.copytree(KIT / name, root / "launcher" / name,
                        ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(KIT / "assets.json", root / "launcher/assets.json")
    if COMPATIBILITY.is_file():
        shutil.copy2(COMPATIBILITY, root / "launcher/compatibility.json")
    (root / MARKER).write_text("1\n", encoding="ascii")
    print(f"Ready: {root}")
    print(f"Desktop entry: {register_desktop(root, launcher)}")


def patch(root, assets):
    """Re-apply the compatibility payload onto an existing Felix-Proton install.

    Intended for users who already installed this kit once (patched runner,
    prefix with the official client). It keeps the runner, the prefix and the
    installed client, and only refreshes the kit-managed files.
    """
    if not root.is_dir():
        raise FileNotFoundError(f"Installation directory is missing: {root}")
    from desktop import verify_standalone_entry
    verify_standalone_entry(root)
    status = subprocess.check_output(["systemctl", "--user", "show", service_name(root),
                                      "-p", "ActiveState", "--value"], text=True, timeout=5)
    if status.strip() != "inactive":
        raise ValueError("Stop the selected companion instance before updating")
    runner = root / "runner"
    prefix = root / "prefix"
    wrapper = root / "shorin-proton-wrapper"
    if not (runner / "proton").is_file():
        raise FileNotFoundError(
            "Missing patched runner at runner/proton. Patch mode only works on an existing "
            "Felix-Proton installation; a stock Wine cannot be patched in place. Run "
            "`install` once to create a supported installation.")
    if not (prefix / "pfx/drive_c").is_dir():
        raise FileNotFoundError("Missing existing Wine prefix at prefix/pfx")
    launcher = find_launcher(root)
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        raise ValueError("Run patch inside a desktop session (DISPLAY/WAYLAND_DISPLAY is unset)")
    check_dependencies()
    built = KIT / "payload"
    subprocess.run(["sha256sum", "--strict", "--check", "SHA256SUMS"], cwd=built, check=True)
    if not wrapper.is_file():
        if assets is None:
            raise FileNotFoundError(
                "Missing shorin-proton-wrapper; pass --assets pointing at a local asset directory")
        with obtain("wrapper", assets) as source:
            shutil.copyfile(source, wrapper)
        wrapper.chmod(0o700)
    install_wine_modules(built, runner)
    payload = root / "payload"
    if payload.exists():
        shutil.rmtree(payload)
    shutil.copytree(built, payload)
    shutil.copy2(payload / "window-stream", payload / "window-stream-interactive")
    env = os.environ | PREFIX_ENV | {"WINEDLLOVERRIDES": "winemenubuilder.exe=d"}
    stage_capture(payload, prefix, runner, wrapper, wine_env=env)
    for name in ("tools", "src"):
        target = root / "launcher" / name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(KIT / name, target,
                        ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(KIT / "assets.json", root / "launcher/assets.json")
    if COMPATIBILITY.is_file():
        shutil.copy2(COMPATIBILITY, root / "launcher/compatibility.json")
    (root / MARKER).write_text("1\n", encoding="ascii")
    print(f"Patched: {root} (kept the existing runner, prefix and installed client)")
    print(f"Desktop entry: {register_desktop(root, launcher, upgrade=True)}")


def service_name(root):
    return f"felix-live-compat-{instance_key(root)}"


def activate_instance(root):
    """A repeated launch may target a login, normal, modal, or minimized window."""
    from Xlib import X, Xatom, display, error, protocol
    connection = display.Display()
    try:
        atom = connection.intern_atom
        desktop = connection.screen().root
        clients = desktop.get_full_property(atom("_NET_CLIENT_LIST_STACKING"), Xatom.WINDOW)
        if not clients:
            return False
        group = subprocess.check_output(["systemctl", "--user", "show", service_name(root),
                                         "-p", "ControlGroup", "--value"], text=True, timeout=2).strip()
        if not group.startswith("/") or not group.endswith("/" + service_name(root) + ".service"):
            return False
        pids = (Path("/sys/fs/cgroup") / group[1:] / "cgroup.procs").read_text().split()
        for xid in reversed(clients.value):
            w = connection.create_resource_object("window", int(xid))
            try:
                data = w.get_full_property(Xatom.WM_CLASS, Xatom.STRING)
                pid = w.get_full_property(atom("_NET_WM_PID"), Xatom.CARDINAL)
                if (not data or data.value.split(b"\0")[:2] != [application_id(root).encode(), WINDOW_CLASS]
                        or not pid or str(pid.value[0]) not in pids):
                    continue
                flags = w.get_full_property(atom("_NET_WM_STATE"), Xatom.ATOM)
                flags = set(flags.value) if flags else set()
                if atom("_NET_WM_STATE_SKIP_TASKBAR") in flags and atom("_NET_WM_STATE_MODAL") not in flags:
                    continue
                desktop.send_event(protocol.event.ClientMessage(window=w, client_type=atom("_NET_ACTIVE_WINDOW"),
                    data=(32, [2, X.CurrentTime, 0, 0, 0])),
                    event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
                connection.flush()
                return True
            except error.BadWindow:
                continue
        return False
    finally:
        connection.close()


def launch(root, direct, renderer="default", ui_resize=True):
    if renderer not in UI_RENDERERS:
        raise ValueError(f"Unsupported UI renderer: {renderer}")
    unit = service_name(root)
    if subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit]).returncode == 0:
        with suppress(OSError, subprocess.SubprocessError):
            if activate_instance(root):
                return
        print(f"Already running: {unit}")
        return
    env = [f"--setenv={name}={os.environ[name]}" for name in DISPLAY_ENV if name in os.environ]
    flags = ["--direct"] if direct else []
    subprocess.run(["systemd-run", "--user", "--collect", "--service-type=exec", f"--unit={unit}",
                    f"--property=RuntimeDirectory={unit}", "--property=RuntimeDirectoryMode=0700",
                    "--property=KillMode=control-group", "--property=TimeoutStopSec=5s",
                    *env, "--", sys.executable, "-B", str(Path(__file__).resolve()),
                    "run-session", "--root", root, *flags,
                    f"--ui-renderer={renderer}",
                    "--ui-resize" if ui_resize else "--no-ui-resize"], check=True)


def main_window(connection, pids):
    from Xlib import X, error

    atom = connection.intern_atom
    windows = connection.screen().root.get_full_property(atom("_NET_CLIENT_LIST_STACKING"),
                                                         X.AnyPropertyType)
    if windows is None:
        return None
    for xid in reversed(windows.value):
        window = connection.create_resource_object("window", int(xid))
        try:
            own = window.get_full_property(atom("_NET_WM_PID"), X.AnyPropertyType)
            if not own or str(own.value[0]) not in pids:
                continue
            raw = window.get_full_property(atom("WM_CLASS"), X.AnyPropertyType)
            if raw is None or WINDOW_CLASS not in raw.value.split(b"\0"):
                continue
            if window.get_wm_transient_for() is not None:
                continue
            title = window.get_full_property(atom("_NET_WM_NAME"), X.AnyPropertyType)
            if title is not None and "登录".encode() in title.value:
                continue
            state = window.get_full_property(atom("_NET_WM_STATE"), X.AnyPropertyType)
            if state is not None and atom("_NET_WM_STATE_SKIP_TASKBAR") in state.value:
                continue
            if window.get_attributes().map_state == X.IsViewable:
                return int(xid), int(own.value[0])
        except error.BadWindow:
            continue
    return None


def companion_process(pids):
    """Find the long-lived companion main process without an X11 window.

    Under winewayland the client surface is a native Wayland window and does
    not appear in the X11 client list, so the owner is matched from the host
    process table: the Electron main process runs ``直播伴侣.exe`` with no
    ``--type=`` renderer/gpu/utility switch.
    """
    for pid in pids:
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        cmd = raw.decode("utf-8", "replace")
        if "直播伴侣.exe" not in cmd:
            continue
        if "--type=" in cmd or "Launcher" in cmd:
            continue
        return int(pid)
    return None


def companion_dpi(root):
    """Do not guess guest UI scaling from the largest host monitor scale."""
    try:
        from ui_present import verified_build
        if not verified_build(root):
            return None
        values = set()
        for hive, suffix in (("user", "Software/Wine/Fonts"),
                             ("system", "System/ControlSet001/Hardware Profiles/Current/Software/Fonts")):
            active = False
            with (root / "prefix/pfx" / (hive + ".reg")).open(errors="replace") as rows:
                for row in rows:
                    if row.startswith("["):
                        active = row[1:].partition("]")[0].replace(chr(92)*2, "/") == suffix
                    elif active and row.startswith('"LogPixels"=dword:'):
                        values.add(int(row.partition(":")[2], 16))
                        break
        if len(values) == 1 and values.issubset({96,120,144,168,192}):
            return values.pop()
    except (OSError, ValueError):
        pass
    return None


def start_helpers(root, runtime, payload, xid, pid, dpi=96):
    source_store = (root / "prefix/pfx/drive_c/users/steamuser/AppData/Roaming/"
                    "webcast_mate/WBStore/sourceStore.json")
    broker = [sys.executable, "-B", SOURCE / "inapp.py", runtime, payload,
              str(pid), "--source-store", source_store]
    if xid is not None:
        broker.append("--parent-xid")
        broker.append(hex(xid))
    actions = wine_command(root, payload / "inapp_actions.exe",
                           "Z:" + str(runtime).replace("/", "\\"))
    children = []
    try:
        children.append(subprocess.Popen(
            broker,
            env=os.environ | {"FELIX_WGC_DYNAMIC_TITLE": "1"}))
        actions_env = os.environ | PREFIX_ENV | {
            "PRESSURE_VESSEL_FILESYSTEMS_RW": str(runtime),
        }
        children.append(subprocess.Popen(actions, env=actions_env))
        if xid is not None:
            if dpi:
                presenter = [sys.executable, "-B", SOURCE / "popup_first_paint.py",
                             str(pid), hex(xid)]
                children.append(subprocess.Popen(
                    presenter, env=os.environ | {"FELIX_GUEST_DPI": str(dpi)}))
            children.append(subprocess.Popen([
                sys.executable, "-B", SOURCE / "window_surface_state.py", str(pid), hex(xid),
            ]))
    except OSError:
        stop_helpers(children)
        raise
    return children


def start_ui_resize(root, runtime, xid, pid, log=None, *, dpi=96):
    """Run the optional drag-time resize helper inside the session's runtime dir."""
    log = log or runtime / "ui-resize.log"
    env = os.environ.copy()
    env["FELIX_GUEST_DPI"] = str(dpi)
    env["FELIX_LIVE_FRAMES"] = "0"
    # Shell-side full-window/edge previews were rejected by the user:
    # stretching an old frame is not a DWM-equivalent live resize.
    # Keep the helper only for grips + resize pacing, without any overlay.
    env["FELIX_DWM_PREVIEW"] = "0"
    env["FELIX_DWM_DBUS"] = os.environ.get("FELIX_DWM_DBUS", "/org/felix/LiveResize4")
    env["FELIX_NATIVE_RESIZE"] = "0"
    env["FELIX_NO_GRAB"] = "0"
    env["FELIX_DAMAGE_NUDGE"] = "0"
    return subprocess.Popen([
        sys.executable, "-B", KIT / "tools/ui_resize_preview.py", "--paced-only", "--full",
        "--target-xid", hex(xid), "--target-pid", str(pid),
        "--root", str(root), "--log", str(log),
        "--lock", str(runtime / "ui-resize.lock"), "--idle-timeout", "0",
    ], env=env)


def stop_helpers(children):
    for child in children:
        if child.poll() is None:
            child.terminate()
    for child in children:
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def run_session(root, direct, renderer="default", ui_resize=True):
    if renderer not in UI_RENDERERS:
        raise ValueError(f"Unsupported UI renderer: {renderer}")
    from Xlib import display
    from douyin_native import app_environment

    unit = service_name(root)
    runtime = Path(os.environ["RUNTIME_DIRECTORY"])
    if runtime != Path(os.environ["XDG_RUNTIME_DIR"]) / unit:
        raise ValueError("Start the session through the launch command")
    write_picker_labels(runtime)
    groups = Path("/proc/self/cgroup").read_text().splitlines()
    unified = next((item[3:] for item in groups if item.startswith("0::")), None)
    if unified is None:
        raise RuntimeError("A cgroup v2 user session is required")
    membership = Path("/sys/fs/cgroup") / unified.lstrip("/") / "cgroup.procs"
    payload = root / "payload"
    app_version, compat_status = compatibility_status(root)
    env = os.environ | PREFIX_ENV | app_environment("in-app", payload, runtime)
    env.pop("FELIX_UI_RESIZE_HINT", None)
    if (ui_resize and renderer == "default" and os.environ.get("FELIX_WINE_WAYLAND") != "1"
            and companion_dpi(root)):
        from ui_present import enable_resize_present
        enable_resize_present(root, runtime, env)
    env.update(FELIX_APP_VERSION=app_version or "", FELIX_COMPAT_STATUS=compat_status,
               DXVK_LOG_LEVEL="debug" if os.environ.get("FELIX_DXVK_LOG") == "1" else "none",
               WINEDLLOVERRIDES="d3d11=n;graphicscapture=n;winemenubuilder.exe=d",
               WINE_LAYERED_OVERLAY_ALPHA="1", WINE_X11_NATIVE_MAXIMIZED_MOVE="1",
               WINE_X11_NO_FULLSCREEN_LAYERED_HELPER="1",
               WINE_X11_NO_FULLSCREEN_HELPER_CLASS="Chrome_WidgetWin_1",
               WINE_X11_INVISIBLE_DECORATION=os.environ.get("WINE_X11_INVISIBLE_DECORATION", "1"),
               WINE_X11_WM_INSTANCE=application_id(root),
               WINE_X11_WM_INSTANCE_EXE=WINDOW_CLASS.decode())
    if os.environ.get("FELIX_DXVK_LOG") == "1":
        env["DXVK_LOG_PATH"] = str(root / "dxvk-log")
    arguments = ["--force-renderer-accessibility=complete", *UI_RENDERERS[renderer]]
    if direct:
        for name in ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy", "no_proxy"):
            env.pop(name, None)
            env.pop(name.upper(), None)
        arguments.append("--no-proxy-server")
    launcher = find_launcher(root)
    env.pop("WINE_FELIX_TRAY_OWNER", None)
    # XWayland also has a Wayland desktop. Do not bind before the X11 window
    # exists unless the user explicitly opted in to Wine's native backend.
    wayland = os.environ.get("FELIX_WINE_WAYLAND") == "1"
    # Live Companion still runs Wine's X11 driver under a Wayland session.
    # Keep an X connection so the resize grips can attach to that XWayland
    # window instead of being skipped solely because the session is Wayland.
    try:
        connection = display.Display()
    except Exception:
        connection = None
    children = []
    tray = None
    owner = None
    candidate = None
    appeared = 0.0
    stopping = False
    xid = None
    pid = None
    deadline = time.monotonic() + 600

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        try:
            tray = subprocess.Popen([sys.executable, "-B", KIT / "tools/tray.py", unit + ".service"])
            ready = runtime / "tray-bus"
            tray_deadline = time.monotonic() + 1
            while not stopping and tray.poll() is None and time.monotonic() < tray_deadline:
                if ready.is_file():
                    name = ready.read_text(encoding="ascii").strip()
                    if re.fullmatch(r":1\.[0-9]+", name):
                        env["WINE_FELIX_TRAY_OWNER"] = name
                    break
                time.sleep(.025)
        except OSError as exc:
            print(f"Tray could not start: {exc}", file=sys.stderr, flush=True)
        if stopping:
            return
        subprocess.Popen(wine_command(root, launcher, *arguments), cwd=launcher.parent, env=env)
        while not stopping:
            if owner is None:
                pids = set(membership.read_text().split())
                found = main_window(connection, pids) if connection is not None else None
                if found is not None:
                    xid, pid = found
                elif wayland:
                    found_pid = companion_process(pids)
                    if found_pid is not None:
                        pid = found_pid
                window = (xid, pid) if xid is not None or pid is not None else None
                now = time.monotonic()
                if window != candidate:
                    candidate = window
                    appeared = now
                if window is not None and now - appeared >= 1.2:
                    xid, pid = window
                    with suppress(ProcessLookupError):
                        owner = os.pidfd_open(pid)
                    if owner is not None:
                        dpi = companion_dpi(root)
                        # Retain the old grips for builds already supported by this
                        # launcher. Size hints and the presentation layer stay gated.
                        if dpi is None and app_version in ("13.5.2.589646525", "13.5.3.594779824"):
                            dpi = 96
                        if dpi is None:
                            print("Unrecognized client UI or guest DPI; leaving controls to the application", flush=True)
                        children = start_helpers(root, runtime, payload, xid, pid, dpi)
                        if ui_resize and xid is not None and dpi:
                            children.append(start_ui_resize(root, runtime, xid, pid, dpi=dpi))
                        print(f"Companion ready: pid={pid} app={app_version or 'unknown'} "
                              f"compat={compat_status}"
                              + (f" xid={xid:#x}" if xid is not None else " (wayland)"),
                              flush=True)
                elif now >= deadline:
                    raise RuntimeError("Timed out waiting for the official client window")
                else:
                    time.sleep(.2)
            elif select.select([owner], [], [], .5)[0]:
                return
            elif ui_resize and xid is None and connection is not None:
                pids = set(membership.read_text().split())
                found = main_window(connection, pids)
                if found is not None:
                    xid, pid = found
                    if dpi:
                        children.append(start_ui_resize(root, runtime, xid, pid, dpi=dpi))
                        print(f"ui-resize helper attached: xid={xid:#x}", flush=True)
            elif any(child.poll() is not None for child in children):
                raise RuntimeError("A compatibility helper stopped while the client was running")
    finally:
        stop_helpers(([tray] if tray is not None else []) + children)
        if owner is not None:
            os.close(owner)
        if connection is not None:
            connection.close()


def display_control(runtime, operation, slot=None):
    from douyin_native import runtime_dir
    runtime = runtime_dir(runtime)
    state = runtime / "displays.json"
    if not state.is_file():
        raise ValueError("请先启动直播伴侣并进入主界面。")
    snapshot = json.loads(state.read_text())
    rows = snapshot["rows"]
    if operation == "list":
        print(json.dumps(rows))
        return
    if operation == "dialog":
        status = {"idle":"未共享", "queued":"等待选择", "selecting":"等待授权",
                  "receiving":"已收到应答", "waiting":"等待取帧", "closing":"正在关闭"}
        choices = []
        for row in rows:
            if row["state"] == "closing":
                continue
            idx = row["index"]
            action = "retry" if row["state"] == "idle" else "stop"
            if action == "retry" and not row["current"]:
                continue
            title = "授权或重试" if action == "retry" else "停止共享"
            label = status[row["state"]] + (" · 其他场景" if not row["current"] else "")
            if row["duplicate"]:
                label += " · 素材编号重复"
            if row.get("overlap"):
                label += " · 素材位置大幅重叠"
            choices.extend([f"{action} {idx}", f"显示器 {idx+1}", label, title])
        if not choices:
            raise ValueError("请先在当前场景添加全屏素材。")
        pick = subprocess.run(["zenity", "--list", "--title=管理显示器共享",
            "--width=560", "--height=340", "--text=选择要操作的素材。每块屏幕单独授权，停止后保留素材位置。",
            "--column=动作", "--column=素材", "--column=状态", "--column=操作",
            "--hide-column=1", "--print-column=1", *choices], text=True, stdout=subprocess.PIPE)
        if pick.returncode or pick.stdout.strip() not in choices[::4]:
            return
        operation, number = pick.stdout.strip().split()
        slot = int(number)
    row = next((r for r in rows if r["index"] == slot), None)
    if (not row or (operation == "retry" and (row["state"] != "idle" or not row["current"]))
            or (operation == "stop" and row["state"] in ("idle","closing"))):
        raise ValueError("该素材不在可操作状态，请重新打开共享管理。")
    if json.loads(state.read_text()) != snapshot:
        raise ValueError("共享状态已更新，请重新选择。")
    with tempfile.NamedTemporaryFile(dir=runtime, mode="w", delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(f"{snapshot['version']} {operation} {slot}")
            f.flush()
            os.link(temp, runtime / "display-command")
        finally:
            temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("preflight")
    control = commands.add_parser("displays")
    control.add_argument("--root", type=lambda s: Path(s).expanduser().resolve(), required=True)
    control.add_argument("operation", choices=("list","retry","stop","dialog"))
    control.add_argument("--slot", type=int)
    for name in ("install", "patch", "launch", "stop", "run-session"):
        command = commands.add_parser(name)
        command.add_argument("--root", type=lambda path: Path(path).expanduser().resolve(), required=True)
        if name == "patch":
            command.add_argument("--assets", type=lambda path: Path(path).expanduser().resolve())
        if name == "install":
            command.add_argument("--installer", type=lambda path: Path(path).expanduser().resolve(),
                                 required=True)
            command.add_argument("--assets", type=lambda path: Path(path).expanduser().resolve())
            command.add_argument("--interactive", action="store_true")
        elif name in ("launch", "run-session"):
            command.add_argument("--direct", action="store_true")
            command.add_argument("--ui-renderer", choices=tuple(UI_RENDERERS),
                                 default="default",
                                 help="client UI renderer profile (default: %(default)s)")
            resize = command.add_mutually_exclusive_group()
            resize.add_argument("--ui-resize", dest="ui_resize", action="store_true", default=True,
                                help="run the drag-time resize helper (default)")
            resize.add_argument("--no-ui-resize", dest="ui_resize", action="store_false",
                                help="disable the drag-time resize helper")
    args = parser.parse_args()
    try:
        if args.command == "preflight":
            check_dependencies()
        elif args.command == "displays":
            directory = Path(os.environ["XDG_RUNTIME_DIR"]) / service_name(args.root)
            try:
                display_control(directory, args.operation, args.slot)
            except (ValueError, OSError, RuntimeError) as exc:
                if args.operation == "dialog" and shutil.which("zenity"):
                    subprocess.run(["zenity", "--info", "--no-markup", "--text", str(exc)])
                else:
                    raise
        elif args.command == "install":
            install(args.root, args.installer, args.assets, args.interactive)
        elif args.command == "patch":
            patch(args.root, args.assets)
        else:
            (args.root / MARKER).read_text()
            if args.command == "stop":
                subprocess.run(["systemctl", "--user", "stop", service_name(args.root)], check=True)
            elif args.command == "launch":
                launch(args.root, args.direct, args.ui_renderer, args.ui_resize)
            else:
                run_session(args.root, args.direct, args.ui_renderer, args.ui_resize)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
