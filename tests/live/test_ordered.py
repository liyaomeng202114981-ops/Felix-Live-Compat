# SPDX-License-Identifier: BSD-3-Clause
"""Read no real desktop entries, capture sessions, or user scenes."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

src=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(src/'tools'),str(src/'src/wgc-compat')]
import desktop, felix_live, inapp, ui_resize_preview as resize
import window_surface_state as surface

class Lab(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        self.app=self.root/'apps/live'
        self.app.mkdir(parents=True)
        self.entries=self.root/'entries'
        self.exe=self.root/'test.exe'
        self.exe.write_bytes(b'fixture')
        self.control=inapp.MonitorControl(self.root)
        self.slots=SimpleNamespace(monitors=(0,1),referenced={0,1},duplicates=set())
        self.workers={}
        self.queue=[]

    def refresh(self):
        self.control.refresh(self.slots,self.workers,self.queue)

    def send(self,action,idx):
        felix_live.display_control(self.root,action,idx)

    def test_retry_and_stop_are_per_native_slot(self):
        other=inapp.Share('monitor',self.root,Mock(),None,index=1,ready_at=1,ack_seen=True)
        self.workers['monitor',1]=other
        self.refresh()
        self.send('retry',0)
        self.refresh()
        self.assertEqual(self.queue,[0])
        other.child.terminate.assert_not_called()
        self.refresh()
        with self.assertRaises(ValueError):
            self.send('retry',1)
        self.send('stop',1)
        self.refresh()
        other.child.terminate.assert_called_once()
        self.assertEqual(self.queue,[0])

    def test_skip_inactive_and_stale_commands(self):
        self.refresh()
        self.send('retry',1)
        self.slots.monitors=(0,)
        self.refresh()
        self.assertEqual(self.queue,[])
        with self.assertRaises(ValueError):
            self.send('retry',1)
        self.slots.monitors=(0,1)
        self.refresh()
        self.send('retry',0)
        with self.assertRaises(FileExistsError):
            self.send('retry',1)
        self.refresh()
        self.assertEqual(self.queue,[0])

    def test_picker_contention_and_cancel(self):
        self.refresh()
        with patch.object(felix_live.subprocess,'run',return_value=SimpleNamespace(returncode=1,stdout='')):
            felix_live.display_control(self.root,'dialog')
        self.assertFalse(self.control.action.exists())
        self.send('retry',0)
        self.refresh()
        self.refresh()
        self.send('stop',0)
        self.refresh()
        self.assertFalse(self.queue)
        self.control.action.write_text('fake stop 1')
        self.refresh()
        self.assertFalse(self.control.action.exists())

    def test_left_and_top_edges_and_min_size(self):
        original=(-1000,100,900,680)
        for edge in range(8):
            w=object.__new__(resize.LiveGrips)
            w.drag={'direction':edge,'original':original,'min_size':(820,610),
                    'target':resize.resize_rect(original,(300,200),(810,720),edge)}
            w._clamp_target()
            x,y,width,height=w.drag['target']
            self.assertGreaterEqual(width,820)
            self.assertGreaterEqual(height,610)
            if edge in (0,6,7):self.assertEqual(x+width,-100)
            if edge in (0,1,2):self.assertEqual(y+height,780)

    def test_geometry_after_removal_and_negative_origin(self):
        left=(-1536,0,1536,864)
        right=(0,29,1920,1051)
        self.assertEqual(surface.dialog_position((-1436,90,1100,720),(200,100,640,600),
                                                [left,right]),(-1206,150))
        self.assertIsNone(surface.dialog_position((-1436,90,1100,720),(200,100,640,600),[right]))
        self.assertIsNone(surface.dialog_position((-500,100,1000,700),(40,30,320,240),[left,right]))


    def test_orphan_dialog_after_removal(self):
        display = [(0,29,1920,1051)]
        self.assertEqual(surface.dialog_position((180,94,1280,720),(2510,230,640,600),display),
                         (500,154))
        self.assertIsNone(surface.dialog_position((180,94,1280,720),(1919,230,640,600),display))
        self.assertIsNone(surface.dialog_position((180,94,1280,720),(2510,230,640,600),[]))

    def test_only_contiguous_full_width_bands(self):
        def band(y, width=1280, height=4):
            return SimpleNamespace(x=0, y=y, width=width, height=height)
        q=[band(y) for y in range(0,720,4)]
        self.assertTrue(surface.complete_bands(q,(1280,720)))
        for size in (None,(1280,760),(1281,720)):
            self.assertFalse(surface.complete_bands(q,size))
        for other in (q[1:],q[:-1],q[:25]+q[26:],[band(0,1270)]+q[1:],
                      [band(0,height=5)]+q[1:],list(reversed(q))):
            self.assertFalse(surface.complete_bands(other,(1280,720)))

    def test_monitor_overlap_is_advisory_and_layout_scoped(self):
        def source(i,x,angle=0):
            return dict(type="monitor",payload=dict(index=i),clip=dict(x=0,y=0,z=0,w=0),
                        transform=dict(translateX=x,translateY=180,rotateAngle=angle,
                                       size=dict(x=1920,y=1080),scaleX=1/3,scaleY=1/3))
        path=self.root/"store"
        for right,layout,expected in [(source(1,640),"data",False),
                                     (source(1,0),"data",True),
                                     (source(1,0),"data2",False),
                                     (source(1,0,90),"data",False),
                                     (source(1,float("inf")),"data",False)]:
            scene=dict(data={"left":source(0,0)},data2={})
            scene[layout]["right"]=right
            raw=json.dumps(dict(sourceStore=dict(sceneSource={"test":scene},currentScene="test")))
            path.write_text(raw)
            m=inapp.MonitorMaterials(path)
            rows=inapp.monitor_status(m,{},[])
            self.assertEqual([r["overlap"] for r in rows],[expected,expected])
            self.assertEqual(m.monitors,(0,1))
            self.assertEqual(path.read_text(),raw)


    def test_standalone_entry_upgrade_and_preserve_custom(self):
        target=self.entries/"own.desktop"
        with (patch.object(desktop, "desktop_path", return_value=target),
              patch.object(desktop, "companion_icon", return_value="camera-video")):
            desktop.register_desktop(self.app,self.exe)
            old=target.read_bytes()
            with self.assertRaises(FileExistsError):
                desktop.register_desktop(self.app,self.exe)
            desktop.register_desktop(self.app,self.exe,upgrade=True)
            self.assertEqual(target.read_bytes(),old)
            self.assertIn(b"Actions=Displays;ForceQuit;",old)
            foreign=old.replace(str(self.app).encode(),b"/different/path")
            target.write_bytes(foreign)
            with self.assertRaises(ValueError):
                desktop.register_desktop(self.app,self.exe,upgrade=True)
            self.assertEqual(target.read_bytes(),foreign)

    def test_grip_scale_does_not_follow_host_size(self):
        from ui_resize_grips import layout
        self.assertEqual(layout(1280,720,True)["right"],(1273,14,7,692,3))
        self.assertEqual(layout(1600,900,True,dpi=120)["right"],(1591,18,9,864,3))
        self.assertEqual(layout(1920,1080,True,dpi=113),{})
        self.assertEqual(set(layout(1600,900,True,True,dpi=120)),{"move"})
        self.assertEqual(felix_live.companion_dpi(self.app),None)

if __name__=='__main__':unittest.main()
