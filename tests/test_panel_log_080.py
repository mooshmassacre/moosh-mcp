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

    def test_highlight_activity_status_not_path(self):
        prefix,word,suffix,color=self.p.activity_status_parts("02:10:22  finished    1.22s  /foo/error.log","activity")
        self.assertEqual((word,color),("finished","positive"))
        self.assertIn("error.log",suffix)
        self.assertEqual(self.p.activity_status_parts("02:10:22  cancelled  0.00s  render","activity")[3],"negative")
        self.assertEqual(self.p.activity_status_parts("02:10:22  error2     0.00s  render","activity")[3],"negative")
    def test_highlight_jobs(self):
        self.assertEqual(self.p.activity_status_parts("[##########] 100% start_render: finished, 1/1 frames","jobs")[3],"positive")
        self.assertEqual(self.p.activity_status_parts("[..........] script 123: running, 0:00:01","jobs")[3],"pending")
        self.assertEqual(self.p.activity_status_parts("[..........] script 123: failed, 0:00:01","jobs")[3],"negative")
        self.assertIsNone(self.p.activity_status_parts("No jobs yet","jobs")[3])
    def test_palette_differs_by_theme(self):
        self.assertNotEqual(self.p.log_palette(True),self.p.log_palette(False))
        for dark in (True,False):
            self.assertEqual(set(self.p.log_palette(dark)),{"positive","pending","negative"})
    def test_draw_colors_only_state(self):
        p=self.p;self.c4d.Vector=lambda *rgb: tuple(rgb)
        area=p.StatusLogArea("activity",120)
        area.rows=["02:10:22  finished    1.22s  /foo/error.log"]
        area.OffScreenOn=lambda:None
        area.GetColorRGB=lambda cid: {"r":30,"g":30,"b":30} if cid==self.c4d.COLOR_BG_DARK1 else {"r":220,"g":220,"b":220}
        area.DrawSetPen=lambda color:None
        area.DrawRectangle=lambda *rect:None
        area.DrawSetFont=lambda font:None
        area.DrawGetTextWidth=lambda text:8*len(text)
        calls=[];colors=[]
        area.DrawSetTextCol=lambda fg,bg:colors.append(fg)
        area.DrawText=lambda text,x,y:calls.append((text,colors[-1]))
        area.DrawMsg(0,0,500,120,None)
        self.assertEqual(calls[1],("finished",p.log_palette(True)["positive"]))
        self.assertEqual(calls[0][1],calls[2][1])
        self.assertIn("/foo/error.log",calls[2][0])
    def test_activity_button_below_scrollable_log(self):
        panel=self.p.Panel();layout=[]
        for method in ("SetTitle","GroupBegin","GroupBorderSpace","AddStaticText","AddButton","AddComboBox","AddChild","GroupEnd","AddCheckbox","AddMultiLineEditText","ScrollGroupBegin","AddUserArea","AttachUserArea"):
            setattr(panel,method,lambda *a,_m=method,**kw:layout.append((_m,a,kw)))
        self.assertTrue(panel.CreateLayout())
        userareas=[(i,args[0]) for i,(name,args,kw) in enumerate(layout) if name=="AddUserArea"]
        copy_index=next(i for i,(name,args,kw) in enumerate(layout) if name=="AddButton" and args[0]==panel.COPY_LOG)
        self.assertEqual([gid for i,gid in userareas],[panel.JOBS_BOX,panel.LOG_BOX])
        self.assertGreater(copy_index,userareas[-1][0])
if __name__=="__main__":unittest.main()
