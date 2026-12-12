# SPDX-License-Identifier: BSD-3-Clause
"""Offline tests for 0007. The test binary never connects to a display."""
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

lab = Path(__file__).resolve().parent
src = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(src/'tools'))
import ui_present as ui


class FirstPresent(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory()))
        self.owner = SimpleNamespace(live_resize=True,
            args=SimpleNamespace(log=self.work/'ui-resize.log'))
        self.path = self.work/'ui-resize.sizes'

    def test_no_hint_when_disabled(self):
        self.owner.live_resize = False
        ui.publish_size(self.owner, 1280, 720)
        self.assertFalse(self.path.exists())

    def test_hint_is_most_recent_four_and_atomic(self):
        for tick in range(6):
            with patch.object(ui.time, 'monotonic_ns', return_value=tick):
                ui.publish_size(self.owner, 1280+tick, 720)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(struct.iter_unpack('<QII', self.path.read_bytes())),
                         [(i,1280+i,720) for i in (5,4,3,2)])
        intact = self.path.read_bytes()
        with patch.object(os, 'replace', side_effect=OSError):
            ui.publish_size(self.owner, 1900, 1024)
        self.assertEqual(self.path.read_bytes(), intact)
        self.assertEqual(list(self.work.iterdir()), [self.path])

    def test_preserves_environment_and_rejects_untrusted(self):
        env = dict(VK_INSTANCE_LAYERS='WGC', VK_ADD_LAYER_PATH='/payload', DISPLAY=':12',
                   XDG_RUNTIME_DIR=str(self.work), FELIX_WGC_GPU_SOURCE='original')
        root = self.work/'fixture'
        ident = ui.hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
        runtime = self.work/('felix-live-compat-'+ident)
        runtime.mkdir(mode=0o700)
        folder = root/'payload/ui-present'
        folder.mkdir(parents=True)
        for f in ('ui.json', 'libfelix-ui.so'):
            (folder/f).touch(mode=0o600)
        def enable(**changes):
            updated = env | changes
            ui.enable_resize_present(root, runtime, updated)
            return updated
        self.assertEqual(enable(), env)
        with patch.object(ui, 'resize_supported', return_value=True):
            self.assertEqual(enable(DISPLAY='remote:1'), env | {'DISPLAY':'remote:1'})
            self.assertEqual(enable(), env | {
                'VK_INSTANCE_LAYERS': 'WGC:VK_LAYER_FELIX_ui_present',
                'VK_ADD_LAYER_PATH': '/payload:' + str(folder),
                'FELIX_UI_RESIZE_HINT': str(runtime/'ui-resize.sizes')})
            (folder/'libfelix-ui.so').chmod(0o666)
            self.assertEqual(enable(), env)
            (folder/'libfelix-ui.so').unlink()
            self.assertEqual(enable(), env)

    def test_native_dispatch(self):
        exe = self.work/'test'
        cmd = ['cc', '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror',
               '-I'+str(src/'tools/ui-present'), '-I'+os.getenv('XCB_INCLUDE','/usr/include'),
               '-I/usr/include/xcb', str(lab/'first_present_case.c'), '-o', str(exe),
               '-pthread', '-lxcb', '-l:libxcb-damage.so.0']
        subprocess.run(cmd, check=True)
        subprocess.run([exe, self.path], check=True, env={}, timeout=3)
