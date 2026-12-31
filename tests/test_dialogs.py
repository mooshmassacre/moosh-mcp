"""Questions that hold Cinema 4D. No test touches a real Cinema 4D or a real window."""
import asyncio, json, re, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tests"),str(ROOT)]
import fake_c4d, restart, server

APP={"pid":10,"exe":"/Applications/Maxon/Cinema 4D.app/Contents/MacOS/Cinema 4D","started":"Mon"}
SAVE=('Save changes to the document "Can" before quitting?',["Yes","Cancel","No"])

class Screen(unittest.TestCase):
    """A Cinema 4D with the questions in self.open."""
    def setUp(self):
        self.open=[];self.pressed=[];self.stays=False;self.now=0.0
        def windows(pid):
            self.assertEqual(pid,10);found=[]
            for text,buttons in self.open:
                def press(name,text=text):
                    self.pressed.append(name)
                    if not self.stays:self.open=[q for q in self.open if q[0]!=text]
                found.append({"title":"","text":[text],"buttons":[{"name":b.rstrip("!"),"enabled":not b.endswith("!")} for b in buttons],"press":press})
            return found
        def sleep(s):self.now+=s
        for name,value in dict(windows=windows,processes=lambda:[dict(APP)],time=mock.Mock(monotonic=lambda:self.now,sleep=sleep)).items():
            p=mock.patch.object(restart,name,value);p.start();self.addCleanup(p.stop)
    def show(self,*question):
        self.open=[question];return restart.list_dialogs(10)["dialogs"][0]["dialog"]
    def refused(self,words,*args):
        with self.assertRaisesRegex(RuntimeError,words):restart.answer_dialog(*args)
        self.assertEqual(self.pressed,[])

class Reading(Screen):
    def test_question_is_shown_with_its_text_and_buttons(self):
        self.open=[SAVE];answer=restart.list_dialogs(10);d=answer["dialogs"][0]
        self.assertEqual((d["text"],d["buttons"]),(SAVE[0],SAVE[1]));json.dumps(answer)
        self.assertEqual(d["dialog"],restart.list_dialogs(10)["dialogs"][0]["dialog"])
    def test_nothing_open_says_what_else_it_could_be(self):
        answer=restart.list_dialogs(10);self.assertEqual(answer["dialogs"],[]);self.assertIn("system",answer["instruction"])
    def test_old_process_number_does_not_hide_the_open_program(self):
        self.open=[SAVE];self.assertEqual(len(restart.list_dialogs(99)["dialogs"]),1)
    def test_short_sentence_for_other_messages(self):
        self.assertEqual(restart.waiting_question(10),"")
        self.open=[SAVE];text=restart.waiting_question(10)
        for part in (SAVE[0],"Yes, Cancel, No","answer_dialog"):self.assertIn(part,text)
    def test_sentence_is_empty_when_the_screen_cannot_be_read(self):
        with mock.patch.object(restart,"windows",side_effect=RuntimeError("no permission")):self.assertEqual(restart.waiting_question(10),"")

class Answering(Screen):
    def test_cancel_needs_no_decision(self):
        answer=restart.answer_dialog(self.show(*SAVE),"Cancel",False,10)
        self.assertEqual(self.pressed,["Cancel"]);self.assertTrue(answer["closed"])
    def test_spaces_around_a_name_do_not_matter(self):
        """Cinema 4D writes " Cancel "."""
        shown=self.show(SAVE[0],["Yes"," Cancel ","No"]);self.assertEqual(restart.list_dialogs(10)["dialogs"][0]["buttons"],SAVE[1])
        restart.answer_dialog(shown,"Cancel",False,10);self.assertEqual(self.pressed,[" Cancel "])
    def test_single_button_needs_no_decision(self):
        restart.answer_dialog(self.show("The texture was not found.",["OK"]),"OK",False,10);self.assertEqual(self.pressed,["OK"])
    def test_other_buttons_belong_to_the_person(self):
        shown=self.show(*SAVE)
        for button in ("Yes","No"):self.refused("person.*Save changes",shown,button,False,10)
    def test_button_the_person_chose_is_pressed(self):
        answer=restart.answer_dialog(self.show(*SAVE),"no",True,10)
        self.assertEqual(self.pressed,["No"]);self.assertEqual((answer["pressed"],answer["closed"],answer["dialogs"]),("No",True,[]))
    def test_another_question_is_never_answered_instead(self):
        shown=self.show(*SAVE);self.open=[("Delete all files?",["Yes","Cancel","No"])];self.refused("changed",shown,"Yes",True,10)
    def test_question_that_is_gone(self):
        shown=self.show(*SAVE);self.open=[];self.refused("no longer",shown,"Yes",True,10)
    def test_unknown_and_disabled_buttons(self):
        self.refused("Yes, Cancel, No",self.show(*SAVE),"Maybe",True,10)
        self.refused("disabled",self.show("Ready?",["Yes!","Cancel"]),"Yes",True,10)
    def test_permissions_for_the_client_stay_with_the_person(self):
        shown=self.show("Enable FULL Python? Any local MCP client can run it.",["Yes","No"])
        for button in ("Yes","No"):self.refused("only the person",shown,button,True,10)
    def test_question_that_stays_is_reported(self):
        self.stays=True;answer=restart.answer_dialog(self.show(*SAVE),"Yes",True,10)
        self.assertFalse(answer["closed"]);self.assertEqual(self.pressed,["Yes"])
    def test_next_question_is_returned(self):
        shown=self.show(*SAVE);self.open.append(('Save changes to the document "B" before quitting?',SAVE[1]))
        answer=restart.answer_dialog(shown,"Yes",True,10);self.assertTrue(answer["closed"]);self.assertIn('"B"',answer["dialogs"][0]["text"])

class Frozen(Screen):
    def test_program_that_waits_for_an_answer_is_not_forced_to_quit(self):
        self.open=[SAVE]
        def call(name,args,rid=None,timeout=12):self.now+=8;raise server.Busy("busy")
        with mock.patch.object(restart,"ask",side_effect=AssertionError("no question")),mock.patch.object(restart,"end",side_effect=AssertionError("not ended")):
            with self.assertRaisesRegex(RuntimeError,"not frozen.*Save changes"):restart.force_restart(call,(server.Busy,server.Pending),10)
        self.assertLess(self.now,10)

class Waiting(Screen):
    """A call that opened a question, or arrived behind one."""
    def run_call(self,name,states):
        states=iter(states)
        def post(tool,args,rid=None,timeout=12):
            if tool!="get_request_status":raise server.Pending("timed out")
            return next(states)
        clock=mock.Mock(monotonic=lambda:self.now,sleep=lambda s:setattr(self,"now",self.now+s))
        with mock.patch.object(server,"post",post),mock.patch.object(server,"time",clock),mock.patch.object(server,"bridge_process",lambda:10):return server.invoke(name,{},"r1")
    def test_call_behind_a_question_returns_early(self):
        self.open=[SAVE]
        with self.assertRaisesRegex(RuntimeError,"Save changes.*r1"):self.run_call("open_document",[{"state":"running","elapsed_seconds":1}]*1000)
        self.assertLess(self.now,10)
    def test_call_without_a_question_goes_on(self):
        states=[{"state":"running","elapsed_seconds":1}]*40+[{"state":"finished","result":7}];self.assertEqual(self.run_call("open_document",states),7)
    def test_question_meant_for_the_person_is_waited_for(self):
        self.open=[("An MCP client asks to restart Cinema 4D.",["Yes","No"])]
        states=[{"state":"running","elapsed_seconds":1}]*40+[{"state":"finished","result":7}];self.assertEqual(self.run_call("restart_cinema4d",states),7)
    def test_busy_names_the_question(self):
        self.open=[SAVE]
        with mock.patch.object(server,"post",side_effect=server.Busy("Cinema 4D is busy")),mock.patch.object(server,"bridge_process",lambda:10):
            with self.assertRaisesRegex(server.Busy,"Save changes"):server.invoke("ping",{})

class Adapter(Screen):
    def call(self,name,args,tools=None):
        with tempfile.TemporaryDirectory() as folder:
            config=Path(folder)/"connection.json";config.write_text(json.dumps({"pid":10,"profile":"inspect" if tools else "all","tools":tools}))
            with mock.patch.object(server,"CONFIG",config),mock.patch.object(server,"reporter",lambda:None),mock.patch.object(server,"remember_client",lambda:None):
                return json.loads(asyncio.run(server.run_tool(name,args))[0].text)
    def test_both_tools_work_without_the_bridge(self):
        self.open=[SAVE];shown=self.call("list_dialogs",{})["dialogs"][0]["dialog"]
        self.assertTrue(self.call("answer_dialog",{"dialog":shown,"button":"Cancel","request_id":"12345678"})["closed"])
    def test_profile_that_hides_a_tool_also_refuses_it(self):
        with self.assertRaisesRegex(PermissionError,"profile"):self.call("answer_dialog",{"dialog":"x","button":"Cancel"},["ping"])
    def test_plugin_does_not_answer_questions(self):
        plugin,_=fake_c4d.load()
        for name in ("list_dialogs","answer_dialog"):
            with self.assertRaisesRegex(RuntimeError,"MCP adapter"):plugin.dispatch(name,{})

class System(unittest.TestCase):
    def test_every_permission_question_of_the_plugin_names_mcp(self):
        """answer_dialog recognises them by that word."""
        plugin,c4d=fake_c4d.load();source=(ROOT/"plugin/Moosh MCP/moosh_bridge.pyp").read_text(encoding="utf-8")
        calls=re.findall(r"(?:QuestionDialog\(|MessageDialog\((?=[^\n]*GEMB_YESNO))\s*(?:f)?([^\n]*(?:\n\s+f?\"[^\n]*)*)",source);self.assertGreater(len(calls),6)
        for text in calls:
            if text.startswith(("message","update_question")):continue   # checked below
            self.assertIn("MCP",text)
        self.assertIn("MCP",plugin.update_question({"latest":"1.0.0","current":"0.9.0","commit":"abcdef0123","notes":["x"]}))
        self.assertRegex(source,r"message=\(f?\"[^\n]*MCP")
    def test_windows_answer(self):
        one={"Title":"Cinema 4D","Text":["Save?"],"Buttons":[{"Name":"Yes","Enabled":True}]}
        for text in (json.dumps(one),json.dumps([one])):
            self.assertEqual(restart.parse_dialogs(text),[{"title":"Cinema 4D","text":["Save?"],"buttons":[{"name":"Yes","enabled":True}]}])
        self.assertEqual(restart.parse_dialogs(""),[])

if __name__=="__main__":unittest.main()
