"""Session-only persistent scene code permission: independent local approval."""
import unittest
from fake_c4d import load

class PersistentPermission(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=load()
        self.p.HTTP=object()
        self.p.WRITE=True
        self.p.PYTHON_ENABLED=True
        self.prompts=[]
        def dialog(text):self.prompts.append(text);return True
        self.c4d.gui.QuestionDialog=dialog
    def test_default_off_and_separate_approval(self):
        self.assertFalse(self.p.persistent_python_enabled())
        self.assertTrue(self.p.set_persistent_python(True))
        self.assertEqual(len(self.prompts),1)
        self.assertIn("reopening",self.prompts[0])
        self.assertTrue(self.p.set_persistent_python(True))
        self.assertEqual(len(self.prompts),1)
    def test_deny_without_full_access(self):
        self.p.PYTHON_ENABLED=False
        with self.assertRaises(PermissionError):self.p.set_persistent_python(True)
        self.assertFalse(self.prompts)
    def test_revocation(self):
        self.p.set_persistent_python(True)
        self.p.set_python(False)
        self.assertFalse(self.p.PERSISTENT_PYTHON)
        self.p.PYTHON_ENABLED=True
        self.p.set_persistent_python(True)
        self.p.set_write(False)
        self.assertFalse(self.p.PERSISTENT_PYTHON)
        self.assertFalse(self.p.PYTHON_ENABLED)
    def test_declined_does_not_enable(self):
        self.c4d.gui.QuestionDialog=lambda text: False
        self.assertFalse(self.p.set_persistent_python(True))
    def test_non_python_code_remains_disallowed(self):
        self.p.set_persistent_python(True)
        class Node:
            def __init__(self,name):self.name=name
            def GetTypeName(self):return self.name
            def GetType(self):return 99999
        self.assertTrue(self.p.may_edit_script_entity(Node("Python Tag")))
        self.assertFalse(self.p.may_edit_script_entity(Node("OSL Shader")))
        self.assertFalse(self.p.may_edit_script_entity(Node("COFFEE")))
if __name__=="__main__":unittest.main()
