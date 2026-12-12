#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
# Copyright 2026 Felix Li, with OpenAI Codex assistance.
"""Paced live resize with a short-lived valid-frame preview overlay."""
import argparse
from ui_present import resize_supported, publish_size
import os
from pathlib import Path
import select
import subprocess
import sys
import time
from types import SimpleNamespace
from Xlib import X, Xatom, error
from Xlib.ext import shape


import ui_resize_grips as base
try:
    from ui_resize_frame_cache import FrameCache
except ImportError:
    FrameCache = None
LIVE_FRAMES = os.environ.get('FELIX_LIVE_FRAMES') == '1'
DWM_PREVIEW = os.environ.get('FELIX_DWM_PREVIEW') == '1'
DWM_DBUS_PATH = os.environ.get('FELIX_DWM_DBUS', '/org/felix/LiveResize4')


def live_resize_enabled(args):
    """Fail closed outside the verified client and its target pair."""
    if not args.target_xid or not args.target_pid or not args.full:
        return False
    return resize_supported(args.root)


def resize_rect(rect, origin, point, direction):
    """Pure geometry: opposite edges stay fixed at the original rectangle."""
    x, y, w, h = rect
    dx, dy = point[0]-origin[0], point[1]-origin[1]
    if direction in (0, 6, 7):
        new_w = max(200, w-dx)
        x, w = x+w-new_w, new_w
    if direction in (2, 3, 4):
        w = max(200, w+dx)
    if direction in (0, 1, 2):
        new_h = max(200, h-dy)
        y, h = y+h-new_h, new_h
    if direction in (4, 5, 6):
        h = max(200, h+dy)
    return x, y, w, h


class LiveGrips(base.Grips):
    INTERVAL = 1/60
    FRAME_TIMEOUT = .500
    # 0 = 每个 tick 都发。不能写成 1/60：与 INTERVAL=1/60 相等时，
    # 下一次 tick 常因浮点抖动差一点点不满足，实际退化成 30Hz。
    INTERVAL_REQUEST = 0.0
    FINAL_TIMEOUT = .900
    # Verified XWayland clients. Keep pointer sampling at 60 Hz.
    REGRAB_DELAY = .045
    CONFIGURE_INTERVAL = .096

    def __init__(self, args):
        self.drag = self.cache = self.preview = None
        self.dwm_pid = None
        self.background = 0
        self.pointer_owned = self.escape_registered = False
        self.next_tick = 0.0
        self.live_resize = live_resize_enabled(args)
        super().__init__(args)
        self.escape_key = self.d.keysym_to_keycode(0xff1b)

    def _geometry(self):
        g = self.parent.get_geometry()
        # Xlib translates from the destination back into this window here;
        # root->parent is the absolute origin (parent->root gives a negative
        # border offset).  Keep the absolute origin so a resize never turns
        # into an accidental move.
        p = self.root.translate_coords(self.parent, 0, 0)
        return p.x, p.y, g.width, g.height

    def _foreground(self):
        active = self.prop(self.root, '_NET_ACTIVE_WINDOW', Xatom.WINDOW)
        return bool(self.parent and active is not None and len(active)
                    and int(active[0]) == self.parent.id
                    and self.parent.get_attributes().map_state == X.IsViewable)

    def _ancestor(self):
        window = self.parent
        for _ in range(16):
            tree = window.query_tree()
            if tree.parent.id == self.root.id:
                return window
            window = tree.parent
        raise RuntimeError('Cannot identify root sibling for preview')

    def _overlapping_window_above(self, rect):
        """Do not cover an already-visible popup or unrelated window."""
        ancestor = self._ancestor()
        siblings = self.root.query_tree().children
        index = next(i for i, w in enumerate(siblings) if w.id == ancestor.id)
        x, y, width, height = rect
        for window in siblings[index+1:]:
            try:
                attrs = window.get_attributes()
                if attrs.map_state != X.IsViewable or attrs.win_class != X.InputOutput:
                    continue
                g = window.get_geometry()
                if g.width > 1 and g.height > 1 and x < g.x+g.width and g.x < x+width and y < g.y+g.height and g.y < y+height:
                    return True
            except error.XError:
                continue
        return False

    def _request(self, rect):
        # Request geometry directly. The request rate does not measure
        # Electron layout, content updates, or presentation.
        if self.drag and 'last_configure' in self.drag:
            publish_size(self, rect[2], rect[3])
        direction = self.drag.get('direction') if self.drag else 4
        if direction in (0, 1, 2, 6, 7):
            # Left/top edges need the origin to move with the opposite edge.
            self.parent.configure(x=rect[0], y=rect[1], width=rect[2], height=rect[3])
        else:
            # Right/bottom edges: resize in place.  Sending x/y here is what
            # turned every tick into a move+resize and kept CEF from reflowing.
            self.parent.configure(width=rect[2], height=rect[3])
        self.d.flush()
        nudge = os.environ.get('FELIX_DAMAGE_NUDGE', '0')
        if nudge != '0':
            try:
                # XWayland/Wine can resize the X window without emitting damage
                # for the newly exposed region; create an Expose so Mutter repaints.
                old = self.drag.get('sent') if self.drag else None
                if nudge == '2' and old and rect[2] >= old[2] and rect[3] >= old[3]:
                    if rect[2] > old[2]:
                        self.parent.clear_area(old[2], 0, rect[2] - old[2], rect[3], True)
                    if rect[3] > old[3]:
                        self.parent.clear_area(0, old[3], rect[2], rect[3] - old[3], True)
                else:
                    self.parent.clear_area(max(0, rect[2] - 1), max(0, rect[3] - 1), 1, 1, True)
                self.d.flush()
            except Exception as exc:
                self.log('damage_nudge_failed', error=str(exc))
        self.drag['sent'], self.drag['sent_at'], self.drag['waiting'] = rect, time.monotonic(), True
        self.log('resize_request',rectangle=rect,direct=True)

    def _show(self, rect):
        if not self.drag['preview']:
            return
        last = self.drag.get('shown')
        if not last or abs(rect[2]-last[2]) >= 1 or abs(rect[3]-last[3]) >= 1 or rect[:2] != last[:2]:
            self.drag['shown'] = rect
            try:
                ch = [w.id for w in self.root.query_tree().children]
                self.log('show', rectangle=list(rect), preview=hex(self.preview.id) if self.preview else None,
                         mapped=None if not self.preview else self.preview.get_attributes().map_state,
                         stack=(ch.index(self.preview.id), ch.index(self.parent.id)) if self.preview and self.preview.id in ch else None)
            except Exception:
                pass
        pixmap = self.cache.render_background(rect[2], rect[3])
        old = self.background
        self.background = pixmap
        if self.preview is None:
            screen = self.d.screen()
            self.preview = self.root.create_window(*rect, 0, screen.root_depth,
                X.InputOutput, screen.root_visual, override_redirect=True,
                background_pixmap=pixmap, event_mask=0)
            self.preview.set_wm_name('WeGame resize preview')
            self.preview.set_wm_class('wegame-resize-preview', 'WeGameResizePreview')
            self.preview.set_wm_hints(flags=1, input=0)
            self.preview.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])
            if self.preview.shape_get_rectangles(shape.SK.Input).rectangles:
                raise RuntimeError('Preview input shape is not empty')
            self.log('preview_created',window=hex(self.preview.id),main=hex(self.parent.id))
        else:
            self.preview.change_attributes(background_pixmap=pixmap)
            self.preview.configure(x=rect[0], y=rect[1], width=rect[2], height=rect[3])
        # Never raise above unrelated windows: insert directly above the main's
        # actual root ancestor. Root preview is not in the captured subtree.
        self.preview.configure(sibling=self._ancestor(), stack_mode=X.Above)
        self.preview.clear_area()
        self.preview.map()
        if old:
            self.cache.free_background(old)
        else:
            self.d.sync()

    def _cleanup(self, reason, escape_event=None):
        drag, self.drag = self.drag, None
        if drag and drag.get('dwm'):
            self._dwm_call('End', drag.get('dwm_pid'))
        def safely(fn):
            try:
                fn()
            except Exception as exc:
                self.log('cleanup_error',error=str(exc))
        # Remove the visual first, even if a later cleanup operation fails.
        if self.preview is not None:
            preview, self.preview = self.preview, None
            safely(preview.unmap)
            safely(preview.destroy)
        if self.pointer_owned:
            self.pointer_owned = False
            safely(lambda: self.d.ungrab_pointer(X.CurrentTime))
        if self.escape_registered:
            self.escape_registered = False
            if self.parent:
                safely(lambda: self.parent.ungrab_key(self.escape_key, X.AnyModifier,
                                                      onerror=lambda e, r: None))
        if escape_event is not None:
            # This keyboard grab was activated by our own Escape binding.
            safely(lambda: self.d.ungrab_keyboard(escape_event.time))
        safely(self.d.flush)
        if self.cache is not None:
            cache, self.cache = self.cache, None
            self.background = 0
            safely(cache.close)
        if drag:
            self.last_scan = 0
            self.log('resize_end',reason=reason)

    def _fallback(self, direction, reason):
        self._cleanup(reason)
        try:
            p = self.root.query_pointer()
            if self._foreground() and p.mask & X.Button1Mask:
                super().begin_drag(SimpleNamespace(time=X.CurrentTime,
                    root_x=p.root_x, root_y=p.root_y), direction)
        except error.XError:
            pass

    def _min_size(self):
        hints = self.prop(self.parent, 'WM_NORMAL_HINTS', Xatom.WM_SIZE_HINTS)
        if hints is None or len(hints) < 9:
            return 1, 1
        flags = int(hints[0])
        if flags & 16:  # PMinSize
            return max(1, int(hints[5])), max(1, int(hints[6]))
        return 1, 1

    def _clamp_target(self):
        if not self.drag:
            return
        x, y, w, h = self.drag['target']
        mw, mh = self.drag.get('min_size', (1, 1))
        w, h = max(mw, w), max(mh, h)
        ox, oy, ow, oh = self.drag['original']
        d = self.drag['direction']
        if d in (0, 6, 7):
            x = ox + ow - w
        if d in (0, 1, 2):
            y = oy + oh - h
        self.drag['target'] = (x, y, w, h)

    def begin_drag(self, event, direction):
        if os.environ.get('FELIX_NATIVE_RESIZE', '0') == '1':
            self.log('native_resize', direction=direction,
                     x=event.root_x, y=event.root_y, window=hex(self.parent.id))
            return super().begin_drag(event, direction)
        if self.drag or self.cache or self.preview:
            self._cleanup('superseded_gesture')
        if direction == 8 or (PREVIEW and FrameCache is None):
            return super().begin_drag(event, direction)
        try:
            if not self._foreground() or self.qualify(self.parent) != self.identity:
                return super().begin_drag(event, direction)
            point = self.root.query_pointer()
            if not point.mask & X.Button1Mask:
                return
            self.ensure_min_size()
            rect = self._geometry()
            if PREVIEW:
                self.cache = FrameCache(self.d, self.root)
                if not self.cache.capture(self.parent):
                    raise RuntimeError('No initial valid frame')
            failures = []
            self.parent.grab_key(self.escape_key, X.AnyModifier, False,
                                 X.GrabModeAsync, X.GrabModeAsync,
                                 onerror=lambda e, r: failures.append(e))
            self.escape_registered = True
            self.d.sync()
            if failures:
                raise RuntimeError('Cannot register Escape on the main window')
            live = (self.live_resize and direction in range(8) and not PREVIEW
                    and not DWM_PREVIEW and os.environ.get('FELIX_NO_GRAB', '0') == '0')
            if live:
                # The button-1 passive grab already owns the pointer. Merely
                # skipping grab_pointer() leaves Wine waiting until button-up.
                self.d.ungrab_pointer(X.CurrentTime)
                self.d.sync()
                self.pointer_owned = False
            elif os.environ.get('FELIX_NO_GRAB', '0') == '1':
                self.pointer_owned = False
            else:
                status = self.parent.grab_pointer(False,
                    X.ButtonPressMask | X.ButtonReleaseMask | X.PointerMotionMask,
                    X.GrabModeAsync, X.GrabModeAsync, X.NONE, X.NONE, event.time)
                if status != X.GrabSuccess:
                    raise RuntimeError('Cannot acquire resize pointer grab')
                self.pointer_owned = True
            now = time.monotonic()
            self.drag = dict(original=rect, origin=(event.root_x, event.root_y),
                target=rect, sent=rect, sent_at=now, waiting=False,
                direction=direction, started=now, finishing=0.0,
                min_size=self._min_size(),
                preview=PREVIEW and not DWM_PREVIEW and not self._overlapping_window_above(rect))
            if live:
                self.drag.update(regain_at=now + self.REGRAB_DELAY, last_configure=None)
            self.drag['dwm'] = DWM_PREVIEW
            if DWM_PREVIEW:
                self.drag['dwm_pid'] = self._dwm_window_pid()
                if not self._dwm_call('Begin', self.drag['dwm_pid']):
                    self.drag['dwm'] = False
                    self.drag['preview'] = PREVIEW and not self._overlapping_window_above(rect)
                    self.log('dwm_fallback_internal', preview=self.drag['preview'])
            self.next_tick = now
            self.log('resize_start',direction=direction,rectangle=rect,preview=self.drag['preview'],dwm=DWM_PREVIEW)
        except Exception as exc:
            self.log('resize_failure',error=str(exc))
            self._fallback(direction, 'initialization_failed')

    def _dwm_window_pid(self):
        try:
            prop = self.prop(self.parent, '_NET_WM_PID', Xatom.CARDINAL)
            return int(prop[0]) if prop else None
        except Exception:
            return None

    def _dwm_call(self, action, pid):
        if not DWM_PREVIEW or not pid:
            return
        try:
            proc = subprocess.run(['gdbus', 'call', '--session', '--dest', 'org.gnome.Shell',
                                   '--object-path', DWM_DBUS_PATH, '--method',
                                   'org.felix.LiveResize.' + action, str(int(pid))],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=0.6)
            ok = proc.returncode == 0
            self.log('dwm_dbus', action=action, pid=pid, path=DWM_DBUS_PATH, ok=ok)
            return ok
        except Exception as exc:
            self.log('dwm_dbus_failed', action=action, error=str(exc))
            return False

    def _finish(self, x, y):
        if not self.drag or self.drag['finishing']:
            return
        self.drag['target'] = resize_rect(self.drag['original'], self.drag['origin'],
                                         (x, y), self.drag['direction'])
        self._clamp_target()
        want = (self.drag['target'][2], self.drag['target'][3])
        if want != self.drag.get('want'):
            self.drag['want'] = want
            self._request(self.drag['target'])  # One final target; no more interim requests.
        self.drag['finishing'] = time.monotonic() + self.FINAL_TIMEOUT
        if self.pointer_owned:
            self.d.ungrab_pointer(X.CurrentTime)
            self.pointer_owned = False
            self.d.flush()
        if not self.drag['preview'] and not self.drag['dwm']:
            # No overlay needs a stable screenshot. Let the WM keep its last
            # configure, even if the owner has already moved to another screen.
            self._cleanup('released_without_preview')

    def _regain(self, now):
        """Nonblocking handoff. Never grab after release or follow a popup."""
        due = self.drag.get('regain_at')
        if due is None or now < due:
            return True
        del self.drag['regain_at']
        if self.qualify(self.parent) != self.identity or self.modal_active() or not self._foreground():
            self._cleanup('regain_target_changed')
            return False
        point = self.root.query_pointer()
        if not point.mask & X.Button1Mask:
            self._finish(point.root_x, point.root_y)
            return False
        status = self.parent.grab_pointer(False,
            X.ButtonPressMask | X.ButtonReleaseMask | X.PointerMotionMask,
            X.GrabModeAsync, X.GrabModeAsync, X.NONE, X.NONE, X.CurrentTime)
        self.pointer_owned = status == X.GrabSuccess
        self.log('regain', status=status)
        if not self.pointer_owned:
            self._cleanup('regain_rejected')
            return False
        # Release could race the round trip to the X server.
        point = self.root.query_pointer()
        if not point.mask & X.Button1Mask:
            self._finish(point.root_x, point.root_y)
            return False
        return True

    def _tick(self):
        if not self.drag:
            return
        direction = self.drag['direction']
        try:
            now = time.monotonic()
            if not self._foreground():
                return self._cleanup('focus_or_visibility_changed')
            if now-self.drag['started'] > 30:
                return self._cleanup('gesture_timeout')
            if self.drag['finishing'] and now >= self.drag['finishing']:
                return self._cleanup('final_frame_timeout')
            point = self.root.query_pointer()
            if not self.drag["preview"] and not self.drag["dwm"]:
                # Coalesce pointer motion. X geometry queries for a disabled preview
                # previously cost two synchronous round trips for every tick.
                if not point.mask & X.Button1Mask:
                    self._finish(point.root_x, point.root_y)
                    return
                if not self._regain(now):
                    return
                self.drag["target"] = resize_rect(self.drag["original"], self.drag["origin"],
                    (point.root_x, point.root_y), direction)
                self._clamp_target()
                if self.drag["target"] != self.drag["sent"]:
                    if 'last_configure' in self.drag:
                        last = self.drag['last_configure']
                        if last is not None and now - last < self.CONFIGURE_INTERVAL:
                            return
                        self.drag['last_configure'] = now
                    self._request(self.drag["target"])
                return
            actual = self._geometry()
            dims = (actual[2], actual[3])
            sent = self.drag['sent']
            if sent and dims != (sent[2], sent[3]):
                # WM/应用把尺寸夹到它自己的范围：以实际几何为准，避免状态机失配
                if dims != self.drag.get('adopted'):
                    self.drag['adopted'] = dims
                    self.log('adopt', sent=list(sent), actual=list(actual))
                self.drag['sent'] = actual
            if self.drag['finishing']:
                if self.cache is None:
                    return self._cleanup('released_without_cache')
                hide_at = self.drag.get('hide_at')
                if hide_at and now >= hide_at:
                    return self._cleanup('final_frame_ready')
                valid = self.cache.capture(self.parent)
                if valid and dims == (self.drag['sent'][2], self.drag['sent'][3]) \
                        and self.cache.content_dimensions == dims:
                    sample = self.cache.last_sample or {}
                    sig = (round(sample.get('mean', 0), 1), sample.get('min'), sample.get('max'))
                    if sig == self.drag.get('sig'):
                        stable = self.drag.get('stable', 0) + 1
                    else:
                        stable = 0
                    self.drag['sig'] = sig
                    self.drag['stable'] = stable
                    self._show(actual)
                    if stable >= 2 and not self.drag.get('hide_at'):
                        self.drag['hide_at'] = now + 0.15
                        self.log('final_settled', rectangle=list(actual), stable=stable, sample=sample)
                    return
                if self.cache.last_error:
                    raise RuntimeError(self.cache.last_error)
                return
            if not point.mask & X.Button1Mask:
                self._finish(point.root_x, point.root_y)
                return
            self.drag['target'] = resize_rect(self.drag['original'], self.drag['origin'],
                (point.root_x, point.root_y), direction)
            self._clamp_target()
            # 拖拽期用「活帧」刷新覆盖层：应用自身也在重排/播放预览，冻结帧会显得不同步（闪）
            # --paced-only 时 preview 为 False：不要为了不显示的覆盖层抓整窗，
            # XGetImage 会阻塞事件循环，把 resize 请求频率压到 ~15Hz。
            if LIVE_FRAMES and self.drag.get('preview') and now - self.drag.get('cap_at', 0) >= 0.06:
                self.drag['cap_at'] = now
                try:
                    self.cache.capture(self.parent)
                except Exception:
                    pass
            self._show(actual if dims else self.drag['target'])
            want = (self.drag['target'][2], self.drag['target'][3])
            last = self.drag.get('want')
            if want != last and now-self.drag['sent_at'] >= self.INTERVAL_REQUEST:
                self.drag['want'] = want
                self._request(self.drag['target'])
        except Exception as exc:
            self.log('resize_failure',error=str(exc))
            self._fallback(direction, 'resize_exception')

    def event(self, event):
        if self.drag and event.type == X.ButtonPress and event.detail == 1:
            self._cleanup('superseded_gesture')
        if self.drag:
            if event.type == X.KeyPress and event.detail == self.escape_key:
                self._request(self.drag['original'])
                self._cleanup('escape', escape_event=event)
                return
            if event.type == X.ButtonRelease and event.detail == 1:
                if self._foreground():
                    self._finish(event.root_x, event.root_y)
                else:
                    self._cleanup("release_after_focus_loss")
                return
            if event.type == X.MotionNotify:
                return  # Latest root pointer position is sampled once per tick.
            if event.type == X.MapNotify:
                # A tooltip or a notification on another monitor must not cancel
                # a drag. Stop on actual focus loss, an owned dialog, or unmap.
                if self.modal_active() or not self._foreground():
                    self._cleanup('modal_or_focus_change')
            elif event.type == X.PropertyNotify and event.window.id == self.root.id:
                if event.atom == self.atom('_NET_ACTIVE_WINDOW') and not self._foreground():
                    self._cleanup('active_window_changed')
            elif event.type in (X.UnmapNotify, X.DestroyNotify) and event.window.id == self.parent.id:
                self._cleanup('main_window_unavailable')
        super().event(event)

    def destroy(self):
        self._cleanup('detach')
        super().destroy()

    def run(self):
        try:
            while self.running:
                # Drain a bounded batch so a motion burst cannot starve a resize.
                for _ in range(96):
                    if not self.d.pending_events():
                        break
                    event = self.d.next_event()
                    try:
                        self.event(event)
                    except Exception as exc:
                        self.log('event_error',error=str(exc))
                        if self.drag:
                            self._fallback(self.drag['direction'], 'event_exception')
                now = time.monotonic()
                if self.drag:
                    if now >= self.next_tick:
                        self._tick()
                        # Keep a steady cadence without replaying missed ticks.
                        self.next_tick = max(self.next_tick + self.INTERVAL, now + .001)
                        if self.next_tick <= time.monotonic():
                            self.next_tick = time.monotonic() + self.INTERVAL
                elif now-self.last_scan > .25:
                    self.discover()
                    self.last_scan = now
                self.keepalive()
                if self.args.idle_timeout and now-self.last_seen > self.args.idle_timeout:
                    break
                timeout = max(0, min(.033, self.next_tick-time.monotonic())) if self.drag else .05
                if not self.d.pending_events():
                    select.select([self.d], [], [], timeout)
        finally:
            try:
                self.destroy()
                self.log('stop')
            finally:
                self.d.close()
                self.logfile.close()


if __name__ == '__main__':
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument('--paced-only', action='store_true')
    extra, remaining = options.parse_known_args()
    PREVIEW = not extra.paced_only
    sys.argv[1:] = remaining
    base.Grips = LiveGrips
    base.main()
