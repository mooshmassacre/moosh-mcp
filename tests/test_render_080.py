"""Render Queue observation and Picture Viewer safeguards, without launching Cinema 4D."""
import tempfile
from pathlib import Path
import unittest
from unittest import mock
from test_bridge import Base

class RenderObservation(Base):
    def test_sequence_observation_is_bounded_and_exact(self):
        folder=Path(self.temp.name)/"renders";folder.mkdir()
        for name,size in (("shot0000.exr",3),("shot0001.exr",0),("shot0002.exr",3),("shot0003.exr",3),("shot9999.exr",2),
                          ("shot_backup0004.exr",2),("shot0004.png",2),("shotA0004.exr",2)):
            (folder/name).write_bytes(b"x"*size)
        result=self.p.observe_sequence(folder/"shot",".exr",(0,4,2),0)
        self.assertEqual(result["expected_frames"],3)
        self.assertEqual(result["nonempty_matching_frames"],2)
        self.assertEqual(result["highest_matching_frame"],2)
        self.assertIn("disk_observation_only",result["confidence"])
        self.assertTrue(self.p.observe_sequence(folder/"shot",".exr",(0,4,2),0,limit=1)["scan_truncated"])
    def test_numbering_with_dot_and_single_still(self):
        folder=Path(self.temp.name)
        for name in ("shot.0000.exr","shot0001.exr","still.png","shot.0002"):
            (folder/name).write_bytes(b"abc")
        out=self.p.observe_sequence(folder/"shot.exr",".exr",(0,2,1),6)
        self.assertEqual(out["nonempty_matching_frames"],1)
        out=self.p.observe_sequence(folder/"shot",".exr",(0,2,1),2)
        self.assertEqual(out["highest_matching_frame"],2)
        out=self.p.observe_sequence(folder/"still.png",".png",(9,9,1),0)
        self.assertEqual(out["nonempty_matching_frames"],1)
    def test_manual_queue_is_read_only_and_includes_metadata(self):
        c=self.c4d
        class Queue:
            def GetElementCount(self):return 2
            def GetElement(self,i):return ("/shots/a.c4d","/shots/b.c4d")[i]
            def GetElementStatus(self,i):return (c.RM_PROGRESS,c.RM_QUEUE)[i]
            def GetEnableElement(self,i):return True
            def GetActiveTakeName(self,i):return "Main"
            def GetActiveRenderSettingsName(self,i):return "Final"
            def GetActiveCameraName(self,i,filename):return "Camera"
            def IsRendering(self):return True
            def DelFile(self,*a):raise AssertionError("must not remove a user's job")
            def SetRendering(self,*a):raise AssertionError("must not interrupt a user's job")
        self.p.render_queue=lambda:Queue()
        self.c4d.CheckIsRunning=lambda flag:flag==c.CHECKISRUNNING_EXTERNALRENDERING
        result=self.p.queue_status(limit=1)
        self.assertTrue(result["queue_running"])
        self.assertEqual(result["queue_jobs"][0]["state"],"progress")
        self.assertFalse(result["queue_jobs"][0]["bridge_owned"])
        self.assertEqual(result["queue_jobs"][0]["camera"],"Camera")
        self.assertEqual(result["next_queue_offset"],1)
        self.assertTrue(result["external"])
        self.assertIsNone(result["manual_render"]["picture_viewer_progress"])
        with mock.patch.object(self.p,"queue_output_observation",return_value={"available":True}) as obs:
            result=self.p.queue_status(inspect_outputs=True,offset=1,limit=1)
            self.assertTrue(result["queue_jobs"][0]["output_observation"]["available"])
            obs.assert_called_once()
    def test_read_render_output_static_tokens_never_execute_dynamic_hooks(self):
        c=self.c4d;folder=Path(self.temp.name)
        (folder/"Project").mkdir()
        (folder/"Project"/"Final0002.exr").write_bytes(b"abc")
        class RenderData(dict):
            def GetName(self):return "Final"
        class Time:
            def __init__(self,frame):self.frame=frame
            def GetFrame(self,fps):return self.frame
        doc=mock.Mock();doc.GetFps.return_value=24
        rd=RenderData({c.RDATA_FRAMESEQUENCE:c.RDATA_FRAMESEQUENCE_MANUAL,c.RDATA_FRAMEFROM:Time(0),
                       c.RDATA_FRAMETO:Time(3),c.RDATA_FRAMESTEP:1,c.RDATA_PATH:"$prj/$rs",
                       c.RDATA_SAVEIMAGE:True,c.RDATA_FORMAT:c.FILTER_EXR,c.RDATA_NAMEFORMAT:c.RDATA_NAMEFORMAT_0,
                       c.RDATA_RENDERENGINE:c.RDATA_RENDERENGINE_STANDARD})
        result=self.p.read_render_output(doc,rd,str(folder),{"prj":"Project"})
        self.assertTrue(result["available"]);self.assertEqual(result["nonempty_matching_frames"],1)
        rd[c.RDATA_PATH]="$unknown/shot"
        result=self.p.read_render_output(doc,rd,str(folder))
        self.assertFalse(result["available"]);self.assertIn("never executed",result["reason"])
        rd[c.RDATA_PATH]="$prj/shot"
        result=self.p.read_render_output(doc,rd,str(folder),{"prj":"../outside"})
        self.assertFalse(result["available"])
    def test_editor_camera_is_copied_only_into_snapshot(self):
        c=self.c4d;source=mock.Mock();snapshot=mock.Mock();bd=source.GetActiveBaseDraw.return_value
        camera=mock.Mock();camera.GetType.return_value=c.Ocamera
        bd.GetSceneCamera.return_value=camera;bd.GetFrame.return_value={"cl":0,"ct":0,"cr":1279,"cb":719}
        camera.GetMg.return_value="editor matrix";bd.GetProjection.return_value=c.Pperspective
        class Clone(dict):
            def GetDown(self):return None
            def SetName(self,name):self.name=name
            def SetMg(self,mg):self.mg=mg
        clone=Clone();camera.GetClone.return_value=clone
        snap_bd=snapshot.GetRenderBaseDraw.return_value;snap_bd.GetSceneCamera.return_value=clone
        rect=self.p.set_snapshot_editor_camera(source,snapshot)
        self.assertEqual(rect["cr"],1279);self.assertEqual(clone.mg,"editor matrix")
        self.assertEqual(clone[c.CAMERA_PROJECTION],c.Pperspective)
        snapshot.InsertObject.assert_called_once_with(clone)
        snap_bd.SetSceneCamera.assert_called_once_with(clone,False)
        source.InsertObject.assert_not_called();bd.SetSceneCamera.assert_not_called()
        camera.SetMg.assert_not_called()
    def test_external_render_prevents_new_bridge_render(self):
        self.p.render_queue=lambda:mock.Mock(IsRendering=lambda:False)
        self.c4d.CheckIsRunning=lambda f:f==self.c4d.CHECKISRUNNING_EXTERNALRENDERING
        with self.assertRaisesRegex(RuntimeError,"A render is already running"):
            self.p.begin_render(None,{},"start_render")
    def test_picture_viewer_opt_in_and_does_not_interrupt_render(self):
        c=self.c4d
        self.p.WRITE=True
        job={"state":"finished","files":["/tmp/owned.png"],"picture_viewer":"pending"}
        self.p.RENDER_JOBS["job"]=job
        q=mock.Mock();q.IsRendering.return_value=True
        self.p.render_queue=lambda:q
        bitmap=mock.Mock();bitmap.InitWith.return_value=(c.IMAGERESULT_OK,None)
        c.bitmaps.BaseBitmap=lambda:bitmap
        c.bitmaps.ShowBitmap=mock.Mock()
        self.p.maybe_show_picture_viewer("job")
        c.bitmaps.ShowBitmap.assert_not_called()
        self.assertEqual(job["picture_viewer"],"pending")
        q.IsRendering.return_value=False
        self.p.maybe_show_picture_viewer("job");self.p.maybe_show_picture_viewer("job")
        c.bitmaps.ShowBitmap.assert_called_once_with(bitmap,"owned.png")
        self.assertEqual(job["picture_viewer"],"shown")
    def test_picture_viewer_revocation_and_failed_render(self):
        self.p.render_queue=lambda:mock.Mock(IsRendering=lambda:False)
        self.c4d.bitmaps.ShowBitmap=mock.Mock()
        self.p.RENDER_JOBS["a"]={"state":"finished","files":["/tmp/owned.png"],"picture_viewer":"pending"}
        self.p.RENDER_JOBS["b"]={"state":"error","files":[],"picture_viewer":"pending"}
        self.p.maybe_show_picture_viewer("a");self.p.maybe_show_picture_viewer("b")
        self.assertEqual(self.p.RENDER_JOBS["a"]["picture_viewer"],"permission_revoked")
        self.assertEqual(self.p.RENDER_JOBS["b"]["picture_viewer"],"not_shown")
        self.c4d.bitmaps.ShowBitmap.assert_not_called()

if __name__=="__main__":unittest.main()
