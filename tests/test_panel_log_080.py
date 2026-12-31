"""Local clipboard button copies retained activity, with no empty overwrite."""
import unittest
from fake_c4d import load

class PanelLog(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=load()
        self.clip=[]
        self.c4d.CopyStringToClipboard=lambda s:self.clip.append(s)
    def test_no_empty_overwrite(self):
        self.assertFalse(self.p.copy_activity_log())
        self.assertEqual(self.clip,[])
    def test_copies_all_retained_entries(self):
        for i in range(120):self.p.activity(f"tool-{i}", "finished", 0.25, "test")
        self.assertTrue(self.p.copy_activity_log())
        self.assertEqual(len(self.clip[0].splitlines()),120)
        self.assertIn("tool-119",self.clip[0].splitlines()[0])
        self.assertIn("tool-0",self.clip[0].splitlines()[-1])
        self.assertEqual(len(self.p.panel_texts()[-1].splitlines()),100)
    def test_clipboard_failure_reported(self):
        self.p.activity("ping","done")
        self.c4d.CopyStringToClipboard=lambda _:False
        with self.assertRaises(RuntimeError):self.p.copy_activity_log()

if __name__=="__main__":unittest.main()
