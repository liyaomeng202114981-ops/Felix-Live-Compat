#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright 2026 Felix Li, with OpenAI Codex assistance.
"""Keep the companion's opaque owner and invisible decoration interactive."""

import argparse
import os
import select
import signal
import time

from Xlib import X, Xatom, display, error, protocol


def dialog_position(parent, dialog, workareas):
    """Resolve in X root coordinates. Never clamp a main window to one display."""
    def area(rect, zone):
        x, y, w, h = rect
        a, b, width, height = zone
        return max(0, min(x + w, a + width) - max(x, a)) * max(0, min(y + h, b + height) - max(y, b))

    if not workareas:
        return None
    # After unplugging a monitor recover only completely orphaned dialogs.
    if len(workareas) == 1 and area(dialog, workareas[0]):
        return None
    zone = max(workareas, key=lambda z: area(parent, z))
    if not area(parent, zone) or sum(area(parent, z) == area(parent, zone) for z in workareas) != 1:
        return None
    a, b, width, height = zone
    x, y, w, h = dialog
    if w > width or h > height or area(dialog, zone) == w*h:
        return None
    px, py, pw, ph = parent
    return (min(max(px + (pw - w)//2, a), a + width - w),
            min(max(py + (ph - h)//2, b), b + height - h))


def x_workareas(connection, root):
    # GNOME publishes one usable rectangle per output. _NET_WORKAREA alone
    # describes a desktop-wide bounding box and loses per-monitor panels.
    def cardinals(name):
        atom = connection.intern_atom(name, only_if_exists=True)
        prop = root.get_full_property(atom, Xatom.CARDINAL) if atom else None
        return list(prop.value) if prop is not None else []

    desktop = (cardinals("_NET_CURRENT_DESKTOP") or [0])[0]
    raw = cardinals(f"_GTK_WORKAREAS_D{desktop}")
    signed = lambda n: n - (1 << 32) if n & (1 << 31) else n
    if raw and not len(raw) % 4:
        return [(signed(x), signed(y), w, h) for x, y, w, h in
                zip(raw[::4], raw[1::4], raw[2::4], raw[3::4]) if w and h]
    if not hasattr(root, "xrandr_get_monitors"):
        return []
    return [(m.x, m.y, m.width_in_pixels, m.height_in_pixels)
            for m in root.xrandr_get_monitors(True).monitors]


def complete_bands(rectangles, size):
    """Wine sometimes tiles a single input rectangle into 4px full-width rows."""
    if not size or len(rectangles) < 2:
        return False
    width, height = size
    y = 0
    for r in rectangles:
        if r.x != 0 or r.y != y or r.width != width or r.height <= 0:
            return False
        y += r.height
    return y == height


class SurfaceState:
    def __init__(self, connection, pid, parent_xid):
        self.connection = connection
        self.root = connection.screen().root
        self.pid = pid
        self.parent = connection.create_resource_object("window", parent_xid)
        # Atom IDs live for this X server connection; avoid a synchronous
        # InternAtom round trip on each property read and resize event.
        atoms = {name: connection.intern_atom(name) for name in (
            "_NET_WM_PID", "_NET_WM_WINDOW_OPACITY", "_GTK_FRAME_EXTENTS",
            "_NET_CLIENT_LIST", "_NET_WM_STATE", "_NET_WM_STATE_FULLSCREEN",
            "_NET_WM_WINDOW_TYPE", "_NET_WM_WINDOW_TYPE_DIALOG", "_NET_MOVERESIZE_WINDOW",
            "_NET_WM_STATE_MODAL",
        )}
        self.atom = atoms.__getitem__
        self.window_class = self.parent.get_wm_class()
        if self.owner(self.parent) != pid or not self.window_class:
            raise ValueError("The companion owner could not be verified")
        self.hidden = {}
        self.saved_inputs = {}
        self.placed = set()
        self.workareas = None
        self.last_full = None
        self.watched = set()
        self.clients = {}
        self.root.change_attributes(event_mask=X.PropertyChangeMask | X.SubstructureNotifyMask)
        self.watch(self.parent)
        self.opaque_background = (self.parent.get_geometry().depth == 32
                                  and self.parent.get_wm_transient_for() is None)
        if self.opaque_background:
            # Wine initializes the ARGB background to transparent black. Fill new
            # owner pixels with the companion's dark background until it repaints.
            self.parent.change_attributes(background_pixel=0xff222222)

    def watch(self, window):
        if window.id in self.watched:
            return
        window.change_attributes(event_mask=X.PropertyChangeMask | X.StructureNotifyMask)
        window.shape_select_input(True)
        self.watched.add(window.id)

    def cardinal(self, window, name):
        prop = window.get_full_property(self.atom(name), Xatom.CARDINAL)
        return int(prop.value[0]) if prop is not None and len(prop.value) == 1 else None

    def owner(self, window):
        return self.cardinal(window, "_NET_WM_PID")

    def belongs(self, window):
        return self.owner(window) == self.pid and window.get_wm_class() == self.window_class

    def restore_helper(self, xid):
        previous = self.hidden.pop(xid)
        previous_input = self.saved_inputs.pop(xid, None)
        window = self.connection.create_resource_object("window", xid)
        if not self.belongs(window):
            return
        current = window.get_full_property(self.atom("_NET_WM_WINDOW_OPACITY"), Xatom.CARDINAL)
        if current is not None and list(current.value) == [0]:
            if previous is None:
                window.delete_property(self.atom("_NET_WM_WINDOW_OPACITY"))
            else:
                window.change_property(self.atom("_NET_WM_WINDOW_OPACITY"),
                                       Xatom.CARDINAL, 32, previous)
        if previous_input and not window.shape_get_rectangles(2).rectangles:
            # Never turn an intentionally click-through window into a solid rectangle.
            if previous_input == "full":
                window.shape_mask(0, 2, 0, 0, X.NONE)
            else:
                window.shape_rectangles(0, 2, 0, 0, 0, previous_input)

    def update_owner(self):
        geometry = self.parent.get_geometry()
        rectangles = self.parent.shape_get_rectangles(2).rectangles
        extent = (max((r.x + r.width for r in rectangles), default=0),
                  max((r.y + r.height for r in rectangles), default=0))
        size = (geometry.width, geometry.height)
        if geometry.depth != 32 or geometry.width < 700 or geometry.height < 400:
            self.last_full = None
            return
        old = self.last_full
        tiled = len(rectangles) > 1
        if extent == size:
            # Require a previously observed full mask. Never assume a region
            # with holes is a stale input rectangle, even at the same extent.
            self.last_full = size if (complete_bands(rectangles, size) or (
                len(rectangles) == 1 and not rectangles[0].x and not rectangles[0].y)) else None
            return
        if tiled:
            if not self.opaque_background or not complete_bands(rectangles, old):
                self.last_full = None
                return
            if self.cardinal(self.parent, "_NET_WM_WINDOW_OPACITY") == 0:
                return
            # The newly grown border is not painted yet. Check *inside*
            # the intersection, never outside the already rendered owner.
            width, height = min(old[0], geometry.width), min(old[1], geometry.height)
        elif rectangles and (rectangles[0].x or rectangles[0].y):
            self.last_full = None
            return
        else:
            width, height = size
        points = [(10, 10), (width // 2, 10), (width - 10, 10),
                  (10, height // 2), (width - 10, height // 2),
                  (10, height - 10), (width // 2, height - 10),
                  (width - 10, height - 10)]
        # Reset a stale size only for the verified, opaque companion owner.
        for x, y in points:
            pixel = self.parent.get_image(x, y, 1, 1, X.ZPixmap, 0xffffffff)
            if pixel is None or len(pixel.data) < 4 or pixel.data[3] < 245:
                return
        if tiled:
            # Check again after readback; Wine may install a different mask
            # while we inspect the pixels. Never override a newer shaped mask.
            latest = self.parent.get_geometry()
            if ((latest.width, latest.height) != size or
                    not complete_bands(self.parent.shape_get_rectangles(2).rectangles, old)):
                return
        self.parent.shape_mask(0, 2, 0, 0, X.NONE)
        self.last_full = size
        print(f"Restored companion input {geometry.width}x{geometry.height}", flush=True)

    def decoration_helper(self, window):
        if not self.belongs(window):
            return False
        owner = window.get_wm_transient_for()
        if owner is None or owner.id != self.parent.id:
            return False
        geometry = window.get_geometry()
        if geometry.depth != 32 or geometry.width < 700 or geometry.height < 400:
            return False
        frame = window.get_full_property(self.atom("_GTK_FRAME_EXTENTS"), Xatom.CARDINAL)
        return frame is not None and list(frame.value) == [0, 0, 0, 0]

    def invisible_helper(self, window):
        if not self.decoration_helper(window):
            return False
        geometry = window.get_geometry()
        rectangles = window.shape_get_rectangles(0).rectangles
        return not any(r.x < geometry.width and r.y < geometry.height
                       and r.x + r.width > 0 and r.y + r.height > 0 for r in rectangles)

    def place_dialog(self, window):
        # Called only for a verified same-PID/class client, once per mapping.
        if window.id in self.placed or window.id in self.hidden:
            return
        owner = window.get_wm_transient_for()
        if not owner or owner.id != self.parent.id:
            return
        kind = window.get_full_property(self.atom("_NET_WM_WINDOW_TYPE"), Xatom.ATOM)
        state = window.get_full_property(self.atom("_NET_WM_STATE"), Xatom.ATOM)
        if (kind is None or list(kind.value) != [self.atom("_NET_WM_WINDOW_TYPE_DIALOG")]
                or state is None or self.atom("_NET_WM_STATE_MODAL") not in state.value
                or self.atom("_NET_WM_STATE_FULLSCREEN") in state.value):
            return
        attrs = window.get_attributes()
        if (attrs.override_redirect or attrs.map_state != X.IsViewable or
                self.parent.get_attributes().map_state != X.IsViewable or
                not window.shape_get_rectangles(0).rectangles or not window.shape_get_rectangles(2).rectangles
                or self.cardinal(window, "_NET_WM_WINDOW_OPACITY") == 0):
            return
        def bounds(w):
            g = w.get_geometry()
            pos = self.root.translate_coords(w, 0, 0)
            return pos.x, pos.y, g.width, g.height

        areas = tuple(sorted(x_workareas(self.connection, self.root)))
        parent_bounds = bounds(self.parent)
        if not areas:
            return
        self.workareas = areas
        origin = dialog_position(parent_bounds, bounds(window), areas)
        if origin is not None:
            self.placed.add(window.id)
            x, y = origin
            self.root.send_event(protocol.event.ClientMessage(
                window=window, client_type=self.atom("_NET_MOVERESIZE_WINDOW"),
                data=(32, [0x130a, x & 0xffffffff, y & 0xffffffff, 0, 0])),
                event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)

    def check(self, refresh_clients=True):
        try:
            if not self.belongs(self.parent):
                raise ValueError("Companion window identity changed")
            if self.parent.get_attributes().map_state == X.IsViewable:
                self.update_owner()
        except error.XError:
            # Mapping and geometry can change between querying the owner and
            # reading its pixels. Retry on the next event or fallback tick.
            pass
        active = set()
        if refresh_clients:
            if self.placed:
                try:
                    areas = tuple(sorted(x_workareas(self.connection, self.root)))
                    if areas and areas != self.workareas:
                        self.placed.clear()
                        self.workareas = areas
                except error.XError:
                    pass
            clients = self.root.get_full_property(self.atom("_NET_CLIENT_LIST"), Xatom.WINDOW)
            owned = {}
            for xid in clients.value if clients is not None else ():
                window = self.connection.create_resource_object("window", int(xid))
                try:
                    if self.belongs(window):
                        owned[window.id] = window
                except error.XError:
                    pass
            self.clients = owned
            self.placed.intersection_update(owned)
        for window in self.clients.values():
            try:
                if not self.belongs(window):
                    continue
                self.watch(window)
                if window.id == self.parent.id:
                    continue
                # Keep a verified decoration hidden across transient resize shapes.
                # Wine can briefly give it a full bounding region before repainting.
                if not (self.invisible_helper(window)
                        or (window.id in self.hidden and self.decoration_helper(window))):
                    if refresh_clients:
                        self.place_dialog(window)
                    continue
                active.add(window.id)
                opacity = window.get_full_property(self.atom("_NET_WM_WINDOW_OPACITY"), Xatom.CARDINAL)
                if window.id not in self.hidden:
                    self.hidden[window.id] = list(opacity.value) if opacity is not None else None
                if opacity is None or list(opacity.value) != [0]:
                    window.change_property(self.atom("_NET_WM_WINDOW_OPACITY"), Xatom.CARDINAL, 32, [0])
                mask = window.shape_get_rectangles(2).rectangles
                if mask:
                    g = window.get_geometry()
                    previous = [(r.x,r.y,r.width,r.height) for r in mask]
                    self.saved_inputs[window.id] = ("full" if previous == [(0,0,g.width,g.height)]
                                                    else previous)
                    window.shape_rectangles(0, 2, 0, 0, 0, [])
                state = window.get_full_property(self.atom("_NET_WM_STATE"), Xatom.ATOM)
                fullscreen = self.atom("_NET_WM_STATE_FULLSCREEN")
                if state is not None and fullscreen in state.value:
                    self.root.send_event(protocol.event.ClientMessage(
                        window=window, client_type=self.atom("_NET_WM_STATE"),
                        data=(32, [0, fullscreen, 0, 2, 0])),
                        event_mask=X.SubstructureNotifyMask | X.SubstructureRedirectMask)
            except error.XError:
                continue
        for xid in set(self.hidden) - active:
            try:
                self.restore_helper(xid)
            except error.XError:
                pass
        self.connection.flush()

    def close(self):
        if self.opaque_background:
            try:
                self.parent.change_attributes(background_pixel=0)
            except error.XError:
                pass
        for xid in tuple(self.hidden):
            try:
                self.restore_helper(xid)
            except error.XError:
                pass
        self.connection.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owner_pid", type=int)
    parser.add_argument("parent_xid", type=lambda value: int(value, 0))
    args = parser.parse_args()
    stopped = False

    def stop(*_args):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    owner = os.pidfd_open(args.owner_pid)
    connection = display.Display()
    state = SurfaceState(connection, args.owner_pid, args.parent_xid)
    try:
        state.check()
        fallback = time.monotonic() + 2
        next_check = time.monotonic()
        changed = refresh_clients = False
        while not stopped:
            deadline = min(fallback, next_check) if changed else fallback
            timeout = 0 if connection.pending_events() else max(0, deadline - time.monotonic())
            ready, _, _ = select.select([owner, connection.fileno()], [], [], timeout)
            if owner in ready:
                break
            # Do not starve the 60 Hz maintenance tick during X event storms.
            for _ in range(min(128, connection.pending_events())):
                event = connection.next_event()
                if event.type in (X.DestroyNotify, X.UnmapNotify):
                    state.placed.discard(event.window.id)
                if event.type == X.DestroyNotify:
                    state.watched.discard(event.window.id)
                    state.clients.pop(event.window.id, None)
                    state.hidden.pop(event.window.id, None)
                    state.saved_inputs.pop(event.window.id, None)
                if event.type in (X.CreateNotify, X.MapNotify, X.DestroyNotify):
                    changed = refresh_clients = True
                elif event.type == X.ConfigureNotify:
                    changed |= event.window.id in state.watched
                elif event.type == X.PropertyNotify:
                    if state.placed and event.window.id == state.root.id:
                        try:
                            name = connection.get_atom_name(event.atom)
                            if name.startswith("_GTK_WORKAREAS_D") or name in (
                                    "_NET_CURRENT_DESKTOP", "_NET_WORKAREA"):
                                changed = refresh_clients = True
                        except error.XError:
                            pass
                    refresh_clients |= event.atom == state.atom("_NET_CLIENT_LIST")
                    changed |= event.atom in {
                        state.atom("_NET_CLIENT_LIST"), state.atom("_NET_WM_STATE"),
                        state.atom("_NET_WM_WINDOW_OPACITY"),
                    }
                elif hasattr(event, "shape_kind"):
                    changed = True
            now = time.monotonic()
            expired = now >= fallback
            if expired or (changed and now >= next_check):
                state.check(refresh_clients=refresh_clients or expired)
                # Coalesce resize/property/shape bursts into a 60 Hz maintenance
                # tick instead of synchronous readback for every event.
                next_check = time.monotonic() + 1 / 60
                if expired or refresh_clients:
                    fallback = time.monotonic() + 2
                changed = refresh_clients = False
    finally:
        state.close()
        connection.close()
        os.close(owner)


if __name__ == "__main__":
    main()
