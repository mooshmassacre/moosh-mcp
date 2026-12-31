"""After an update: restart now or later, and never lose unsaved projects."""
import tempfile, unittest
from pathlib import Path
from fake_c4d import load

class Project:
    def __init__(self,name,changed=True,saves=True):self.name=name;self.changed=changed;self.saves=saves
    def GetDocumentName(self):return self.name
    def GetDocumentPath(self):return ""
    def GetChanged(self):return self.changed

class Restart(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=load();self.projects=[];self.active=None;self.restarts=0;self.saved=[];self.messages=[];self.asked=[]
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup);self.p.STATE_DIR=Path(folder.name)/"state"
        self.p.docs=lambda:list(self.projects)
        def activate(doc):self.active=doc
        self.c4d.documents.GetActiveDocument=lambda:self.active
        self.c4d.documents.SetActiveDocument=activate
        def save(command):
            self.assertEqual(command,self.p.SAVE_COMMAND)
            if self.active.saves:self.active.changed=False;self.saved.append(self.active.name)
        self.c4d.CallCommand=save
        def restart():self.restarts+=1;return True
        self.c4d.RestartMe=restart
        self.now=True;self.answers={}
        self.c4d.gui.QuestionDialog=lambda text:self.asked.append(text) or self.now
        def message(text,kind=None):
            if kind!=self.c4d.GEMB_YESNOCANCEL:self.messages.append(text);return None
            name=next(n for n in self.answers if f'"{n}"' in text);self.asked.append(name)
            return self.answers[name]
        self.c4d.gui.MessageDialog=message
        self.p.UPDATE.update(state="updated",text="Updated to 0.9.0.",restart_asked=False)
        self.yes,self.no,self.cancel=self.c4d.GEMB_R_YES,self.c4d.GEMB_R_NO,self.c4d.GEMB_R_CANCEL

    def open(self,*projects):self.projects=list(projects);self.active=projects[0]

    def test_later_keeps_cinema_running_and_says_when_it_applies(self):
        self.open(Project("a"));self.now=False
        self.assertFalse(self.p.offer_restart())
        self.assertEqual((self.restarts,self.saved),(0,[]))
        self.assertIn("next time Cinema 4D opens",self.p.UPDATE["text"])
    def test_saved_projects_restart_without_a_save_question(self):
        self.open(Project("a",changed=False))
        self.assertTrue(self.p.offer_restart())
        self.assertEqual((self.restarts,len(self.asked)),(1,1))
    def test_saves_only_the_projects_answered_with_yes(self):
        self.open(Project("a"),Project("b"),Project("c",changed=False));self.answers={"a":self.yes,"b":self.no}
        self.assertTrue(self.p.offer_restart())
        self.assertEqual((self.saved,self.restarts),(["a"],1))
    def test_cancel_saves_nothing_and_does_not_restart(self):
        self.open(Project("a"),Project("b"));self.answers={"a":self.yes,"b":self.cancel}
        self.assertFalse(self.p.offer_restart())
        self.assertEqual((self.saved,self.restarts),([],0))
    def test_failed_or_cancelled_save_stops_the_restart(self):
        self.open(Project("b",changed=False),Project("a",saves=False));first=self.active;self.answers={"a":self.yes}
        self.assertFalse(self.p.offer_restart())
        self.assertEqual(self.restarts,0);self.assertIn("a",self.messages[0]);self.assertIs(self.active,first)
    def test_running_render_is_not_interrupted(self):
        self.open(Project("a",changed=False));self.p.RENDER_JOBS["r"]={"state":"running"}
        self.assertFalse(self.p.offer_restart())
        self.assertEqual(self.restarts,0);self.assertIn("render",self.messages[0].lower())
    def test_refused_restart_is_reported(self):
        self.open(Project("a",changed=False));self.c4d.RestartMe=lambda:False
        self.assertFalse(self.p.offer_restart());self.assertIn("by hand",self.messages[0])
    def test_asks_by_itself_only_once_per_update(self):
        self.assertTrue(self.p.restart_due());self.now=False;self.open(Project("a"));self.p.offer_restart()
        self.assertFalse(self.p.restart_due())
        self.p.UPDATE.update(state="current",restart_asked=False);self.assertFalse(self.p.restart_due())

if __name__=="__main__":unittest.main()
