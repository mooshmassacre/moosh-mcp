"""The film aspect follows the render size. Cinema 4D stores it apart from width and height, and the
viewport frame uses it; with a vertical camera fit the rendered picture does too."""
import sys, unittest
from pathlib import Path
from unittest import mock
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
from fake_c4d import load

class RenderSize(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=load();self.p.WRITE=True;self.doc=self.c4d.document;self.rd=self.doc.rd;self.fill(self.rd)
        time=mock.Mock(GetFrame=lambda fps:0);self.doc.GetFps=lambda:30;self.doc.GetMinTime=self.doc.GetMaxTime=lambda:time
    def fill(self,rd,w=1280.0,h=720.0,pixel=1.0):
        c=self.c4d;rd[c.RDATA_XRES]=w;rd[c.RDATA_YRES]=h;rd[c.RDATA_PIXELASPECT]=pixel;rd[c.RDATA_FILMASPECT]=w*pixel/h
    def film(self,rd=None):return (rd or self.rd)[self.c4d.RDATA_FILMASPECT]
    def size(self,rd=None):return (rd or self.rd)[self.c4d.RDATA_XRES],(rd or self.rd)[self.c4d.RDATA_YRES]
    def settings(self,**p):
        with mock.patch.object(self.p,"document_view",lambda doc:{}):return self.p.dispatch("set_document_settings",p)

    def test_document_settings_keep_the_film_aspect_in_step(self):
        self.settings(width=960,height=960);self.assertEqual((self.size(),self.film()),((960,960),1.0))
        self.settings(height=1920);self.assertEqual((self.size(),self.film()),((960,1920),.5))
    def test_one_undo_restores_size_and_film_aspect(self):
        self.settings(width=960,height=960);self.doc.DoUndo();self.assertEqual((self.size(),self.film()),((1280.0,720.0),1280/720))
    def test_other_settings_leave_a_chosen_film_aspect_alone(self):
        self.rd[self.c4d.RDATA_FILMASPECT]=2.39
        with mock.patch.object(self.p,"renderer_id",lambda n:1),mock.patch.object(self.p,"set_renderer_id",lambda *a:None):self.settings(render_engine="redshift")
        self.assertEqual(self.film(),2.39)
    def test_non_square_pixels_count(self):
        self.fill(self.rd,pixel=2.0);self.settings(width=1000,height=1000);self.assertEqual(self.film(),2.0)
    def test_new_render_settings_get_their_own_film_aspect(self):
        made=[];self.doc.InsertRenderData=made.append;self.doc.SetActiveRenderData=lambda rd:None
        with mock.patch.object(self.p,"handle",lambda o:"id"),mock.patch.object(self.p,"render_engine",lambda rd:"redshift"):
            self.p.dispatch("create_render_data",{"name":"Story","width":1080,"height":1920,"activate":False})
        self.assertEqual((self.size(made[0]),self.film(made[0])),((1080,1920),1080/1920));self.assertEqual(self.film(),1280/720)
    def test_a_render_with_its_own_size_uses_the_matching_aspect(self):
        self.p.set_output_size(self.rd,{"width":1080,"height":1080});self.assertEqual(self.film(),1.0)
        self.p.set_output_size(self.rd,{"width":501,"height":251},even=True);self.assertEqual((self.size(),self.film()),((500,250),2.0))
    def test_a_preview_with_its_own_size_uses_the_matching_aspect(self):
        self.p.set_output_size(self.rd,{"width":512,"height":512},preview=True);self.assertEqual((self.size(),self.film()),((512,512),1.0))
    def test_a_preview_at_the_scene_size_shows_what_the_final_render_will(self):
        self.rd[self.c4d.RDATA_FILMASPECT]=2.39
        self.p.set_output_size(self.rd,{},preview=True);self.assertEqual((self.size(),self.film()),((768,432),2.39))
        self.p.set_output_size(self.rd,{});self.assertEqual(self.film(),2.39)
    def test_the_editor_view_keeps_the_frame_of_the_viewport(self):
        for p in({},{"width":600,"height":600}):
            self.fill(self.rd,960.0,960.0);self.p.set_output_size(self.rd,p,preview=True,editor_size=(1786,1237));self.assertEqual(self.film(),1.0)

class CurrentView(unittest.TestCase):
    """Cinema 4D refreshes the safe frame and the view matrix only when it redraws, so right after an
    edit both still describe the state before it."""
    MEASURED=((1920,1080,(0,116,1786,1122)),(1000,1000,(274,0,1513,1237)),(1440,1238,(173,0,1614,1237)),(1787,1238,(0,0,1786,1237)),
        (1080,1350,(398,0,1389,1237)),(4000,500,(0,507,1786,731)),(300,2000,(801,0,986,1237)),(1080,1920,(545,0,1242,1237)),(2390,1000,(0,245,1786,993)))
    def setUp(self):
        self.p,self.c4d=load();self.doc=self.c4d.document;self.rect=dict(cl=0,ct=0,cr=1786,cb=1237);self.stale=dict(cl=1,ct=2,cr=3,cb=4)
        self.cam=mock.Mock(GetName=lambda:"Cam",GetMg=lambda:"new place")
        view=mock.Mock(GetSceneCamera=lambda doc:self.cam,GetFrame=lambda:self.rect,GetSafeFrame=lambda:self.stale,GetName=lambda:"Perspective",GetProjection=lambda:0,GetMg=lambda:"old place")
        self.doc.GetActiveBaseDraw=lambda:view
    def look(self,aspect=1.0):
        self.doc.rd[self.c4d.RDATA_FILMASPECT]=aspect
        with mock.patch.object(self.p,"json_value",lambda v:v),mock.patch.object(self.p,"view_matrix",lambda cam:cam.GetMg(),create=True):return self.p.viewport_context(self.doc)
    def test_the_frame_is_the_one_cinema_4d_draws_next(self):
        for w,h,frame in self.MEASURED:
            with self.subTest(size=(w,h)):self.assertEqual(tuple(self.look(w/h)["safe_frame"][k] for k in("cl","ct","cr","cb")),frame)
    def test_a_panel_that_does_not_start_at_zero_moves_the_frame_along(self):
        self.rect=dict(cl=10,ct=20,cr=1796,cb=1257);self.assertEqual(self.look(1.0)["safe_frame"],dict(cl=284,ct=20,cr=1523,cb=1257))
    def test_without_a_panel_the_reading_is_passed_on(self):
        self.rect=dict(cl=0,ct=0,cr=0,cb=0);self.assertEqual(self.look()["safe_frame"],self.stale)
    def test_the_camera_place_is_read_from_the_camera(self):
        self.assertEqual(self.look()["editor_camera_matrix"],"new place")

if __name__=="__main__":unittest.main()
