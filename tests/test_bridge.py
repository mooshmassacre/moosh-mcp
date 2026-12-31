"""Bridge logic, HTTP transport and MCP adapter, end to end but without Cinema 4D."""
import asyncio, base64, json, os, shutil, socket, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
import fake_c4d, install, server, update

def free_port():
    with socket.socket() as s:s.bind(("127.0.0.1",0));return s.getsockname()[1]

class Base(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=fake_c4d.load()
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.p.STATE_DIR=Path(self.temp.name)/"state";self.p.STATE_FILE=self.p.STATE_DIR/"connection.json"
        p=mock.patch.object(server.restart,"STATE",self.p.STATE_DIR);p.start();self.addCleanup(p.stop)

class Logic(Base):
    def test_validation(self):
        schema={t["name"]:t["inputSchema"] for t in self.p.CATALOG}
        self.p.validate(schema["create_entity"],{"kind":"cube","name":"A","position":[0,1,2.5]})
        for args in ({"kind":"nope","name":"A"},{"kind":"cube"},{"kind":"cube","name":1},{"kind":"cube","name":"A","x":1},{"kind":"cube","name":"A","position":[1,2]},{"kind":"cube","name":"A","position":[1,2,float("nan")]}):
            with self.assertRaises(ValueError,msg=args):self.p.validate(schema["create_entity"],args)
        with self.assertRaises(ValueError):self.p.validate(schema["remove_entity"],{"id":"a","confirm":False})
        self.p.validate(schema["move_in_hierarchy"],{"id":"a","parent":None})
    def test_references(self):
        done=[{"id":"abc","list":[{"id":"z"}]}]
        self.assertEqual(self.p.resolve_refs({"a":"$0.id","b":["$0.list.0.id","cost $0.id"]},done),{"a":"abc","b":["z","cost $0.id"]})
        for bad in ("$1.id","$0.nope","$0.list.7"):
            with self.assertRaises(ValueError):self.p.resolve_refs(bad,done)
    def test_hierarchy_is_preorder_and_survives_depth(self):
        doc=self.c4d.document;root=fake_c4d.Node("0");root.doc=doc;doc.objects=[root];node=root
        for i in range(1,5000):child=fake_c4d.Node(str(i));child.parent=node;node.children=[child];node=child
        sibling=fake_c4d.Node("last");sibling.doc=doc;doc.objects.append(sibling)
        seen=[(o.GetName(),d) for o,_,d in self.p.hierarchy(root)]
        self.assertEqual((len(seen),seen[4999],seen[-1]),(5001,("4999",4999),("last",0)))
    def test_handles_are_stable_and_distinct(self):
        a,b=fake_c4d.Node("same"),fake_c4d.Node("same")
        self.assertEqual(self.p.handle(a),self.p.handle(a));self.assertNotEqual(self.p.handle(a),self.p.handle(b))
    def test_batch_is_one_undo_step(self):
        self.p.WRITE=True;seen=[]
        with mock.patch.object(self.p,"dispatch",lambda n,a:(seen.append(a),self.p.change(self.c4d.document,"obj",lambda:{"id":"h"}))[1]):
            out=self.p.apply_edits([{"name":"create_entity","arguments":{"kind":"null","name":"A"}},{"name":"set_transform","arguments":{"id":"$0.id"}}])
        self.assertEqual((out["applied"],seen[1]["id"],len(self.c4d.document.steps),self.p.BATCHING),(2,"h",1,False))
    def test_failed_batch_undoes_only_itself(self):
        self.p.WRITE=True;doc=self.c4d.document;doc.steps=["user edit"]
        def dispatch(name,args):raise ValueError("boom")   # fails before any change of its own
        with mock.patch.object(self.p,"dispatch",dispatch),self.assertRaisesRegex(RuntimeError,"Edit 0 .*boom.*rolled back"):
            self.p.apply_edits([{"name":"create_entity","arguments":{"kind":"null","name":"A"}}])
        self.assertEqual((doc.steps,self.p.BATCHING),(["user edit"],False))
    def test_batch_refuses_other_tools(self):
        for name in ("exec_python","start_render","apply_edits","new_document","undo"):
            with self.assertRaisesRegex(ValueError,"Not allowed"):self.p.apply_edits([{"name":name,"arguments":{}}])
    def script(self,code,cancel=False):
        self.p.PYTHON_ENABLED=True
        jid=self.p.enqueue_python(code)["job_id"];queued=self.p.PYTHON_QUEUE.get_nowait()
        if cancel:self.p.PYTHON_JOBS[jid]["cancel_requested"]=True
        self.p.run_python_job(*queued);return self.p.python_status(jid)
    def test_scripts(self):
        ok=self.script("print('hi');progress(.4,'half');result=[1,2]")
        self.assertEqual((ok["state"],ok["stdout"],ok["message"],ok["result"]),("finished","hi\n","half",[1,2]))
        bad=self.script("print('before');1/0")
        self.assertEqual((bad["state"],bad["stdout"]),("error","before\n"));self.assertIn("ZeroDivisionError",bad["error"])
        self.assertEqual(self.script("import sys;sys.exit()")["state"],"error")
        self.assertTrue(self.script("print('x'*70000)")["truncated"])
        stopped=self.script("try:\n progress(.1)\nexcept Exception:pass\nprint('no')",cancel=True)
        self.assertEqual((stopped["state"],stopped["stdout"]),("cancelled",""))
    def test_scripts_need_permission(self):
        with self.assertRaises(PermissionError):self.p.enqueue_python("1")
    def test_cancelled_pending_script_never_runs(self):
        self.p.PYTHON_ENABLED=True
        jid=self.p.enqueue_python("raise SystemError")["job_id"];self.p.cancel_python(jid)
        second=self.p.enqueue_python("result=1")["job_id"]
        self.p.run_python_job(*self.p.PYTHON_QUEUE.get_nowait())
        self.assertEqual((self.p.python_status(jid)["state"],self.p.python_status(second)["state"]),("cancelled","finished"))
    def test_render_job_keeps_final_state_and_cleans_up(self):
        folder=Path(self.temp.name)/"job";folder.mkdir();snap=folder/"snapshot.c4d";snap.write_text("x")
        class Queue:
            items=[str(snap)];status=self.c4d.RM_PROGRESS;busy=True
            GetElementCount=lambda q:len(q.items);GetElement=lambda q,i:q.items[i];GetElementStatus=lambda q,i:q.status
            IsRendering=lambda q:q.busy;GetTextureError=lambda q:False;DelFile=lambda q,f:q.items.remove(f) or True
        q=Queue();self.p.render_queue=lambda:q
        self.p.RENDER_JOBS["j"]={"snapshot":str(snap),"directory":str(folder),"mode":"start_queued_render","state":"submitted","files":[],"pass_files":[],"passes":False,"format":"png","message":"","engine":"standard","frames":4,"started":time.monotonic()-10,"finished":None,"temporary":True,"released":False}
        (folder/"frame0001.png").write_text("x");(folder/"frame0002.png").write_text("")
        self.p.refresh_render("j");view=self.p.render_view("j")
        self.assertEqual((view["state"],view["frames_done"],view["progress"]),("progress",1,0.25));self.assertGreater(view["eta_seconds"],25)
        q.busy=False;q.status=self.c4d.RM_FINISHED;self.p.refresh_render("j")
        self.assertEqual((q.items,snap.exists(),self.p.RENDER_JOBS["j"]["released"]),([],False,True))
        self.p.refresh_render("j");self.assertEqual(self.p.render_view("j")["state"],"finished")
    def test_video_counts_only_when_finished(self):
        folder=Path(self.temp.name);(folder/"frame.mp4").write_text("x")
        job={"snapshot":"s","directory":str(folder),"mode":"start_queued_render","state":"submitted","files":[],"pass_files":[],"passes":False,"format":"mp4","message":"","engine":"standard","frames":30,"started":time.monotonic(),"finished":None,"temporary":False,"released":False}
        class Queue:
            status=self.c4d.RM_PROGRESS
            GetElementCount=lambda q:1;GetElement=lambda q,i:"s";GetElementStatus=lambda q,i:q.status
        q=Queue();self.p.render_queue=lambda:q;self.p.RENDER_JOBS["v"]=job
        self.p.refresh_render("v");self.assertEqual(self.p.render_view("v")["frames_done"],0)
        q.status=self.c4d.RM_FINISHED;self.p.refresh_render("v");self.assertEqual(self.p.render_view("v")["frames_done"],30)
        with self.assertRaisesRegex(ValueError,"video"):self.p.render_image("v",-1,512)
    def test_easing_names_and_numbers(self):
        for name in self.p.EASINGS:self.assertEqual(len(self.p.easing_curve(name)),4)
        self.assertEqual((self.p.easing_curve(None),self.p.easing_curve("step"),self.p.easing_curve([0,-1,1,2])),(None,"step",(0,-1,1,2)))
        with self.assertRaises(ValueError):self.p.easing_curve([1.2,0,1,1])
        schema=next(t for t in self.p.CATALOG if t["name"]=="animate_parameter")["inputSchema"]["properties"]["easing"]["anyOf"][0]["enum"]
        self.assertEqual(set(schema),set(self.p.EASINGS)|{"step"})
    def test_catalog_matches_plugin_tables(self):
        props={t["name"]:t["inputSchema"]["properties"] for t in self.p.CATALOG}
        self.assertEqual(set(props["start_queued_render"]["format"]["enum"]),set(self.p.FORMATS))
        self.assertEqual(set(props["start_render"]["passes"]["items"]["enum"]),set(self.p.PASSES)|{"scene"})
        self.assertEqual(set(props["animate_parameter"]["after"]["enum"]),set(self.p.LOOPS))
    def test_update_messages_and_daily_check(self):
        base={"current":"0.7.0","latest":"0.8.0","available":True,"commit":"a"*40,"notes":["First"],"blocked":None}
        self.assertEqual([self.p.update_view(i)[0] for i in (base,{**base,"blocked":"why"},{**base,"available":False})],["available","blocked","current"])
        self.assertIn("First",self.p.update_question(base))
        self.assertTrue(self.p.update_due());self.p.update_settings(daily=False);self.assertFalse(self.p.update_due());self.p.update_settings(daily=True)
        self.p.updater=lambda *a:{**base};self.p.start_update().join();self.assertEqual((self.p.UPDATE["state"],self.p.UPDATE["info"]["latest"]),("available","0.8.0"));self.assertFalse(self.p.update_due())
        self.p.UPDATE["checked"]-=self.p.UPDATE_EVERY;self.assertTrue(self.p.update_due())
        def fail(*a):raise RuntimeError("no network")
        self.p.updater=fail;self.p.start_update().join();self.assertEqual((self.p.UPDATE["state"],self.p.UPDATE["info"]),("error",None))
    def test_only_own_leftovers_leave_the_queue(self):
        mine=["/a/MooshMCP-0123456789ab/snapshot.c4d","C:\\p\\.moosh-mcp-0123456789ab.c4d"]
        others=["/a/shot.c4d","/a/MooshMCP-final/snapshot.c4d","/a/MooshMCP-0123456789ab/snapshot.c4d.bak","/a/my MooshMCP-0123456789ab.c4d"]
        class Queue:
            items=mine+others;busy=True
            GetElementCount=lambda q:len(q.items);GetElement=lambda q,i:q.items[i];IsRendering=lambda q:q.busy
            DelFile=lambda q,f:q.items.remove(f) or True
        q=Queue();self.p.clear_leftovers(q);self.assertEqual(len(q.items),6)
        q.busy=False;self.p.clear_leftovers(q);self.assertEqual(q.items,others)
    def test_relative_paths(self):
        for name in ("tex.png","tex/a.png","relative:///a.png"):self.assertTrue(self.p.is_relative(name),name)
        for name in ("","/tmp/a.png","C:\\tex\\a.png","C:/a.png","\\\\nas\\a.png","asset:///x","file:///a"):self.assertFalse(self.p.is_relative(name),name)
    def test_panel_texts_before_any_activity(self):
        self.assertEqual(self.p.panel_texts(),("Stopped","No client connected","No jobs yet","No activity yet"))
    def test_state_folder_without_uid(self):
        if hasattr(os,"getuid"):   # Windows never has it
            self.addCleanup(setattr,os,"getuid",os.getuid);del os.getuid
        self.p.ensure_state_dir();self.assertTrue(self.p.STATE_DIR.is_dir())

class Transport(Base):
    """The real HTTP server and adapter; a thread plays Cinema 4D's main thread."""
    def setUp(self):
        super().setUp()
        self.p.PORT=server.PORT=free_port();self.p.WAIT_SECONDS=0.4
        server.STATE=self.p.STATE_DIR;server.CONFIG=self.p.STATE_FILE
        self.calls=[];self.handler=lambda name,args:{"name":name};self.running=True;self.paused=False
        self.p.dispatch=lambda name,args:(self.calls.append((name,args)),self.handler(name,args))[1]
        self.assertTrue(self.p.start())
        def main_thread():
            while self.running:
                if not self.paused:self.p.drain()
                time.sleep(0.005)
        self.thread=threading.Thread(target=main_thread);self.thread.start()
        self.addCleanup(self.finish)
    def finish(self):
        self.running=False;self.thread.join();self.p.stop()
    def test_real_error_reaches_the_client(self):
        def fail(*_):raise PermissionError("Write operations disabled")
        self.handler=fail
        with self.assertRaisesRegex(RuntimeError,"PermissionError: Write operations disabled"):server.invoke("create_entity",{"kind":"cube","name":"A"})
        with self.assertRaisesRegex(RuntimeError,"arguments.kind"):server.invoke("create_entity",{"kind":"x","name":"A"})
    def test_slow_call_is_followed_not_repeated(self):
        def slow(*_):time.sleep(1.2);return {"done":1}
        self.handler=slow
        self.assertEqual(server.invoke("create_entity",{"kind":"cube","name":"A"}),{"done":1});self.assertEqual(len(self.calls),1)
    def test_same_id_runs_once(self):
        args={"kind":"cube","name":"A"}
        for _ in range(3):server.invoke("create_entity",dict(args),"retry-0001")
        self.assertEqual(len(self.calls),1)
        with self.assertRaisesRegex(RuntimeError,"different call"):server.invoke("create_entity",{"kind":"cube","name":"B"},"retry-0001")
    def test_busy_main_thread_expires_without_running(self):
        self.paused=True
        with self.assertRaisesRegex(server.Busy,"safe to send again"):server.invoke("create_entity",{"kind":"cube","name":"A"},"retry-0002")
        self.paused=False;time.sleep(0.1);self.assertEqual(self.calls,[])
        server.invoke("create_entity",{"kind":"cube","name":"A"},"retry-0002");self.assertEqual(len(self.calls),1)
    def test_status_answers_while_main_thread_is_blocked(self):
        self.paused=True
        self.assertEqual(server.invoke("list_jobs",{})["python"],[])
        self.assertEqual(server.invoke("get_request_status",{"request_id":"never-sent"})["state"],"unknown")
    def test_token_and_origin(self):
        conf=json.loads(self.p.STATE_FILE.read_text(encoding="utf-8"));good=conf["token"]
        self.p.STATE_FILE.write_text(json.dumps({**conf,"token":"wrong"}),encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError,"token"):server.invoke("ping",{})
        req=server.Request(f"http://127.0.0.1:{server.PORT}/rpc",data=b"{}",headers={"Authorization":"Bearer "+good,"Origin":"http://evil"})
        with self.assertRaises(server.HTTPError) as err:server.HTTP.open(req,timeout=3)
        self.assertEqual(err.exception.code,403);err.exception.close()
    def test_clients_are_listed(self):
        with mock.patch.dict(server.CLIENT,name="Test Client",version="1"):
            server.invoke("ping",{});self.assertEqual([c["name"] for c in self.p.connected_clients()],["Test Client"])
            self.assertIn("Test Client 1",self.p.panel_texts()[1])
            server.post("client_bye",{});self.assertEqual(self.p.connected_clients(),[])
    def test_progress_polls_stay_out_of_the_log(self):
        self.p.ACTIVITY.clear()
        server.invoke("list_entities",{});server.invoke("get_render_status",{})
        self.assertEqual([a["name"] for a in self.p.ACTIVITY],["list_entities"])
        self.assertEqual(self.p.connected_clients()[0]["calls"],1)
        def fail(*_):raise ValueError("queue gone")
        self.handler=fail
        with self.assertRaises(RuntimeError):server.invoke("get_render_status",{})
        self.assertEqual(self.p.ACTIVITY[-1]["state"],"error")
    def test_stopped_bridge_message(self):
        self.p.stop()
        with self.assertRaisesRegex(server.Closed,"Start Moosh MCP"):server.post("ping",{})
    def test_closed_program_is_opened_for_a_call_that_runs_once(self):
        for crashed in (False,True):   # a crash leaves the file with the old token behind
            old=self.p.STATE_FILE.read_text();self.p.stop();self.calls.clear();opened=[]
            if crashed:self.p.STATE_FILE.write_text(old)
            def reopen(exe):opened.append(exe);threading.Timer(1.2,self.p.start).start()
            with mock.patch.multiple(server.restart,processes=lambda:[],find_app=lambda:"app",reopen=reopen):
                self.assertEqual(server.invoke("create_entity",{"kind":"cube","name":"A"}),{"name":"create_entity"})
            self.assertEqual((opened,[n for n,_ in self.calls if n!="ping"]),(["app"],["create_entity"]),crashed)
    def test_preview_returns_an_image(self):
        from mcp.shared.memory import create_connected_server_and_client_session as connect
        previews=self.p.STATE_DIR/"previews";previews.mkdir();png=previews/"view.png";png.write_bytes(b"\x89PNG fake")
        polls=[]
        def handler(name,args):
            if name=="render_preview_image":return {"job_id":"j","state":"submitted"}
            if name=="get_render_status":polls.append(1);return {"jobs":[{"job_id":"j","state":"finished" if len(polls)>1 else "progress","files":["f.png"],"progress":.5,"frames_done":0,"frames_total":1}]}
            if name=="get_render_image":return {"job_id":"j","image_path":str(png),"width":8,"height":4}
        self.handler=handler;seen=[]
        async def run():
            async def progress(value,total,message):seen.append(message)
            async with connect(server.server) as client:
                result=await client.call_tool("render_preview_image",{},progress_callback=progress)
                png.unlink();outside=Path(self.temp.name)/"secret.png";outside.write_bytes(b"x")
                self.handler=lambda *_:{"image_path":str(outside),"width":1,"height":1}
                return result,await client.call_tool("get_render_image",{"job_id":"j"})
        good,bad=asyncio.run(run())
        self.assertFalse(good.isError,good.content);self.assertEqual([c.type for c in good.content],["text","image"])
        self.assertEqual(base64.b64decode(good.content[1].data),b"\x89PNG fake");self.assertTrue(seen)
        self.assertTrue(bad.isError);self.assertIn("Unexpected preview location",bad.content[0].text)

class Installer(unittest.TestCase):
    def test_find_and_install_with_backup(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            for name in ("Maxon Cinema 4D 2027_ABC","Maxon Cinema 4D 2027_ABC_x","Maxon Cinema 4D 2026_ABC"):(root/name/"prefs").mkdir(parents=True)
            found=install.find_preferences(root);self.assertEqual([d.name for d in found],["Maxon Cinema 4D 2027_ABC"])
            with mock.patch("builtins.print"):
                dest=install.install(found[0]);(dest/"tools.json").write_text("old");install.install(found[0])
            self.assertEqual((found[0]/"Moosh MCP backups").glob("*/tools.json").__next__().read_text(),"old")
            self.assertTrue((dest/"res/start.png").is_file());self.assertNotEqual((dest/"tools.json").read_text(encoding="utf-8"),"old")

class Updates(unittest.TestCase):
    """update.py against throwaway git repositories; the plugin is installed into a temporary folder."""
    def git(self,*args,cwd=None):
        r=subprocess.run(["git","-c","user.name=t","-c","user.email=t@example.invalid","-c","commit.gpgsign=false","-c","tag.gpgsign=false",*args],cwd=str(cwd or self.author),capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stderr);return r.stdout.strip()
    def release(self,number,tag=None,broken=False):
        for f in update.FILES:
            path=self.author/f;path.write_text(f'VERSION="{number}"\n',encoding="utf-8")
        (self.author/"tests/test_bridge.py").write_text("raise SystemExit('broken')" if broken else "",encoding="utf-8")
        self.git("add","-A");self.git("commit","-qm",f"Release {number}");self.git("tag",tag or "v"+number);self.git("push","-q","origin","main","--tags")
        return self.git("rev-parse","HEAD")
    def setUp(self):
        temp=tempfile.TemporaryDirectory(ignore_cleanup_errors=True);self.addCleanup(temp.cleanup);base=Path(temp.name).resolve()
        self.author=base/"author";(self.author/"plugin/Moosh MCP/res").mkdir(parents=True);(self.author/"tests").mkdir()
        (self.author/"tests/test_catalog.py").write_text("");(self.author/"plugin/Moosh MCP/tools.json").write_text("[]");(self.author/"plugin/Moosh MCP/res/x.png").write_text("x")
        (self.author/"requirements.lock.txt").write_text("");shutil.copy(install.__file__,self.author/"install.py")
        self.git("init","-q","-b","main");self.git("config","core.autocrlf","false");self.git("init","-q","--bare",str(base/"remote.git"));self.git("remote","add","origin",str(base/"remote.git"))
        self.old=self.release("0.7.0")
        self.git("clone","-q","-b","main","-c","core.autocrlf=false",str(base/"remote.git"),str(base/"clone"),cwd=base)
        self.prefs=base/"C4D";(self.prefs/"prefs").mkdir(parents=True)
        for name,value in (("ROOT",base/"clone"),("STATE",base/"state/update.json")):
            patch=mock.patch.object(update,name,value);patch.start();self.addCleanup(patch.stop)
    def installed(self):return (self.prefs/"plugins/Moosh MCP/moosh_bridge.pyp").read_text(encoding="utf-8").strip()
    def test_update_and_rollback(self):
        self.assertFalse(update.check()["available"])
        new=self.release("0.10.0");found=update.check()
        self.assertEqual((found["latest"],found["commit"],found["notes"],found["blocked"]),("0.10.0",new,["Release 0.10.0"],None))
        self.assertEqual(update.apply("0.10.0",new,self.prefs)["to"],"0.10.0")
        self.assertEqual((update.version(update.ROOT),self.installed()),("0.10.0",'VERSION="0.10.0"'));self.assertFalse(update.check()["available"])
        self.assertEqual(update.rollback(self.prefs)["to"],"0.7.0");self.assertEqual(self.installed(),'VERSION="0.7.0"')
        with self.assertRaisesRegex(update.Refused,"no update to undo"):update.rollback(self.prefs)
    def refused(self,words,number,commit):
        with self.assertRaisesRegex(update.Refused,words):update.apply(number,commit,self.prefs)
        self.assertEqual(self.git("rev-parse","HEAD",cwd=update.ROOT),self.old);self.assertFalse((self.prefs/"plugins").exists())
        self.assertEqual(len(self.git("worktree","list",cwd=update.ROOT).splitlines()),1)
    def test_broken_version_changes_nothing(self):self.refused("failed tests/test_bridge.py","0.8.0",self.release("0.8.0",broken=True))
    def test_tag_must_match_version(self):self.refused("contains version 0.8.0","0.9.0",self.release("0.8.0",tag="v0.9.0"))
    def test_changed_tag_is_refused(self):self.release("0.8.0");self.refused("changed since","0.8.0","0"*40)
    def test_own_work_is_never_touched(self):
        new=self.release("0.8.0")
        self.git("switch","-qc","feature",cwd=update.ROOT);self.refused("branch feature","0.8.0",new)
        self.git("switch","-q","main",cwd=update.ROOT);(update.ROOT/"requirements.lock.txt").write_text("# mine");self.refused("not committed","0.8.0",new)
        self.assertEqual((update.ROOT/"requirements.lock.txt").read_text(),"# mine")

if __name__=="__main__":unittest.main()
