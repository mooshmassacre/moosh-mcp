"""Offline contracts for Asset Browser metadata and publication; no C4D or database."""
import sys
import types
import unittest
from unittest.mock import patch

from fake_c4d import load


class AssetType:
    def __init__(self,name):self.name=name
    def GetId(self):return self.name


class Metadata(dict):
    def Get(self,key):return self.get(key)


class Asset:
    def __init__(self,aid,label,kind="file",metadata=None,url=None):
        self.aid=aid;self.label=label;self.kind=kind;self.metadata=Metadata(metadata or {});self.url=url
    def GetId(self):return self.aid
    def GetMetaString(self,*args):return self.label
    def GetMetaData(self):return self.metadata
    def GetTypeId(self):return self.kind
    def GetVersion(self):return "v1"


class Repository:
    def __init__(self,assets):self.assets=list(assets);self.stored=[];self.writable=True
    def FindAssets(self,kind,aid,version,mode,callback):
        for a in self.assets:
            if a.kind==kind and not callback(a):return False
        return True
    def FindLatestAsset(self,kind,aid,version,mode):
        if hasattr(kind,"GetId"):kind=kind.GetId()
        return next((a for a in self.assets if a.kind==kind and a.aid==aid),None)
    def IsWritable(self):return self.writable


class TestAssetBrowser(unittest.TestCase):
    def setUp(self):
        self.plugin,self.c4d=load()
        self.maxon=sys.modules["maxon"]
        ns=types.SimpleNamespace
        self.maxon.Id=lambda s="":s
        self.maxon.AssetTypes=ns(**{n:(lambda n=n:AssetType(n.casefold())) for n in
                                  ["File","Category","Keyword","NodeTemplate"]})
        self.maxon.ASSETMETADATA=ns(SubType="SubType",Category="Category",
            Keywords="Keywords",UserKeywords="UserKeywords",
            **{"SubType_ENUM_"+v:k for k,v in self.plugin.ASSET_SUBTYPE_NAMES.items()})
        self.maxon.OBJECT=ns(BASE=ns(NAME="Name"))
        self.maxon.ASSET_FIND_MODE=ns(LATEST=1)
        self.maxon.Resource=ns(GetCurrentLanguage=lambda:"en")
        self.repo=Repository([
            Asset("c1","Surface","category"),
            Asset("c2","Stone","category",{"Category":"c1"}),
            Asset("k1","Rock","keyword"),
            Asset("k2","Wet","keyword"),
            Asset("image1","Stone Rock",metadata={"SubType":"image","Category":"c2","Keywords":["k1"]},url="asset:///image1"),
            Asset("mat1","Stone",metadata={"SubType":"material","Category":"c2","Keywords":["k1"],"UserKeywords":["k2"]},url="asset:///mat1"),
            Asset("mat2","Stone Polished",metadata={"SubType":"material","Category":"c2","Keywords":["k1"]},url="https://secret@example.invalid/a"),
            Asset("file1","Stone Notes",metadata={"Category":"c2"}),
            Asset("obj1","Stone Table",metadata={"SubType":"object","Category":"c2"}),
            Asset("node1","Color Mix","nodetemplate"),
        ])
        self.maxon.AssetInterface=ns(GetUserPrefsRepository=lambda:self.repo,
            GetAssetUrl=lambda asset,latest:asset.url or "asset:///"+asset.aid,
            MakeUuid=lambda kind,compact:"uuid-"+kind)
        self.maxon.StoreAssetStruct=lambda cat,store,lookup:(cat,store,lookup)
        self.maxon.AssetMetaData=dict
        def create(doc,item,store,uid,name,version,metadata,add_dependencies):
            self.repo.stored.append((doc,item,store,uid,name,version,metadata,add_dependencies))
            asset=Asset(uid,name,metadata={"SubType":"material","Category":store[0]})
            self.repo.assets.append(asset);return asset
        self.maxon.AssetCreationInterface=ns(CreateMaterialAsset=create)
        # Mock C4D document binding/identity as required by publication.
        self.c4d.document.GetFirstMaterial=lambda:None
        self.c4d.gui.QuestionDialog=lambda message:True

    def test_all_words_and_filters(self):
        r=self.plugin.asset_search("stone wet",10,asset_type="material",category="Surface/Stone",
                                   keywords=["k1"],semantic=True)
        self.assertEqual([x["asset_id"] for x in r["assets"]],["mat1"])
        self.assertEqual(r["ranking"],"lexical_all_words")
        self.assertTrue(r["semantic_requested"])
        self.assertIn("lexical metadata ranking",r["note"].lower())
        self.assertTrue(r["search_complete"])
        self.assertEqual(r["assets"][0]["category_path"],["Surface","Stone"])
        self.assertEqual(r["assets"][0]["keywords"],["Rock","Wet"])
        self.assertEqual(r["assets"][0]["url"],"asset:///mat1")

    def test_exact_name_rank_and_bounded_results(self):
        r=self.plugin.asset_search("stone",1,asset_type="material")
        self.assertEqual(r["assets"][0]["asset_id"],"mat1")
        self.assertTrue(r["bounded"])
        self.assertTrue(r["search_complete"])
        self.assertEqual(r["matched"],2)

    def test_type_alias_plain_file_and_asset_urls(self):
        self.assertEqual(self.plugin.asset_search("stone",10,asset_type="texture")["assets"][0]["asset_id"],"image1")
        self.assertEqual(self.plugin.asset_search("stone",10,asset_type="model")["assets"][0]["asset_id"],"obj1")
        self.assertEqual([r["asset_id"] for r in self.plugin.asset_search("stone",10,asset_type="file")["assets"]],["file1"])
        self.assertNotIn("url",self.plugin.asset_search("polished",10)["assets"][0])

    def test_node_search_compatible_and_requires_narrowing(self):
        self.assertEqual(self.plugin.asset_search("color",10,node=True)["assets"][0]["asset_id"],"node1")
        with self.assertRaisesRegex(ValueError,"search term"):self.plugin.asset_search("",10)

    def test_no_matches_and_filtered_only_search(self):
        self.assertEqual(self.plugin.asset_search("missing",10)["assets"],[])
        self.assertEqual([r["asset_id"] for r in self.plugin.asset_search("",10,asset_type="object")["assets"]],["obj1"])

    def test_publish_require_explicit_approval(self):
        with self.assertRaises(PermissionError):
            self.plugin.publish_scene_asset(self.c4d.document,{"id":"unused","name":"A","confirm":False,"user_created":True})
        self.assertEqual(self.repo.stored,[])

    def test_publication_local_new_identifier_and_no_external_repository(self):
        obj=self.c4d.BaseMaterial()
        obj.GetType=lambda:1
        obj.GetTypeName=lambda:"Material"
        obj.GetName=lambda:"Source Material"
        obj.GetDocument=lambda:self.c4d.document
        obj.GetDocument=lambda:self.c4d.document
        with patch.object(self.plugin,"resolve",return_value=obj):
            result=self.plugin.publish_scene_asset(self.c4d.document,{"id":"mat","name":"Local","confirm":True,"user_created":True,"category_id":"c2"})
        self.assertTrue(result["published"])
        self.assertEqual(result["repository"],"user_preferences_local")
        self.assertFalse(result["undoable"])
        self.assertEqual(result["asset_id"],"uuid-moosh_material")
        self.assertEqual(self.repo.stored[0][2],("c2",self.repo,self.repo))
        self.assertFalse(self.repo.stored[0][-1])

    def test_publish_unknown_category_and_readonly(self):
        obj=self.c4d.BaseMaterial()
        obj.GetType=lambda:1
        obj.GetTypeName=lambda:"Material"
        obj.GetName=lambda:"Source Material"
        obj.GetDocument=lambda:self.c4d.document
        params={"id":"mat","name":"Local","confirm":True,"user_created":True,"category_id":"not-found"}
        with patch.object(self.plugin,"resolve",return_value=obj):
            with self.assertRaisesRegex(ValueError,"category"):self.plugin.publish_scene_asset(self.c4d.document,params)
            self.repo.writable=False
            with self.assertRaisesRegex(RuntimeError,"read-only"):self.plugin.publish_scene_asset(self.c4d.document,params)
        self.assertEqual(self.repo.stored,[])

    def test_owner_declines_dialog_and_no_write(self):
        self.c4d.gui.QuestionDialog=lambda message:False
        obj=self.c4d.BaseMaterial()
        obj.GetType=lambda:1
        obj.GetTypeName=lambda:"Material"
        obj.GetName=lambda:"Source Material"
        obj.GetDocument=lambda:self.c4d.document
        with patch.object(self.plugin,"resolve",return_value=obj):
            with self.assertRaisesRegex(PermissionError,"Owner declined"):
                self.plugin.publish_scene_asset(self.c4d.document,{"id":"mat","name":"Local","confirm":True,"user_created":True})
        self.assertEqual(self.repo.stored,[])

    def test_insert_rejects_media_and_untrusted(self):
        self.maxon.AssetManagerInterface=types.SimpleNamespace(LoadAssets=lambda *_:self.fail("unexpected loading"))
        for p in ({"asset_id":"mat1","trusted":False},{"asset_id":"image1","trusted":True}):
            with self.assertRaises(ValueError):
                self.plugin.insert_scene_asset(self.c4d.document,p)

    def test_insert_returns_new_scene_handles(self):
        class Node:
            def __init__(self,name):self.name=name
            def GetName(self):return self.name
            def GetType(self):return 1
            def GetTypeName(self):return "MockObject"
            def GetUp(self):return None
            def GetTags(self):return []
            def FindUniqueID(self,unused):return self.name.encode()
        old=Node("Existing");new=Node("Inserted");mat=Node("Inserted Material")
        state=[([old],[]),([old,new],[mat])]
        self.maxon.AssetManagerInterface=types.SimpleNamespace(LoadAssets=lambda *_:True)
        with patch.object(self.plugin,"scene_assets_snapshot",side_effect=state):
            out=self.plugin.insert_scene_asset(self.c4d.document,{"asset_id":"obj1","trusted":True})
        self.assertEqual(out["objects_count"],1)
        self.assertEqual(out["materials_count"],1)
        self.assertEqual(out["objects"][0]["name"],"Inserted")
        self.assertEqual(out["materials"][0]["name"],"Inserted Material")
        self.assertTrue(out["objects"][0]["id"])


if __name__=="__main__":unittest.main()
