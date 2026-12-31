"""The bridge starts together with Cinema 4D, unless the person turned that off."""
import tempfile
import unittest
from pathlib import Path
from fake_c4d import load

class AutoStart(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.p,self.c4d=load();self.p.STATE_DIR=Path(temp.name);self.p.STATE_FILE=self.p.STATE_DIR/"connection.json"
        self.starts=0
        def start():self.starts+=1;return True
        self.p.start=start
        self.version=self.c4d.VERSIONTYPE_CINEMA4D;self.c4d.GeGetVersionType=lambda:self.version
    def launch(self):return self.p.PluginMessage(self.c4d.C4DPL_PROGRAM_STARTED,None)

    def test_starts_with_cinema_by_default(self):
        self.assertTrue(self.launch());self.assertEqual(self.starts,1)
    def test_choice_is_remembered(self):
        self.p.auto_start(False);self.launch();self.assertEqual(self.starts,0)
        self.p.auto_start(True);self.launch();self.assertEqual(self.starts,1)
    def test_only_the_launch_message_starts_it(self):
        self.p.PluginMessage(self.c4d.C4DPL_INIT_SYS,None);self.assertEqual(self.starts,0)
    def test_windowless_cinema_does_not_take_the_port(self):
        for name in ("COMMANDLINE","TEAMRENDER_CLIENT","TEAMRENDER_SERVER","CPYTHON3"):
            self.version=getattr(self.c4d,"VERSIONTYPE_"+name);self.launch()
        self.assertEqual(self.starts,0)
    def test_unreadable_setting_means_on(self):
        (self.p.STATE_DIR/"auto-start.json").write_text("{broken",encoding="utf-8")
        self.assertTrue(self.p.auto_start())

if __name__=="__main__":unittest.main()
