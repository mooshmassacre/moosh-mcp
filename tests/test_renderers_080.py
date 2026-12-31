"""Read-only renderer discovery without assumptions about third-party IDs."""
import unittest
from fake_c4d import load

class FakePlugin:
    def __init__(self,id,name):self.id,self.name=id,name
    def GetID(self):return self.id
    def GetName(self):return self.name

class RendererDiscovery(unittest.TestCase):
    def setUp(self):
        self.bridge,self.c4d=load()
        self.c4d.document.GetActiveRenderData=lambda:{self.c4d.RDATA_RENDERENGINE:900001}
        self.c4d.plugins.FindPlugin=lambda id,kind: FakePlugin(id,"Octane Renderer")
        self.c4d.plugins.FilterPluginList=lambda kind,visible: {
            self.c4d.PLUGINTYPE_VIDEOPOST:[FakePlugin(900001,"Octane Renderer"),FakePlugin(900002,"Redshift Renderer"),FakePlugin(900003,"Other post")],
            self.c4d.PLUGINTYPE_MATERIAL:[FakePlugin(900004,"Octane Universal Material")],
        }.get(kind,[])
    def test_discovered_ids(self):
        info=self.bridge.renderer_capabilities(self.c4d.document)
        self.assertEqual(info["active"],{"id":900001,"name":"Octane Renderer"})
        self.assertEqual(info["renderer_registrations"]["octane"]["detected"],True)
        self.assertEqual({x["id"] for x in info["renderer_registrations"]["octane"]["plugins"]},{900001,900004})
        self.assertIn("not a license",info["note"])
    def test_octane_renderer_choice(self):
        self.assertEqual(self.bridge.octane_renderer_id(self.c4d.document),900001)
    def test_absent(self):
        self.c4d.plugins.FilterPluginList=lambda *a:[]
        self.assertFalse(self.bridge.renderer_capabilities(self.c4d.document)["renderer_registrations"]["redshift"]["detected"])
        self.assertIsNone(self.bridge.octane_renderer_id(self.c4d.document))
    def test_failed_kind(self):
        def bad(*a):raise RuntimeError()
        self.c4d.plugins.FilterPluginList=bad
        self.assertTrue(self.bridge.renderer_capabilities(self.c4d.document)["issues"])

if __name__=="__main__":unittest.main()
