"""Forced restart of a frozen Cinema 4D. No test touches a real Cinema 4D or shows a dialog."""
import asyncio, json, os, signal, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
import fake_c4d, restart, server

APP={"pid":10,"exe":"/Applications/Maxon/Cinema 4D.app/Contents/MacOS/Cinema 4D","started":"Mon"}

class Flow(unittest.TestCase):
    def setUp(self):
        self.now=0.0;self.running=[dict(APP)];self.answers=[];self.asked=[];self.killed=[];self.opened=[];self.choice=True;self.pid=10
        def ping(name,args,rid=None,timeout=12):
            if name=="list_jobs":return {"active_calls":[{"name":"ping"},{"name":"send_modeling_command"}],"renders":[]}
            self.now+=8
            result=self.answers.pop(0) if self.answers else server.Busy("busy")
            if isinstance(result,Exception):raise result
            return result
        def ask(text,seconds=0):self.asked.append(text);return self.choice
        def end(process):self.killed.append(process["pid"]);self.running=[]
        def reopen(exe):self.opened.append(exe);self.answers=[RuntimeError("Cinema 4D is not listening."),{"session_id":"new"}]
        def sleep(s):self.now+=s
        for name,value in dict(processes=lambda:list(self.running),ask=ask,end=end,reopen=reopen).items():
            p=mock.patch.object(restart,name,value);p.start();self.addCleanup(p.stop)
        p=mock.patch.object(restart,"time",mock.Mock(monotonic=lambda:self.now,sleep=sleep));p.start();self.addCleanup(p.stop)
        self.ping=ping
    def run_it(self):return restart.force_restart(self.ping,(server.Busy,server.Pending),self.pid)
    def untouched(self):self.assertEqual((self.killed,self.opened),([],[]))

    def test_frozen_program_restarts_after_the_person_agrees(self):
        result=self.run_it()
        self.assertEqual((self.killed,self.opened),([10],[APP["exe"]]))
        self.assertTrue(result["restarted"]);self.assertTrue(result["bridge_connected"])
        self.assertGreaterEqual(self.now,restart.HANG_SECONDS)
    def test_question_warns_about_unsaved_work_and_names_what_runs(self):
        self.run_it()
        self.assertIn("Unsaved changes will be lost",self.asked[0]);self.assertIn("send_modeling_command",self.asked[0]);self.assertNotIn("ping",self.asked[0])
    def test_program_that_answers_is_refused_without_a_question(self):
        self.answers=[{"session_id":"a"}]
        with self.assertRaisesRegex(RuntimeError,"is responding"):self.run_it()
        self.untouched();self.assertEqual(self.asked,[])
    def test_one_late_answer_is_enough_to_refuse(self):
        self.answers=[server.Busy("busy"),server.Pending("timed out"),{"session_id":"a"}]
        with self.assertRaisesRegex(RuntimeError,"is responding"):self.run_it()
        self.untouched()
    def test_keep_waiting_changes_nothing(self):
        for self.choice in (False,None):
            result=self.run_it();self.assertFalse(result["restarted"]);self.untouched()
    def test_recovery_during_the_question_is_respected(self):
        def ask(*_):self.answers=[{"session_id":"a"}];return True
        with mock.patch.object(restart,"ask",ask):result=self.run_it()
        self.assertFalse(result["restarted"]);self.assertIn("answered again",result["reason"]);self.untouched()
    def test_stopped_bridge_is_not_taken_for_a_freeze(self):
        self.answers=[RuntimeError("Cinema 4D is not listening. Open it and run Moosh MCP: Start.")]
        with self.assertRaisesRegex(RuntimeError,"cannot tell"):self.run_it()
        self.untouched();self.assertEqual(self.asked,[])
    def test_reused_process_number_is_never_ended(self):
        def ask(*_):self.running=[{**APP,"started":"Tue"}];return True
        with mock.patch.object(restart,"ask",ask):self.run_it()
        self.assertEqual(self.killed,[])
    def test_bridge_that_stays_off_is_reported(self):
        def reopen(exe):self.opened.append(exe);self.answers=[RuntimeError("not listening")]*1000
        with mock.patch.object(restart,"reopen",reopen):result=self.run_it()
        self.assertTrue(result["restarted"]);self.assertFalse(result["bridge_connected"]);self.assertIn("Start",result["instruction"])
    def test_second_open_copy_is_kept_and_the_frozen_one_still_returns(self):
        other={**APP,"pid":11};self.running=[dict(APP),other]
        def end(process):self.killed.append(process["pid"]);self.running=[other]
        with mock.patch.object(restart,"end",end):self.run_it()
        self.assertEqual((self.killed,self.opened),([10],[APP["exe"]]))
    def test_copy_the_person_opened_meanwhile_is_not_doubled(self):
        def ask(*_):self.running=[{**APP,"pid":12}];return True
        with mock.patch.object(restart,"ask",ask):self.run_it()
        self.assertEqual((self.killed,self.opened),([],[]))
    def test_only_one_question_at_a_time(self):
        def ask(*_):
            with self.assertRaisesRegex(RuntimeError,"already"):self.run_it()
            return False
        with mock.patch.object(restart,"ask",ask):self.run_it()

class Choice(unittest.TestCase):
    def test_process_is_the_one_that_runs_the_bridge(self):
        other={**APP,"pid":11}
        self.assertEqual(restart.choose([other,APP],10),APP)
        self.assertEqual(restart.choose([APP],None),APP)          # bridge versions without a process number
        for found,pid,words in (([other,APP],None,"More than one"),([other],10,"not running"),([],None,"not running")):
            with self.assertRaisesRegex(RuntimeError,words):restart.choose(found,pid)
    def test_other_maxon_programs_are_left_out(self):
        text="\n".join((" 10 Thu Dec 31 02:33:24 2026     /Applications/Maxon Cinema 4D 2027/Cinema 4D.app/Contents/MacOS/Cinema 4D",
            " 11 Thu Dec 31 02:58:43 2026     /Applications/Maxon Cinema 4D 2027/Commandline.app/Contents/MacOS/Commandline",
            " 12 Thu Dec 31 02:58:43 2026     /Applications/Maxon Cinema 4D 2027/c4dpy.app/Contents/MacOS/c4dpy",
            " 13 Thu Dec 31 00:14:15 2026     /Applications/Maxon Cinema 4D 2027/Cinema 4D.app/Contents/PlugIns/QuickLookThumbnailing.appex/Contents/MacOS/QuickLookThumbnailing"))
        self.assertEqual([(p["pid"],p["exe"],p["started"]) for p in restart.parse_ps(text)],
            [(10,"/Applications/Maxon Cinema 4D 2027/Cinema 4D.app/Contents/MacOS/Cinema 4D","Thu Dec 31 02:33:24 2026")])
    def test_windows_list_with_one_or_several_programs(self):
        one={"Id":7,"Path":"C:\\Program Files\\Maxon\\Cinema 4D.exe","Started":"638"}
        self.assertEqual(restart.parse_windows(json.dumps(one)),[{"pid":7,"exe":one["Path"],"started":"638"}])
        self.assertEqual(len(restart.parse_windows(json.dumps([one,{**one,"Id":8}]))),2);self.assertEqual(restart.parse_windows(""),[])

@unittest.skipIf(os.name=="nt","POSIX signals")
class RealProcess(unittest.TestCase):
    def test_program_that_ignores_the_polite_request_is_ended(self):
        child=subprocess.Popen([sys.executable,"-c","import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);print('ready',flush=True);time.sleep(60)"],stdout=subprocess.PIPE)
        self.addCleanup(child.kill);child.stdout.readline();process={"pid":child.pid,"exe":"x","started":"a"}
        with mock.patch.object(restart,"QUIT_SECONDS",1),mock.patch.object(restart,"processes",lambda:[process] if child.poll() is None else []):restart.end(process)
        self.assertEqual(child.wait(5),-signal.SIGKILL);child.stdout.close()

class Adapter(unittest.TestCase):
    def test_tool_is_answered_by_the_adapter_with_the_bridge_process(self):
        with tempfile.TemporaryDirectory() as folder:
            config=Path(folder)/"connection.json";config.write_text(json.dumps({"pid":42,"profile":"all"}))
            def force(ask,silent,pid,report=None):return {"restarted":True,"pid":pid,"silent":[c.__name__ for c in silent]}
            with mock.patch.object(server,"CONFIG",config),mock.patch.object(server.restart,"force_restart",force),mock.patch.object(server,"reporter",lambda:None),mock.patch.object(server,"remember_client",lambda:None),mock.patch.object(server,"invoke",side_effect=AssertionError("must not reach Cinema 4D")):
                out=asyncio.run(server.call_tool("force_restart_cinema4d",{}))
        self.assertEqual(json.loads(self.text(out)),{"restarted":True,"pid":42,"silent":["Busy","Pending"]})
    def test_profile_that_hides_the_tool_also_refuses_it(self):
        with tempfile.TemporaryDirectory() as folder:
            config=Path(folder)/"connection.json";config.write_text(json.dumps({"pid":42,"profile":"inspect","tools":["ping"]}))
            with mock.patch.object(server,"CONFIG",config),mock.patch.object(server.restart,"force_restart",side_effect=AssertionError("must not run")):
                with self.assertRaisesRegex(PermissionError,"profile"):server.restart_request(None)
    def text(self,out):return (out[0] if isinstance(out,(list,tuple)) else out.root.content[0]).text
    def test_plugin_shares_its_process_number_but_never_restarts_itself(self):
        plugin,_=fake_c4d.load()
        with tempfile.TemporaryDirectory() as folder:
            plugin.STATE_DIR=Path(folder);plugin.STATE_FILE=plugin.STATE_DIR/"connection.json";plugin.connection_file()
            self.assertEqual(json.loads(plugin.STATE_FILE.read_text())["pid"],os.getpid())
        with self.assertRaisesRegex(RuntimeError,"MCP adapter"):plugin.dispatch("force_restart_cinema4d",{})

if __name__=="__main__":unittest.main()
