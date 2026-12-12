# SPDX-License-Identifier: BSD-3-Clause
"""Run against a separate copy, never the login prefix."""
import inspect
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root/'src/wgc-compat'))
import inapp
import douyin_native as native
import portal
import install_trial
import window_surface_state as surface


def material(i):
    return {'type':'monitor','payload':{'index':i}}


class TestCapture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=self.root/'scene.json'
        self.seq=0
        self.write()
        self.reader = inapp.MonitorMaterials(self.store)

    def write(self,*indexes,current='A'):
        self.seq+=1
        data={str(i): material(v) for i,v in enumerate(indexes)}
        self.store.write_text(json.dumps({'sourceStore':{'currentScene':current,
                'sceneSource':{'A':{'data':data,'data2':{}},'B':{'data':{'x':material(2)}}}}}))
        os.utime(self.store,ns=(self.seq,self.seq))

    def test_new_or_replaced_slot(self):
        for indices,added in [([1],[1]),([0],[0]),([0,1],[1]),([1,0],[]),([1],[]),([],[])]:
            self.write(*indices)
            self.assertEqual(self.reader.refresh(),added)
            self.assertEqual(self.reader.monitors,tuple(sorted(indices)))

    def test_repeated_index_not_second_monitor(self):
        self.write(0,0)
        self.assertEqual(self.reader.refresh(),[0])
        self.assertEqual(self.reader.monitors,(0,))
        self.assertEqual(inapp.MonitorMaterials(self.store).refresh(),[])

    def test_dual_layout_is_not_a_duplicate_within_one_layout(self):
        self.write(0)
        data=json.loads(self.store.read_text())
        data['sourceStore']['sceneSource']['A']['data2']={'copy':material(0)}
        self.store.write_text(json.dumps(data))
        self.assertEqual(self.reader.refresh(),[0])
        self.assertEqual(self.reader.duplicates,set())
        with patch('builtins.print') as out:
            self.write(0,0)
            self.reader.refresh()
            self.write(0,0,0)
            self.reader.refresh()
            out.assert_called_once()
        self.assertEqual(self.reader.duplicates,{0})

    def test_ack_follows_source_and_never_cancels_it(self):
        share=inapp.Share('monitor',self.root,Mock(),None,index=0,kind='M')
        with patch('builtins.print') as out, patch.object(inapp.time,'monotonic',return_value=15.):
            share.observe_ack()
            share.ready_at=4.
            share.observe_ack()
            out.assert_not_called()
            share.ready_at=3.
            share.observe_ack()
            share.observe_ack()
            self.assertFalse(share.ack_seen)
            out.assert_called_once()
            (self.root/'first-lease').touch()
            share.observe_ack()
            share.observe_ack()
            self.assertTrue(share.ack_seen)
            self.assertEqual(out.call_count,2)
        share.child.terminate.assert_not_called()

    def test_partial_json_does_not_change_last_state(self):
        self.write(1)
        self.reader.refresh()
        self.store.write_text('{"sourceStore":')
        self.assertEqual(self.reader.refresh(),[])
        self.assertEqual(self.reader.monitors,(1,))
        self.write(True,'1',-1,1000,None)
        self.assertEqual(self.reader.refresh(),[])
        self.assertEqual(self.reader.monitors,())

    def test_typed_proxy_range(self):
        self.assertEqual(inapp.read_request('monitor 1'),('monitor',1))
        self.assertEqual(inapp.read_request('window 3'),('window','3'))
        self.assertEqual(inapp.read_request('window 1073741823'),('window','1073741823'))
        for t in ['window 2','window 1073741824','window 2147483680','monitor 1000','monitor -1']:
            self.assertIsNone(inapp.read_request(t))

    def test_combined_portal_fails_closed(self):
        s=object.__new__(portal.MaterialSession)
        for v in (1,2):
            self.assertEqual(s.selected_type({'source_type':v}),v)
        for v in [{},None,{'source_type':True},{'source_type':3},{'source_type':4}]:
            with self.assertRaises(portal.CaptureError): s.selected_type(v)
        for cls,unexpected in [(portal.MonitorSession,2),(portal.WindowSession,1)]:
            with self.assertRaises(portal.CaptureError):
                object.__new__(cls).selected_type({'source_type':unexpected})

    def test_session_calls(self):
        for cls,mask,kind in [(portal.MonitorSession,1,1),(portal.WindowSession,2,2),
                              (portal.MaterialSession,3,1),(portal.MaterialSession,3,2)]:
            with patch.object(portal.Gio,'bus_get_sync',return_value=Mock()):
                s=cls(240)
                s.request=Mock(side_effect=[{'session_handle':'/private'}, {}, {'streams':[(45,{'source_type':kind})]}])
                s.open_remote=Mock(return_value=99)
                self.assertEqual(s.select('sample'),(45,99))
                opts=s.request.call_args_list[1].args[2]
                self.assertEqual(opts['types'].unpack(),mask)
                self.assertFalse(opts['multiple'].unpack())
                self.assertNotIn('restore_token',opts)

    def test_relay_uses_correct_worker_and_closes(self):
        for mode,kind in [('monitor',1),('window',1),('window',2)]:
            with self.subTest(mode=mode,kind=kind):
                d=self.root/mode/str(10+kind)
                d.mkdir(mode=0o700,parents=True)
                (self.root/'window-stream-interactive').touch()
                session=Mock(properties={'source_type':kind,'position':(1920,0)})
                session.bus.call_sync.return_value.unpack.return_value=None
                session.selected_type.return_value=kind
                session.select.return_value=(35,os.open('/dev/null',os.O_RDONLY))
                cls='MonitorSession' if mode=='monitor' else 'MaterialSession'
                def init(*args,**kwargs):
                    inspect.signature(getattr(portal,cls)).bind(*args,**kwargs)
                    return session
                with (patch.object(native,cls,side_effect=init),patch.object(native,'GLib'),
                      patch.object(native,'GLibUnix'),patch.object(native,'render_node',return_value='/dev/null'),
                      patch.object(native,'open_owner',return_value=os.open('/dev/null',os.O_RDONLY)),
                      patch.dict(os.environ,{'FELIX_WGC_DYNAMIC_TITLE':'0'}),
                      patch.object(native.subprocess,'Popen',return_value=Mock()) as run):
                    native.relay(mode,self.root,d,running_owner=True)
                args=run.call_args.args[0]
                self.assertEqual('--monitor' in args,kind==1)
                self.assertEqual(Path(args[0]).name,'window-stream' if kind==1 else 'window-stream-interactive')
                self.assertEqual((d/'source-kind').read_text(),'M' if kind==1 else 'F')
                self.assertTrue((d/'deliver').exists())
                self.assertEqual(run.call_args.kwargs['env']['FELIX_WGC_RETAIN_FIRST'],'1')
                session.close.assert_called_once()

    def test_socket_only_is_not_a_frame(self):
        sock=socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET)
        self.addCleanup(sock.close)
        sock.bind(str(self.root/'frames.sock'))
        share=inapp.Share('monitor',self.root,Mock(),None,index=1)
        self.assertFalse(share.ready(self.root))
        (self.root/'source-size').write_text('1920 1080')
        (self.root/'source-kind').write_text('F')
        self.assertFalse(share.ready(self.root))
        (self.root/'source-kind').write_text('M')
        self.assertTrue(share.ready(self.root))
        for kind in ('M','F'):
            proxy=inapp.Share('window',self.root,Mock(),'37')
            (self.root/'source-kind').write_text(kind)
            self.assertTrue(proxy.ready(self.root))
            self.assertEqual((self.root/'ready').read_text(),f'1920 1080 {kind}\n')
        proxy.closed(self.root,False)
        self.assertFalse((self.root/'source-kind').exists())
        self.assertFalse((self.root/'frames.sock').exists())

    def test_removing_one_window_does_not_cancel_other(self):
        a=inapp.Share('window',self.root,Mock(),'4',handle=4)
        b=inapp.Share('window',self.root,Mock(),'5',handle=5)
        with patch.object(inapp.time,'monotonic',side_effect=[1.,2.5]):
            for items in [{4,5},{5},{5}]:
                for share in (a,b): share.check_material(items)
        a.child.terminate.assert_called_once()
        b.child.terminate.assert_not_called()

    def test_cancel_does_not_start_worker(self):
        d=self.root/'window/15'
        d.mkdir(mode=0o700,parents=True)
        with (patch.object(native,'MaterialSession') as cls,patch.object(native.subprocess,'Popen') as p,
              patch.dict(os.environ,{'FELIX_WGC_DYNAMIC_TITLE':'0'})):
            cls.return_value.select.side_effect=portal.CaptureError('cancel')
            with self.assertRaises(portal.CaptureError): native.relay('window',self.root,d,running_owner=True)
            cls.return_value.close.assert_called_once()
            p.assert_not_called()

    def test_native_slot_deletion_prunes_pending_and_active(self):
        states=iter([[0,1],[],[]])
        class Owner:
            def poll(other,timeout):
                indices=next(states,None)
                if indices is None: return True
                self.write(*indices)
                return False
        share=inapp.Share('monitor',self.root/'monitor'/'0',Mock(),None,index=0)
        share.directory.mkdir(parents=True)
        share.child.poll.return_value=None
        with (patch.object(inapp.signal,'signal'),patch.object(inapp.time,'sleep'),
              patch.object(inapp,'start_share',return_value=share) as start):
            inapp.run_requests(self.root,self.root,'dummy',Owner(),self.reader,'')
        self.assertEqual([c.kwargs['monitor_index'] for c in start.call_args_list],[0])
        share.child.terminate.assert_called_once()

    def check_scene_change(self, ready):
        share=inapp.Share('monitor',self.root/'monitor'/'0',Mock(),None,index=0)
        share.directory.mkdir(parents=True)
        share.child.poll.return_value=None
        share.ready=Mock(return_value=ready)
        # The chooser can be dismissed on leaving A. Once authorized, A must
        # survive A -> B -> A without a second chooser. Then remove its slot.
        states=iter([('A',[0]),('A',[0]),('B',[0]),('A',[0]),('A',[])])
        stopped=[]
        class Owner:
            def poll(other,timeout):
                state=next(states,None)
                if state is None: return True
                self.write(*state[1],current=state[0])
                return False
        with (patch.object(inapp.signal,'signal'),
              patch.object(inapp.time,'sleep',side_effect=lambda _:stopped.append(share.stopped)),
              patch.object(inapp,'start_share',return_value=share) as start):
            inapp.run_requests(self.root,self.root,'dummy',Owner(),self.reader,'')
        self.assertEqual([c.kwargs['monitor_index'] for c in start.call_args_list],[0])
        share.child.terminate.assert_called_once()
        return stopped

    def test_leave_scene_cancels_pending_picker(self):
        self.assertEqual(self.check_scene_change(False),[False,False,True,True,True])

    def test_switch_preserves_active_until_last_reference(self):
        self.assertEqual(self.check_scene_change(True),[False,False,False,False,True])

    def test_workarea_owner_selection(self):
        areas=[(0,29,1920,1051),(1920,0,1920,1080)]
        self.assertEqual(surface.dialog_position((2040,100,1080,720),(80,100,420,320),areas),(2370,300))
        self.assertEqual(surface.dialog_position((0,0,1080,720),(2100,200,1080,720),areas),(0,29))
        self.assertIsNone(surface.dialog_position((2040,100,1080,720),(2040,200,420,320),areas))
        self.assertIsNone(surface.dialog_position((1400,100,1040,720),(120,100,420,320),areas))
        self.assertIsNone(surface.dialog_position((0,0,1080,720),(2400,0,2000,1080),areas))
        self.assertEqual(surface.dialog_position((-1600,10,1080,720),(0,30,400,300),
                         [(-1600,30,1600,870),(0,0,1920,1080)]),(-1260,220))

    def test_monitor_caption_by_logical_origin(self):
        spec1, spec2 = ('Left',), ('Right',)
        state=(7,[(spec1,[],{'display-name':'A'}),(spec2,[],{'display-name':'B'})],
               [(1920,0,1,0,False,[spec2],{}),(0,0,1,0,True,[spec1],{})])
        self.assertEqual(native.monitor_title({'position':(1920,0)},'9',state),'B · Right')
        self.assertEqual(native.monitor_title({'position':(0,0)},'10',state),'A · Left')
        self.assertEqual(native.monitor_title({},'11',state),'Ubuntu 显示器 · 11')
        self.assertEqual(native.monitor_title({'position':(5,-6)},'12',state),'Ubuntu 显示器 (5, -6)')

    def test_modal_guard_once_and_transparent_skip(self):
        from types import SimpleNamespace as Obj
        from Xlib import X
        state = object.__new__(surface.SurfaceState)
        state.hidden, state.placed = {}, set()
        state.atom = {'_NET_WM_WINDOW_TYPE':1,'_NET_WM_WINDOW_TYPE_DIALOG':2,
                      '_NET_WM_STATE':3,'_NET_WM_STATE_MODAL':4,'_NET_WM_STATE_FULLSCREEN':5,
                      '_NET_WM_WINDOW_OPACITY':6,'_NET_MOVERESIZE_WINDOW':7}.__getitem__
        state.connection,state.root = Mock(),Mock()
        dialog,state.parent = Mock(id=12),Mock(id=14)
        dialog.get_wm_transient_for.return_value = state.parent
        for win in (dialog,state.parent):
            win.get_attributes.return_value = Obj(map_state=X.IsViewable,override_redirect=False)
        dialog.shape_get_rectangles.return_value = Obj(rectangles=[1])
        dialog.get_geometry.return_value = Obj(width=420,height=320)
        state.parent.get_geometry.return_value = Obj(width=1080,height=720)
        state.root.translate_coords.side_effect = lambda w,x,y: Obj(x=2040 if w==state.parent else 120,y=100)
        props = {1:Obj(value=[2]),3:Obj(value=[4]),6:Obj(value=[0])}
        dialog.get_full_property.side_effect=lambda a,t: props.get(a)
        with (patch.object(surface,'x_workareas',return_value=[(0,29,1920,1051),(1920,0,1920,1080)]),
              patch.object(surface.protocol.event,'ClientMessage') as msg):
            state.place_dialog(dialog)
            state.root.send_event.assert_not_called()
            del props[6]
            state.place_dialog(dialog)
            state.place_dialog(dialog)
            state.root.send_event.assert_called_once()
            self.assertEqual(msg.call_args.kwargs['data'][1][1:3],[2370,300])

    def test_only_change_x64_trial_registration(self):
        empty = 'WINE REGISTRY Version 2\n'
        expected = install_trial.capture_registry(empty)
        wow = expected.replace('Software','Software' + chr(92)*2 + 'Wow6432Node').replace(
            'felix_wgc.dll','graphicscapture.dll')
        mixed = expected.replace('felix_wgc.dll','graphicscapture.dll',1) + '\n' + wow
        registry = self.root / 'pfx/system.reg'
        registry.parent.mkdir()
        registry.write_text(mixed)
        self.assertEqual(install_trial.write_registry(self.root),3)
        self.assertEqual(registry.read_text(),expected+'\n'+wow)
        self.assertEqual(install_trial.capture_registry(registry.read_text()),registry.read_text())
        for invalid in (expected+expected,expected.replace('felix_wgc.dll','other.dll')):
            with self.assertRaises(ValueError): install_trial.capture_registry(invalid)


if __name__=='__main__':
    unittest.main()
