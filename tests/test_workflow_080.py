"""Offline tests for tool profiles, client configuration, and transactional updating."""
import json
import os
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock
import sys

sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
import fake_c4d, client_config, install, server, update

class Profiles(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.p,_=fake_c4d.load();self.p.STATE_DIR=Path(self.temp.name);self.p.STATE_FILE=self.p.STATE_DIR/"connection.json"
        patch=mock.patch.multiple(server,STATE=self.p.STATE_DIR,CONFIG=self.p.STATE_FILE)
        patch.start();self.addCleanup(patch.stop)
        from test_bridge import free_port
        self.p.PORT=free_port()
        patch=mock.patch.object(server,"PORT",self.p.PORT);patch.start();self.addCleanup(patch.stop)

    def test_toolset_filters_adapter_and_direct_http_even_with_write(self):
        self.assertTrue(self.p.start());self.addCleanup(self.p.stop)
        with mock.patch.object(self.p,"dispatch") as dispatch:
            self.p.WRITE=True;self.p.PYTHON_ENABLED=True
            self.p.profile_settings("inspect")
            self.assertFalse(self.p.WRITE or self.p.PYTHON_ENABLED)
            self.assertNotIn("create_entity",{t["name"] for t in server.visible_catalog()})
            self.assertIn("get_document_settings",{t["name"] for t in server.visible_catalog()})
            # Even a stale client calling a hidden tool directly is rejected at the HTTP server.
            self.p.WRITE=True
            with self.assertRaisesRegex(RuntimeError,"disabled by the inspect profile"):
                server.invoke("create_entity",{"name":"A","kind":"cube"})
            with self.assertRaisesRegex(RuntimeError,"disabled"):
                server.invoke("run_batch",{"calls":[{"name":"cancel_python_job","arguments":{"job_id":"j"}}]})
            dispatch.assert_not_called()
            self.p.profile_settings("all")
            self.assertFalse(self.p.WRITE)
            self.assertIn("create_entity",{t["name"] for t in server.visible_catalog()})

    def test_start_allows_edits_without_asking_but_not_python(self):
        asked=[];self.p.c4d.gui.QuestionDialog=lambda text:asked.append(text) or False
        self.assertTrue(self.p.start());self.addCleanup(self.p.stop)
        self.assertTrue(self.p.WRITE)
        self.assertFalse(self.p.PYTHON_ENABLED or self.p.PERSISTENT_PYTHON)
        self.assertEqual(asked,[])

    def test_read_only_can_still_be_chosen_and_stop_closes_edits(self):
        self.assertTrue(self.p.start());self.addCleanup(self.p.stop)
        self.p.set_write(False);self.assertFalse(self.p.WRITE)
        self.p.stop();self.assertFalse(self.p.WRITE)

    def test_failed_start_leaves_edits_off(self):
        with mock.patch.object(self.p,"BridgeServer",side_effect=OSError("port in use")):
            self.assertFalse(self.p.start())
        self.assertFalse(self.p.WRITE)

    def test_inspect_profile_still_blocks_edits_after_start(self):
        self.p.profile_settings("inspect")
        self.assertTrue(self.p.start());self.addCleanup(self.p.stop)
        with mock.patch.object(self.p,"dispatch") as dispatch:
            with self.assertRaisesRegex(RuntimeError,"disabled by the inspect profile"):
                server.invoke("create_entity",{"name":"A","kind":"cube"})
            dispatch.assert_not_called()

    def test_queued_request_rechecked_when_profile_changes(self):
        self.p.PROFILE="all"
        pending=self.p.submit("create_entity",{"kind":"cube","name":"A"},"queued-12345")
        self.p.PROFILE="inspect"
        with mock.patch.object(self.p,"dispatch") as dispatch:
            self.p.run_entry(pending)
            dispatch.assert_not_called()
        self.assertEqual(pending["state"],"error")
        self.assertIn("disabled",pending["error"])

    def test_profile_persisted_without_escalating(self):
        self.p.profile_settings("model")
        self.p.PROFILE="all";self.assertEqual(self.p.profile_settings(),"model")
        self.assertFalse(self.p.WRITE or self.p.PYTHON_ENABLED)
        with self.assertRaises(PermissionError):self.p.require_profile("exec_python",{"code":"1"})
        self.p.require_profile("apply_edits",{"calls":[{"name":"create_entity","arguments":{}}]})
        with self.assertRaisesRegex(PermissionError,"batch contains"):
            self.p.require_profile("apply_edits",{"calls":[{"name":"start_render","arguments":{}}]})

class ClientConfiguration(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/"project";self.root.mkdir()
        (self.root/"server.py").write_text("pass",encoding="utf-8")
        self.python=sys.executable
    def manage(self,act,client,path):
        return client_config.manage(act,client,self.python,self.root,path)
    def test_json_install_remove_and_backup(self):
        for client in ("claude-code","claude-desktop"):
            with self.subTest(client=client):
                path=self.root/(client+".json");original={"mcpServers":{"other":{"command":"other","args":[]}},"ui":{"value":7}}
                path.write_text(json.dumps(original),encoding="utf-8")
                result=self.manage("install",client,path)
                self.assertEqual(json.loads(Path(result["backup"]).read_text()),original)
                data=json.loads(path.read_text())
                self.assertEqual(data["mcpServers"]["other"],original["mcpServers"]["other"])
                self.assertEqual(data["mcpServers"]["moosh-mcp"]["args"],[str(self.root/"server.py")])
                self.assertIsNone(self.manage("install",client,path).get("backup"))
                self.manage("remove",client,path)
                self.assertEqual(json.loads(path.read_text()),original)
    def test_codex_add_remove_preserves_unrelated_text(self):
        path=self.root/"config.toml"
        original='# Keep comment\nmodel = "gpt"\n\n[mcp_servers.other]\ncommand = "other"\nargs = ["x"]\n'
        path.write_text(original,encoding="utf-8")
        result=self.manage("install","codex",path)
        self.assertEqual(Path(result["backup"]).read_text(),original)
        self.assertIn(original.rstrip(),path.read_text())
        self.assertEqual(tomllib.loads(path.read_text())["mcp_servers"]["moosh-mcp"]["command"],os.path.abspath(sys.executable))
        self.manage("remove","codex",path)
        self.assertEqual(tomllib.loads(path.read_text()),tomllib.loads(original))
        self.assertTrue(path.read_text().startswith(original.rstrip()))
    def test_unowned_entry_and_invalid_file_refused(self):
        path=self.root/"client.json"
        for original in ('{"mcpServers":{"moosh-mcp":{"command":"another","args":[]}}}',"{bad"):
            path.write_text(original)
            with self.assertRaises(client_config.Refused):self.manage("install","claude-desktop",path)
            with self.assertRaises(client_config.Refused):self.manage("remove","claude-desktop",path)
            self.assertEqual(path.read_text(),original)
    def test_copy_has_no_token_and_does_not_write(self):
        path=self.root/"untouched.toml"
        text=self.manage("copy","codex",path)["text"]
        self.assertNotIn("token",text)
        self.assertFalse(path.exists());self.assertIn("moosh-mcp",text)
    def test_platform_preferences_and_helper_exclusion(self):
        prefs=self.root/"Maxon";prefs.mkdir()
        for name in ("Cinema 4D 2027_ABCDE","Cinema 4D 2027_ABCDE_m","Cinema 4D 2027_ABCDE_p","Cinema 4D 2027_ABCDE_x"):(prefs/name/"prefs").mkdir(parents=True)
        self.assertEqual([p.name for p in install.find_preferences(prefs)],["Cinema 4D 2027_ABCDE"])
        path=client_config.config_path("claude-desktop",home=self.root,environ={"APPDATA":str(self.root/"AppData")},platform="nt")
        self.assertEqual(path,self.root/"AppData/Claude/claude_desktop_config.json")

class UpdaterRuntime(unittest.TestCase):
    def test_candidate_pip_and_tests_use_isolated_executable(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);trial=root/"trial";trial.mkdir();(trial/"tests").mkdir();(trial/"tests/run_offline.py").write_text("")
            seen=[]
            def run(command,cwd,timeout):
                seen.append([str(x) for x in command])
                return type("Completed",(),{"returncode":0,"stderr":"","stdout":""})()
            with mock.patch.object(update,"ROOT",root),mock.patch.object(update,"STATE",root/"state/update.json"),mock.patch.object(update,"run",run):
                candidate=update.isolated_runtime(trial,"a"*40)
                update.tested(trial,update.python_in(candidate))
                self.assertNotEqual(seen[1][0],sys.executable)
                self.assertEqual(seen[1][0],seen[2][0])
                self.assertIn("tests/run_offline.py",seen[2][1].replace("\\","/"))
                self.assertFalse(update.runtime_pointer().exists())

    def test_install_failure_restores_git_and_exact_plugin(self):
        from test_bridge import Updates
        fixture=Updates(methodName="test_update_and_rollback");fixture.setUp();self.addCleanup(fixture.doCleanups)
        new=fixture.release("0.8.0")
        dest=fixture.prefs/"plugins/Moosh MCP";dest.mkdir(parents=True);(dest/"custom").write_text("original")
        def stage(trial,commit):
            folder=update.runtime_root()/"env-test";folder.mkdir()
            return folder
        def fail(_):
            (dest/"custom").write_text("partially replaced")
            raise update.Refused("injected installation failure")
        with mock.patch.object(update,"isolated_runtime",stage),mock.patch.object(update,"tested"),mock.patch.object(update,"install",fail):
            with self.assertRaisesRegex(update.Refused,"injected"):
                update.apply("0.8.0",new,fixture.prefs)
        self.assertEqual((dest/"custom").read_text(),"original")
        self.assertEqual(fixture.git("rev-parse","HEAD",cwd=update.ROOT),fixture.old)
        self.assertFalse(update.runtime_pointer().exists())
        self.assertFalse(update.STATE.exists())

    def test_atomic_installer_copy_failure_preserves_existing(self):
        with tempfile.TemporaryDirectory() as temp:
            prefs=Path(temp);(prefs/"prefs").mkdir();dest=prefs/"plugins/Moosh MCP";dest.mkdir(parents=True)
            (dest/"old").write_text("keep")
            with mock.patch.object(install.shutil,"copy2",side_effect=OSError("no space")),self.assertRaises(OSError):
                install.install(prefs)
            self.assertEqual((dest/"old").read_text(),"keep")

if __name__=="__main__":unittest.main()
