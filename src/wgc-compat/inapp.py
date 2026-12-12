#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright 2026 Felix Li, with OpenAI Codex assistance.
"""Authorize monitor or window capture inside one running companion session."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import select
import secrets
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass

from douyin_native import runtime_dir

MODES = ("window", "monitor")


@dataclass
class Share:
    mode: str
    directory: Path
    child: subprocess.Popen
    token: str | None
    index: int | None = None
    frame_deadline: float | None = None
    stopped: bool = False
    handle: int | None = None
    material_seen: bool = False
    missing_since: float | None = None
    ready_at: float | None = None
    ack_seen: bool = False
    wait_reported: bool = False
    kind: str | None = None

    def cancel(self):
        if not self.stopped:
            self.stopped = True
            self.child.terminate()

    def ready(self, runtime):
        if not (self.directory / "frames.sock").is_socket():
            return False
        try:
            kind = (self.directory / "source-kind").read_text(encoding="ascii") if (
                self.token or self.mode == "monitor") else "F"
            if kind not in ("M", "F") or (self.mode == "monitor" and kind != "M"):
                raise ValueError
            width, height = map(int, (self.directory / "source-size").read_text().split())
            limit = 4096
            if not (1 <= width <= limit and 1 <= height <= limit):
                raise ValueError
        except (OSError, ValueError):
            if self.token or self.mode == "monitor":
                if self.frame_deadline is None:
                    self.frame_deadline = time.monotonic() + 12
                elif time.monotonic() >= self.frame_deadline:
                    print("Source delivered no valid frame before the deadline", flush=True)
                    self.cancel()
            return False
        self.kind = kind
        if self.mode == "monitor":
            return True
        answer = self.directory / "ready" if self.token else runtime / "window-ready"
        suffix = f" {kind}" if self.token else ""
        write_atomic(answer, f"{width} {height}{suffix}\n")
        return True

    def observe_ack(self):
        # The relay may also acknowledge a discarded in-flight frame on
        # shutdown. A lease acknowledgement is not proof of presentation.
        if self.stopped or self.ack_seen or self.ready_at is None:
            return
        if not self.token and self.mode != "monitor":
            return
        label = f"{self.mode} {self.token or self.index} type={self.kind}"
        if (self.directory / "first-lease").is_file():
            self.ack_seen = True
            print(f"first relay acknowledgement {label}", flush=True)
        elif not self.wait_reported and time.monotonic() - self.ready_at >= 12:
            self.wait_reported = True
            print(f"no relay acknowledgement after 12s {label}", flush=True)

    def check_material(self, windows):
        if not self.token or self.stopped:
            return
        if self.handle is None:
            try:
                self.handle = int((self.directory / "material").read_text())
            except (OSError, ValueError):
                return
        if self.handle in windows:
            self.material_seen = True
            self.missing_since = None
        elif self.material_seen:
            now = time.monotonic()
            if self.missing_since is None:
                self.missing_since = now
            elif now - self.missing_since > 1.0:
                self.cancel()

    def closed(self, runtime, was_pending):
        if self.token or self.mode == "monitor":
            for name in ("ready", "cancel", "frames.sock", "companion.pid", "deliver",
                         "source-size", "source-kind", "first-lease", "source-title", "material"):
                (self.directory / name).unlink(missing_ok=True)
            write_atomic(self.directory / "closed", "closed\n")
        elif was_pending and self.mode == "window":
            write_atomic(runtime / "window-cancelled", "closed\n")


def start_share(runtime, payload, request, identity, parent, monitor_index=None):
    mode, token = request
    if mode == "monitor":
        index = 0 if monitor_index is None else monitor_index
        root = runtime / "monitor"
        root.mkdir(mode=0o700, exist_ok=True)
        runtime_dir(root)
        directory = root / str(index)
        directory.mkdir(mode=0o700, exist_ok=True)
        directory = runtime_dir(directory)
    else:
        directory = runtime / mode
        if token:
            directory = request_directory(runtime, token)
            # The fresh request directory is reserved by the helper before publishing.
            if directory is None:
                return None
            if (directory / "cancel").exists():
                (directory / "cancel").unlink(missing_ok=True)
                write_atomic(directory / "closed", "closed\n")
                return None
        directory = runtime_dir(directory)
        directory.mkdir(mode=0o700, exist_ok=True)
    for name in ("closed", "deliver", "source-size", "source-kind", "first-lease", "source-title"):
        (directory / name).unlink(missing_ok=True)
    write_atomic(directory / "companion.pid", identity)
    if mode == "window" and not token:
        (runtime / "window-ready").unlink(missing_ok=True)
        (runtime / "window-cancelled").unlink(missing_ok=True)
    command = [
        sys.executable, "-B", str(Path(__file__).with_name("douyin_native.py")),
        mode, str(payload), "--directory", str(directory), "--running-owner",
        "--parent-window", parent,
    ]
    if mode == "monitor" and index is not None:
        command.extend(("--monitor-index", str(index)))
    child = subprocess.Popen(command)
    label = str(index) if mode == "monitor" else (token or "")
    print(f"requested {mode}" + (f" {label}" if label else ""), flush=True)
    return Share(mode, directory, child, token, index if mode == "monitor" else None)


def read_request(value):
    if value in MODES:
        return value, None
    match = re.fullmatch(r"monitor ([0-9]{1,3})", value)
    if match:
        return "monitor", int(match[1])
    match = re.fullmatch(r"window ([1-9][0-9]{0,9})", value)
    if match and 3 <= int(match[1]) < 0x40000000:
        return "window", match[1]
    return None


def request_directory(runtime, token):
    root = runtime / "window"
    directory = root / token
    for path in (root, directory):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return None
        # Wine creates both directories beneath the already private runtime
        # with the Wine process's umask.
        path.chmod(0o700)
    return directory


def display_box(item):
    """Recognize only unrotated, uncropped, non-mirrored companion transforms."""
    t, clip = item.get("transform"), item.get("clip")
    if not isinstance(t, dict) or not isinstance(clip, dict):
        return None
    if (t.get("rotateAngle") != 0 or t.get("flipH") or t.get("flipV") or
            any(clip.get(k) != 0 for k in "xyzw")):
        return None
    size = t.get("size")
    if not isinstance(size, dict):
        return None
    values = [t.get(k) for k in ("translateX", "translateY", "scaleX", "scaleY")]
    values.extend([size.get("x"), size.get("y")])
    if not all(type(n) in (int, float) and -1e6 < n < 1e6 and math.isfinite(n) for n in values):
        return None
    x, y, sx, sy, width, height = values
    if min(sx, sy, width, height) <= 0:
        return None
    return (x, y, sx*width, sy*height)


def substantial_overlap(left, right):
    """Warn only for at least 90% coverage of the smaller rectangle."""
    x,y,w,h = left
    a,b,p,q = right
    dx = max(0, min(x+w, a+p) - max(x, a))
    dy = max(0, min(y+h, b+q) - max(y, b))
    return dx*dy >= 0.9 * min(w*h, p*q)


class MonitorMaterials:
    def __init__(self, path):
        self.path = path
        self.revision = None
        self.known = None
        self.windows = set()
        self.monitors = ()
        self.referenced = set()
        self.duplicates = set()
        self.overlaps = set()
        self.refresh()

    def refresh(self):
        """Only persisted native slots count. A second row can still mean slot zero."""
        if self.path is None:
            return []
        try:
            revision = self.path.stat().st_mtime_ns
            if revision == self.revision:
                return []
            store = json.loads(self.path.read_text())["sourceStore"]
            scenes = store["sceneSource"]
            current = store["currentScene"]
        except (OSError, ValueError, KeyError, TypeError):
            return []

        if not isinstance(scenes, dict) or not isinstance(current, str) or not isinstance(scenes.get(current), dict):
            return []
        windows = set()
        seen = {}
        duplicates = set()
        overlaps = set()
        for scene_id, scene in scenes.items():
            if not isinstance(scene, dict):
                continue
            slots = set()
            for key in ("data", "data2"):
                rows = scene.get(key)
                if not isinstance(rows, dict):
                    continue
                row_slots = set()
                boxes = []
                for item in rows.values():
                    if not isinstance(item, dict) or not isinstance(item.get("payload"), dict):
                        continue
                    payload = item["payload"]
                    if item.get("type") == "monitor":
                        index = payload.get("index")
                        if type(index) is int and 0 <= index <= 999:
                            if scene_id == current and index in row_slots:
                                duplicates.add(index)
                            if scene_id == current:
                                box = display_box(item)
                                if box is not None:
                                    for other, previous in boxes:
                                        if other != index and substantial_overlap(box, previous):
                                            overlaps.update((index, other))
                                    boxes.append((index, box))
                            row_slots.add(index)
                            slots.add(index)
                    if (item.get("type") == "window"
                            and payload.get("windowClass") == "FelixWgcFixtureWindow"
                            and type(payload.get("handle")) is int):
                        windows.add(payload["handle"])
            seen[scene_id] = slots
        # Do not open a chooser just because the app restored a saved scene.
        added = sorted(seen[current] - self.known.get(current, set())) if self.known is not None else []
        self.known = seen
        self.windows = windows
        self.monitors = tuple(sorted(seen[current]))
        self.referenced = set().union(*seen.values())
        for index in sorted(duplicates - self.duplicates):
            print(f"repeated native monitor slot {index}, use a separate Portal source for each screen",
                  flush=True)
        self.duplicates = duplicates
        self.overlaps = overlaps
        self.revision = revision
        return added

    def added(self):
        return bool(self.refresh())


def write_atomic(path, text):
    pending = path.with_suffix(".new")
    pending.write_text(text, encoding="ascii")
    pending.replace(path)


def companion_parent(xid, pid):
    if xid is None:
        return ""
    from Xlib import X, display

    connection = display.Display()
    try:
        window = connection.create_resource_object("window", xid)
        prop = window.get_full_property(connection.intern_atom("_NET_WM_PID"), X.AnyPropertyType)
        if prop is None or int(prop.value[0]) != pid:
            raise ValueError("The Portal parent does not belong to the companion")
        return f"x11:{xid:x}"
    finally:
        connection.close()


def capture_requests(runtime, payload, owner_pid, source_store, xid):
    os.umask(0o077)
    parent = companion_parent(xid, owner_pid)
    owner_start = Path(f"/proc/{owner_pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    owner = os.pidfd_open(owner_pid)
    try:
        poll = select.poll()
        poll.register(owner, select.POLLIN)
        run_requests(runtime_dir(runtime), payload, f"{owner_pid} {owner_start}\n", poll,
                     MonitorMaterials(source_store), parent)
    finally:
        os.close(owner)


def monitor_status(monitors, children, queue):
    rows = []
    for index in sorted(monitors.referenced | set(monitors.monitors)):
        share = children.get(("monitor", index))
        visible = index in monitors.monitors
        if share is None:
            state = "queued" if index in queue else "idle"
        elif share.stopped:
            state = "closing"
        elif share.ready_at is None:
            state = "selecting"
        elif share.ack_seen:
            state = "receiving"
        else:
            state = "waiting"
        rows.append({"index": index, "state": state, "current": visible,
                     "duplicate": index in monitors.duplicates,
                     "overlap": index in getattr(monitors, "overlaps", ())})
    return rows


class MonitorControl:
    """Separate control file so a retry can never consume a window picker request."""
    def __init__(self, runtime):
        self.info = runtime / "displays.json"
        self.action = runtime / "display-command"
        self.rows = None
        self.version = ""

    def refresh(self, monitors, children, queue):
        rows = monitor_status(monitors, children, queue)
        if rows != self.rows:
            self.rows = rows
            self.version = secrets.token_hex(12)
            write_atomic(self.info, json.dumps({"version":self.version,"rows":rows}))
        try:
            raw = self.action.read_text(encoding="ascii")
        except FileNotFoundError:
            return
        except (UnicodeError, OSError):
            raw = ""
        self.action.unlink(missing_ok=True)
        match = re.fullmatch(r"([a-f0-9]{24}) (retry|stop) ([0-9]{1,3})", raw)
        if not match or self.version != match[1]:
            return
        slot = int(match[3])
        row = next((r for r in rows if r["index"] == slot), None)
        if not row:
            return
        if match[2] == "retry":
            if row["current"] and row["state"] == "idle":
                queue.append(slot)
        elif slot in queue:
            queue.remove(slot)
        elif ("monitor", slot) in children:
            children[("monitor", slot)].cancel()


def run_requests(runtime, payload, owner_identity, owner, monitors, parent):
    children = {}
    pending = None
    monitor_queue = []
    control = MonitorControl(runtime)
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    def begin_monitor(index):
        nonlocal pending
        key = ("monitor", index)
        if key in children or pending is not None:
            return
        share = start_share(runtime, payload, ("monitor", None), owner_identity, parent,
                            monitor_index=index)
        if share is not None:
            children[key] = share
            pending = key

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    request = runtime / "request"
    try:
        while not stopping and not owner.poll(0):
            for index in monitors.refresh():
                key = ("monitor", index)
                if key not in children and key != pending and index not in monitor_queue:
                    monitor_queue.append(index)

            # A picker belongs to the visible scene. A live share, like a
            # window source, belongs to its material until its last removal.
            current = set(monitors.monitors)
            if monitors.path is not None:
                monitor_queue[:] = [idx for idx in monitor_queue if idx in current]
                for key, share in tuple(children.items()):
                    keep = current if key == pending else monitors.referenced
                    if share.mode == "monitor" and share.index not in keep:
                        share.cancel()

            for key, share in tuple(children.items()):
                if share.child.poll() is not None:
                    children.pop(key)
                    share.closed(runtime, pending == key)
                    if pending == key:
                        pending = None
                    print(f"closed {share.mode} {share.token or (share.index if share.index is not None else '')} "
                          f"exit={share.child.returncode}", flush=True)
                elif share.token and (share.directory / "cancel").exists():
                    share.cancel()
                elif pending == key and not share.stopped and share.ready(runtime):
                    pending = None
                    share.ready_at = time.monotonic()
                    print(f"first valid source frame {share.mode}" +
                          (f" {share.token}" if share.token else f" {share.index}" if share.index is not None else ""),
                          flush=True)
                else:
                    share.observe_ack()
                    share.check_material(monitors.windows)

            choice = None
            if request.is_file():
                choice = read_request(request.read_text(encoding="ascii").strip())
                request.unlink()

            if choice and choice[0] == "monitor":
                index = choice[1] if isinstance(choice[1], int) else 0
                if ((monitors.path is None or index in current) and
                        ("monitor", index) not in children and index not in monitor_queue):
                    monitor_queue.append(index)
            elif choice:
                key = ("window", choice[1])
                if pending is None and key not in children:
                    share = start_share(runtime, payload, choice, owner_identity, parent)
                    if share is not None:
                        children[key] = share
                        pending = key
                elif pending is not None and choice[1]:
                    # A token must always receive a response, even if another
                    # OS picker is already open.
                    directory = request_directory(runtime, choice[1])
                    if directory is not None:
                        write_atomic(directory / "closed", "busy\n")

            control.refresh(monitors, children, monitor_queue)
            if pending is None and monitor_queue:
                begin_monitor(monitor_queue.pop(0))
            time.sleep(.1)
    finally:
        control.info.unlink(missing_ok=True)
        control.action.unlink(missing_ok=True)
        for share in children.values():
            if share.child.poll() is None:
                share.cancel()
        for key, share in children.items():
            child = share.child
            try:
                child.wait(timeout=6)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            share.closed(runtime, pending == key)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("payload", type=Path)
    parser.add_argument("owner_pid", type=int)
    parser.add_argument("--source-store", type=Path)
    parser.add_argument("--parent-xid", type=lambda value: int(value, 0))
    args = parser.parse_args()
    capture_requests(args.runtime, args.payload, args.owner_pid, args.source_store, args.parent_xid)
