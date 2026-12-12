# SPDX-License-Identifier: BSD-3-Clause
"""No display, pointer or installed prefix is needed to test patch 0006."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

src = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(src/'tools'))
import ui_resize_preview as ui
from Xlib import X


def point(x=110, mask=X.Button1Mask):
    return SimpleNamespace(root_x=x, root_y=500, mask=mask, time=123)


class Restrict(unittest.TestCase):
    def test_matched_build_and_explicit_targets_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'app'
            root.mkdir(mode=0o700)
            args = SimpleNamespace(root=str(root), target_pid=12, target_xid=34, full=True)
            marker = root/'.felix-live-compat'
            marker.write_text('1')
            self.assertFalse(ui.live_resize_enabled(args))
            exe = root/'prefix/pfx/drive_c/Program Files (x86)/webcast_mate/13.5.4.601858742/直播伴侣.exe'
            exe.parent.mkdir(parents=True)
            exe.touch()
            manifest = exe.with_name('manifest.json')
            manifest.write_text('unrecognized')
            self.assertFalse(ui.live_resize_enabled(args))
            digest = self.enterContext(patch('ui_present.hashlib.sha256'))
            digest.return_value.hexdigest.return_value = (
                '914558e734ff99c14aaf53a48669f9a2d5e583620297a36a4c7c45e676ffd4bb')
            self.assertTrue(ui.live_resize_enabled(args))
            off = root/'.disable-live-resize'
            off.touch()
            self.assertFalse(ui.live_resize_enabled(args))
            off.unlink()
            for key, value in [('full', False), ('target_pid', None), ('target_xid', 0),
                               ('root', str(root.parent))]:
                changed = SimpleNamespace(**{**vars(args), key:value})
                self.assertFalse(ui.live_resize_enabled(changed))
            root.chmod(0o755)
            self.assertFalse(ui.live_resize_enabled(args))
            root.chmod(0o700)
            real = marker.rename(root/'test')
            marker.symlink_to(real)
            self.assertFalse(ui.live_resize_enabled(args))


class Grab(unittest.TestCase):
    def setUp(self):
        g = self.g = object.__new__(ui.LiveGrips)
        g.parent, g.d, g.root = Mock(), Mock(), Mock()
        g.root.query_pointer.return_value = point()
        g.parent.grab_pointer.return_value = X.GrabSuccess
        g.escape_key = 9
        g.parent.id = 33
        g.pointer_owned = g.escape_registered = False
        g.live_resize = True
        g.drag = g.cache = g.preview = None
        g.identity = ('live', '0x21')
        g.qualify = Mock(return_value=g.identity)
        g._foreground = Mock(return_value=True)
        g._geometry = Mock(return_value=(5,20,1280,720))
        g._min_size = Mock(return_value=(900,540))
        g.ensure_min_size = g.log = Mock()
        g.modal_active = Mock(return_value=False)
        self.enterContext(patch.dict(os.environ, {'FELIX_NATIVE_RESIZE':'0',
                                                 'FELIX_NO_GRAB':'0','FELIX_DAMAGE_NUDGE':'0'}))
        self.enterContext(patch.object(ui, 'PREVIEW', False, create=True))
        self.enterContext(patch.object(ui, 'DWM_PREVIEW', False))
        self.clock = self.enterContext(patch.object(ui.time, 'monotonic', return_value=1.0))

    def test_regrab_once_coalesce_then_immediate_release(self):
        g = self.g
        g.begin_drag(point(100), 4)
        self.assertFalse(g.pointer_owned)
        g.d.ungrab_pointer.assert_called_once()
        g._tick()
        g.parent.configure.assert_called_once_with(width=1290, height=720)
        self.clock.return_value = 1.051
        g.root.query_pointer.return_value = point(116)
        g._tick()
        self.assertTrue(g.pointer_owned)
        self.assertEqual(g.parent.configure.call_count, 1)
        self.clock.return_value = 1.11
        g.root.query_pointer.return_value = point(130)
        g._tick()
        g.parent.configure.assert_called_with(width=1310, height=720)
        g.parent.grab_pointer.assert_called_once()
        self.clock.return_value = 1.12
        g.root.query_pointer.return_value = point(134, 0)
        g._tick()
        g.parent.configure.assert_called_with(width=1314, height=720)
        self.assertEqual(g.parent.configure.call_count, 3)
        self.assertIsNone(g.drag)
        self.assertFalse(g.pointer_owned or g.escape_registered)
        self.assertEqual(g.d.ungrab_pointer.call_count, 2)

    def test_early_up_and_regain_race(self):
        g = self.g
        g.begin_drag(point(100), 3)
        self.clock.return_value = 1.02
        g.root.query_pointer.return_value = point(136, 0)
        g._tick()
        g.parent.grab_pointer.assert_not_called()
        g.parent.configure.assert_called_once_with(width=1316, height=720)
        g.root.query_pointer.return_value = point()
        g.begin_drag(point(100), 3)
        self.clock.return_value = 1.10
        g.root.query_pointer.side_effect = [point(), point(), point(153, 0)]
        g._tick()
        g.parent.configure.assert_called_with(width=1333, height=720)
        self.assertIsNone(g.drag)
        self.assertFalse(g.pointer_owned or g.escape_registered)

    def test_lost_focus_or_changed_target(self):
        for attr, value in [('_foreground', False), ('qualify', None), ('modal_active', True)]:
            g = self.g
            g.begin_drag(point(), 5)
            self.clock.return_value += .060
            with patch.object(g, attr, return_value=value):
                g._tick()
            g.parent.grab_pointer.assert_not_called()
            self.assertIsNone(g.drag)
            self.assertFalse(g.pointer_owned or g.escape_registered)

    def test_rejected_does_not_release_another_grab(self):
        g = self.g
        g.begin_drag(point(), 4)
        g.parent.grab_pointer.return_value = X.AlreadyGrabbed
        self.clock.return_value = 1.06
        g._tick()
        g.d.ungrab_pointer.assert_called_once()
        self.assertIsNone(g.drag)
        self.assertFalse(g.pointer_owned or g.escape_registered)

    def test_unmarked_keeps_original_path(self):
        g = self.g
        g.live_resize = False
        g.begin_drag(point(100), 4)
        g.parent.grab_pointer.assert_called_once()
        g.d.ungrab_pointer.assert_not_called()
        g._tick()
        self.clock.return_value = 1.02
        g.root.query_pointer.return_value = point(117)
        g._tick()
        self.assertEqual(g.parent.configure.call_count, 2)
        self.assertNotIn('regain_at', g.drag)
        self.assertNotIn('last_configure', g.drag)


if __name__ == '__main__':
    unittest.main()
