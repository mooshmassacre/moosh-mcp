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

if __name__=="__main__":unittest.main()
