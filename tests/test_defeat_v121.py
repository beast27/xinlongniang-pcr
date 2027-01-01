"""12.6.1 defeat layout tests: upstream real element templates / controlled replay,
not claims of a new live defeat screenshot."""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
from longniang_pcr.maze import battle
from longniang_pcr.maze.eyes import Eyes
from longniang_pcr.maze.state import Fight, INSIDE, RunState
from longniang_pcr.ops import afk
from longniang_pcr.ops.runner import Runner, Seen
from longniang_pcr.ops.human import Human
from longniang_pcr.ops.imgio import imread
from longniang_pcr.ops.vision.pages import PageBook, PageResult

class DefeatV121(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = PageBook(Path(__file__).resolve().parents[1]/"assets/pages")
        cls.eyes = NS(book=cls.book)
        cls.eyes.defeat_box = lambda img, which: Eyes.defeat_box(cls.eyes, img, which)
        cls.eyes.relic_retry_box = lambda img, which: Eyes.relic_retry_box(cls.eyes, img, which)

    def frame(self, version, right="retry", end=True):
        img=np.full((720,1280,3),126,np.uint8)
        def paste(key, x, y):
            t=self.book.tmpl[key];h,w=t.shape
            img[y:y+h,x:x+w]=t[:,:,None]
        if right=="retry": paste("defeat_retry",1020,642)
        elif right=="relic": paste("defeat_relic",996,643)
        if end: paste("defeat_end",735 if version=="old" else 572,642)
        return Seen(img,self.book.recognize(img))

    def ctx(self, fresh, branch="retry"):
        human=Human(Mock(),idle=False);human.wait=Mock()
        run=Runner(NS(size=(1280,720)), self.book, human, Mock(), Mock(),step_mode=False)
        run.look=Mock(return_value=fresh);run.wait_leave=Mock(return_value=True);run._press=Mock()
        s=RunState(stage=0 if branch=="resume" else INSIDE,area=2,roster=[1,2,3,4,5],
                   fight=Fight(kind="normal",teams=[[1,2,3,4,5]],attempt=1 if branch=="retry" else 5,result=False))
        return NS(r=run,state=s,opts=NS(resume=True,boss3=False),eyes=self.eyes,log=run.log,
                   cfg={"maze":{"defeat_retries":2}},services={})

    def test_old_and_new_layouts_retry_and_retreat(self):
        for version,right in (("old","retry"),("new","retry"),("new","relic")):
            seen=self.frame(version,right)
            self.assertEqual(seen.page,"defeat_relic" if right=="relic" else "defeat")
            for branch in ("resume","retry","end"):
                with self.subTest(version=version,right=right,branch=branch):
                    ctx=self.ctx(seen,branch)
                    battle.on_defeat(ctx,seen)
                    ctx.r._press.assert_called_once()
                    x,y,w,h=ctx.r._press.call_args.args[1]
                    bounds=((655,885) if version=="old" else (502,709)) if branch=="end" else (974,1186)
                    self.assertTrue(bounds[0] <= x < x+w <= bounds[1],(version,right,branch,x,w))

    def test_missing_or_changed_button_no_touch(self):
        old=self.frame("old")
        new=self.frame("new")
        relic=self.frame("new","relic")
        missing=self.frame("new",right=None)
        for before,fresh,branch in ((old,new,"end"),(new,old,"end"),(new,relic,"retry"),(relic,new,"retry"),(new,missing,"retry")):
            ctx=self.ctx(fresh,branch);battle.on_defeat(ctx,before);ctx.r._press.assert_not_called()

    def test_relic_retry_confirm_chooses_only_middle_label(self):
        # Upstream confirmed left Cancel / middle Retry / right Activate; OCR outputs controlled.
        seen=Seen(np.zeros((720,1280,3),np.uint8),PageResult("dlg_use_relic","发动迷宫遗物","dialog"))
        ctx=self.ctx(seen)
        items=[("取消",(425,481,40,24),1.),("重新挑战",(592,481,92,24),1.),("发动",(790,481,40,24),1.)]
        with patch("longniang_pcr.maze.eyes.ocr.read_items", return_value=items):
            battle.on_use_relic(ctx,seen)
        ctx.r._press.assert_called_once()
        x,y,w,h=ctx.r._press.call_args.args[1];self.assertTrue(552<=x<x+w<=727)
        for labels in (items[:1]+items[-1:], [("重新挑战",(760,481,92,24),1.)]):
            ctx=self.ctx(seen)
            with patch("longniang_pcr.maze.eyes.ocr.read_items",return_value=labels):
                battle.on_use_relic(ctx,seen)
            ctx.r._press.assert_not_called()
        ctx=self.ctx(seen)
        with patch("longniang_pcr.maze.eyes.ocr.read_items",side_effect=[items,items[:1]+items[-1:]]):
            battle.on_use_relic(ctx,seen)
        ctx.r._press.assert_not_called()

    def test_fallback_never_pushes_battle_skip(self):
        for x,y in ((810,590),(780,642)):
            items=[("跳过",(x,y,50,28),.94)]
            self.assertIsNone(afk.decide(items,False,True,True))
        scene=[("跳过",(1140,30,40,20),.94)]
        self.assertEqual(afk.decide(scene,False,True,True).kind,"skip")
        ask=[("是否跳过战斗",(400,300,300,30),.94),("取消",(500,470,60,30),.9),("确认",(710,470,60,30),.9)]
        self.assertEqual(afk.decide(ask,True,False,False,True).kind,"cancel")
        self.assertIsNone(afk.decide(ask[:1]+ask[-1:],True,False,False,True))

    @unittest.skipUnless(os.getenv("LNPCR_DEFEAT_FRAME"),"可指定旧或新国服实际战败图；本次无新版战败实图")
    def test_real_frame(self):
        img=imread(os.environ["LNPCR_DEFEAT_FRAME"])
        seen=Seen(img,self.book.recognize(img))
        self.assertIn(seen.page,("defeat","defeat_relic"))
        for which in ("end","relic" if seen.page=="defeat_relic" else "retry"):
            self.assertIsNotNone(self.eyes.defeat_box(img,which))

if __name__=="__main__":
    unittest.main()
