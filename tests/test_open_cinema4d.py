"""Opening a closed Cinema 4D for a tool call. No test starts a real program."""
import sys, tempfile, threading, unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
import restart, server

APP="/Applications/Maxon Cinema 4D 2027/Cinema 4D.app/Contents/MacOS/Cinema 4D"
class Opening(unittest.TestCase):
    def setUp(self):
        self.now=0.0;self.running=[];self.opened=[];self.ready=10;self.sent=[]
        def reopen(exe):self.opened.append(exe);self.running=[{"pid":5,"exe":exe,"started":"x"}];self.up=self.now+self.ready
        self.up=None
        def post(name,args,rid=None,timeout=12):
            if self.up is None or self.now<self.up:raise server.Closed("Cinema 4D is not listening.")
            if name!="ping":self.sent.append((name,rid))
            return {"name":name}
        def sleep(s):self.now+=s
        for target,values in ((restart,dict(processes=lambda:list(self.running),reopen=reopen,find_app=lambda:APP,age=lambda p:self.age)),(server,dict(post=post))):
            for name,value in values.items():
                p=mock.patch.object(target,name,value);p.start();self.addCleanup(p.stop)
        p=mock.patch.object(restart,"time",mock.Mock(monotonic=lambda:self.now,sleep=sleep));p.start();self.addCleanup(p.stop)
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        p=mock.patch.object(restart,"STATE",Path(folder.name));p.start();self.addCleanup(p.stop)
        self.age=9999
    def test_closed_program_is_opened_and_the_call_runs_once(self):
        self.assertEqual(server.invoke("create_entity",{"name":"A"},"request-1"),{"name":"create_entity"})
        self.assertEqual((self.opened,self.sent),([APP],[("create_entity","request-1")]))
    def test_open_program_without_the_bridge_is_not_opened_twice(self):
        self.running=[{"pid":5,"exe":APP,"started":"x"}]
        with self.assertRaisesRegex(RuntimeError,"press Start"):server.invoke("ping",{})
        self.assertEqual((self.opened,self.now),([],0.0))
    def test_program_that_is_still_starting_is_waited_for(self):
        self.running=[{"pid":5,"exe":APP,"started":"x"}];self.age=4;self.up=8
        self.assertEqual(server.invoke("ping",{}),{"name":"ping"});self.assertEqual(self.opened,[])
    def test_slow_start_is_reported_and_nothing_was_sent(self):
        self.ready=10000
        with self.assertRaisesRegex(RuntimeError,"still starting.*did not run"):server.invoke("create_entity",{"name":"A"})
        self.assertEqual((len(self.opened),self.sent),(1,[]));self.assertLess(self.now,60)
    def test_questions_about_an_earlier_session_never_open_it(self):
        for name in ("get_request_status","list_jobs","get_render_status","get_render_image","get_python_status","cancel_python_job","stop_render"):
            with self.assertRaises(server.Closed,msg=name):server.invoke(name,{})
        self.assertEqual(self.opened,[])
    def test_program_that_closes_during_a_call_is_not_reopened(self):
        answers=[server.Pending("lost"),server.Closed("gone")]
        def post(*_,**__):raise answers.pop(0)
        with mock.patch.object(server,"post",post),mock.patch.object(server.time,"sleep"):
            with self.assertRaises(server.Closed):server.invoke("create_entity",{"name":"A"})
        self.assertEqual(self.opened,[])
    def test_parallel_calls_open_it_once(self):
        threads=[threading.Thread(target=server.invoke,args=("ping",{})) for _ in range(4)]
        for t in threads:t.start()
        for t in threads:t.join(10)
        self.assertEqual(len(self.opened),1)
    def test_missing_program_says_so(self):
        with mock.patch.object(restart,"find_app",lambda:None):
            with self.assertRaisesRegex(RuntimeError,"could not be found"):server.invoke("ping",{})

class Finding(unittest.TestCase):
    def find(self,apps,plugins):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for name in apps:
                exe=root/"apps"/name/restart.PROGRAM;exe.parent.mkdir(parents=True);exe.write_text("")
            for name in plugins:(root/"prefs"/name/"plugins/Moosh MCP").mkdir(parents=True)
            with mock.patch.object(restart,"app_folders",lambda:[root/"apps"]),mock.patch.object(restart,"preferences_root",lambda:root/"prefs"):found=restart.find_app()
            return found and Path(found).relative_to(root/"apps").parts[0]
    def test_version_with_the_plugin_wins_over_a_newer_one(self):
        self.assertEqual(self.find(["Maxon Cinema 4D 2027","Maxon Cinema 4D 2028"],["Maxon Cinema 4D 2027_40C4"]),"Maxon Cinema 4D 2027")
    def test_newest_supported_version_without_known_plugin_folder(self):
        self.assertEqual(self.find(["Maxon Cinema 4D 2025","Maxon Cinema 4D 2027","Maxon Cinema 4D 2028"],[]),"Maxon Cinema 4D 2028")
    def test_unsupported_or_missing_program(self):
        self.assertIsNone(self.find(["Maxon Cinema 4D 2025"],[]));self.assertIsNone(self.find([],[]))
    def test_age_of_a_process(self):
        now=datetime(2026,12,31,3,32,44)
        with mock.patch.object(restart,"now",lambda:now):
            self.assertEqual(restart.age({"started":"Thu Dec 31 03:32:14 2026"}),30)
            self.assertEqual(round(restart.age({"started":str(int((datetime(2026,12,31,3,32,14)-datetime(1,1,1)).total_seconds())*10**7)})),30)

class Heartbeat(unittest.TestCase):
    def test_background_contact_never_opens_it(self):
        import inspect
        self.assertNotIn("invoke",inspect.getsource(server.heartbeat))

if __name__=="__main__":unittest.main()
