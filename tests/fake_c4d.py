"""Minimal stand-in for the c4d module, so the bridge logic can be tested without Cinema 4D."""
import importlib.machinery, importlib.util, sys, tempfile, types, zlib
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import restart
restart.windows=lambda pid:[]   # no test looks at the questions of a real Cinema 4D
class Module(types.ModuleType):
    """Unknown names become stable integers, like the constants of the real module."""
    def __getattr__(self,name):
        if name.startswith("__"):raise AttributeError(name)
        value=zlib.crc32(name.encode())&0x7FFFFFFF
        setattr(self,name,value);return value
def cls(name,base=object):return type(name,(base,),{})
class Node:
    kind=1
    def __init__(self,name=""):self.name=name;self.children=[];self.parent=None;self.doc=None
    def GetName(self):return self.name
    def GetType(self):return self.kind
    def GetTypeName(self):return "Node"
    def GetDocument(self):return self.doc
    def IsAlive(self):return True
    def FindUniqueID(self,_):return self.name.encode()
    def _near(self,step):
        family=self.parent.children if self.parent else (self.doc.objects if self.doc else [self])
        i=family.index(self)+step
        return family[i] if 0<=i<len(family) else None
    def GetNext(self):return self._near(1)
    def GetDown(self):return self.children[0] if self.children else None
    def GetTags(self):return []
    def GetFirstShader(self):return None
    def GetCache(self):return None
    def GetDeformCache(self):return None
class RenderData(Node):
    """Its container is the only value here that an undo puts back."""
    def __init__(self):super().__init__("render data");self.data={}
    def GetDataInstance(self):return self
    def __getitem__(self,key):return self.data.get(key)
    def __setitem__(self,key,value):self.data[key]=value
    def GetClone(self):
        twin=RenderData();twin.doc=self.doc;twin.data=dict(self.data);return twin
    def SetName(self,name):self.name=name
    def SetString(self,key,value):self.data[key]=value
    def GetString(self,key):return self.data.get(key,"")
class Document:
    """Records undo steps the way the bridge is expected to use them."""
    def __init__(self):self.objects=[];self.steps=[];self.undone=[];self.open=None;self.dirty=0;self.rd=RenderData();self.rd.doc=self;self.before=[]
    def StartUndo(self):assert self.open is None;self.open=[]
    def AddUndo(self,kind,obj):
        if not self.open:self.before.append(dict(self.rd.data))
        self.open.append((kind,obj))
    def EndUndo(self):
        if self.open:self.steps.append(self.open)   # Cinema 4D records no empty step
        self.open=None
    def _swap(self,source,target):
        step=source.pop();data=self.before.pop() if source is self.steps else step[1]
        step=step if source is self.steps else step[0]
        if target is self.undone:target.append((step,self.rd.data))
        else:target.append(step);self.before.append(self.rd.data)
        self.rd.data=data;return True
    def DoUndo(self):return self._swap(self.steps,self.undone)
    def DoRedo(self):return self._swap(self.undone,self.steps)
    def user_step(self,name):
        """An action the person takes in Cinema 4D."""
        self.StartUndo();self.AddUndo("user",name);self.EndUndo();self.dirty+=1
    def SetChanged(self):self.changed=True
    def GetActiveRenderData(self):return self.rd
    def GetActiveObject(self):return None
    def GetFirstObject(self):return self.objects[0] if self.objects else None
    def GetMaterials(self):return []
    def GetLayerObjectRoot(self):return Node()
    def GetFirstRenderData(self):return None
    def GetTakeData(self):return None
    def GetDirty(self,_):return self.dirty

def load():
    """Import a fresh copy of the plugin against the fake module."""
    c4d=Module("c4d")
    for n in ("Vector","Matrix","BaseTime","InExcludeData","BaseList2D","BaseMaterial","BaseTag","BaseContainer"):setattr(c4d,n,cls(n))
    c4d.BaseObject=Node
    c4d.PolygonObject=cls("PolygonObject",Node)
    c4d.document=Document()
    c4d.wakeups=0
    def wake(_):c4d.wakeups+=1
    c4d.SpecialEventAdd=wake
    for n in ("EventAdd","StopAllThreads"):setattr(c4d,n,lambda *a:None)
    c4d.CheckIsRunning=lambda _:False
    c4d.GetC4DVersion=lambda:2027101
    for sub in ("plugins","gui","documents","bitmaps","storage","utils","modules"):
        m=Module("c4d."+sub);setattr(c4d,sub,m);sys.modules["c4d."+sub]=m
    c4d.plugins.MessageData=cls("MessageData");c4d.plugins.CommandData=cls("CommandData")
    c4d.gui.GeDialog=cls("GeDialog");c4d.gui.GeUserArea=cls("GeUserArea")
    c4d.gui.GetInputState=lambda *a:False
    for n in ("StatusSetText","StatusSetBar","StatusClear"):setattr(c4d.gui,n,lambda *a:None)
    c4d.documents.GetActiveDocument=lambda:c4d.document
    c4d.documents.GetFirstDocument=lambda:None
    c4d.documents.LayerObject=cls("LayerObject")
    sys.modules["c4d"]=c4d;sys.modules["maxon"]=Module("maxon")
    loader=importlib.machinery.SourceFileLoader("moosh_bridge",str(ROOT/"plugin/Moosh MCP/moosh_bridge.pyp"))
    plugin=importlib.util.module_from_spec(importlib.util.spec_from_loader("moosh_bridge",loader))
    loader.exec_module(plugin)
    folder=tempfile.TemporaryDirectory();plugin.test_folder=folder   # never the folder of a real bridge
    plugin.STATE_DIR=Path(folder.name)/"state";plugin.STATE_FILE=plugin.STATE_DIR/"connection.json"
    return plugin,c4d
