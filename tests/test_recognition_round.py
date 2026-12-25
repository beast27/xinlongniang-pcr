"""胜利、滚动招募回执、按当前层极难特征识别。不向模拟器发送操作。"""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

from longniang_pcr.maze import battle, common, depart, extreme_id
from longniang_pcr.maze.eyes import Eyes, Joined
from longniang_pcr.maze.state import Fight, RunState
from longniang_pcr.ops.layout import BOX
from longniang_pcr.ops.runner import Halt, Runner, Seen
from longniang_pcr.ops import runner
from longniang_pcr.ops.vision import cards, extreme as ex
from longniang_pcr.ops.vision.pages import PageBook, PageResult
from longniang_pcr.ops.imgio import imread
from longniang_pcr.sim.gamedata import GameData


def frame(page, image, **kw):
    return Seen(image, PageResult(page,page,"page",**kw))


def ctx():
    return NS(r=Mock(), state=RunState(), log=Mock(), judge=Mock(), opts=NS(boss3=False),
              services={}, eyes=NS(names=NS(name=str)), keep_going=Mock())


def quest(qid, units):
    return NS(id=qid, enemies=[NS(unit=u,name=ex.NAMES.get(u,"杂兵")) for u in units])


class Victory(unittest.TestCase):
    def test_only_the_button_may_enable_real_tap(self):
        c=ctx()
        win=frame("win",None)
        button=frame("win_next",None,hits={"win_next_btn":(.993,(1045,640))})
        c.r.wait_leave.return_value=True
        with patch.object(battle,"tap_key") as tap:
            for kind,area in (("normal",1),("extreme",4),("boss",3),("boss",5)):
                c.state.fight=Fight(kind=kind);c.state.area=area
                battle.on_win(c,win); self.assertTrue(c.state.fight.result)
            tap.assert_not_called()
            battle.on_win(c,button)
            guard=tap.call_args.kwargs["same_content"]
            self.assertTrue(guard(button))
            self.assertFalse(guard(win))
            self.assertFalse(guard(frame("win_next",None)))
            self.assertFalse(guard(frame("win_next",None,busy=True,hits=button.res.hits)))
        c.judge.seal_lap.assert_called_once_with("final_win")

    def test_button_layout_change_cannot_click_stale_box(self):
        c=ctx()
        normal=frame("win_next",None,hits={"win_next_btn":(.99,(1045,640))})
        boss=frame("win_next",None,hits={"win_next_boss_btn":(.99,(1026,656))})
        for first,other,key in ((boss,normal,"win.next_boss"),(normal,boss,"win.next")):
            with patch.object(battle,"tap_key") as tap:
                battle.on_win(c,first)
                self.assertEqual(tap.call_args.args[2],key)
                guard=tap.call_args.kwargs["same_content"]
                self.assertTrue(guard(first))
                self.assertFalse(guard(other))
                self.assertFalse(guard(frame("win",None)))

    def test_timeout_and_last_frame_race(self):
        c=ctx();w=frame("win",None);c.r.wait_leave.return_value=False;c.r.look.return_value=w
        with patch.object(battle,"tap_key") as tap:
            with self.assertRaises(Halt): battle.on_win(c,w)
            c.r.look.return_value=frame("win_next",None)
            battle.on_win(c,w);tap.assert_not_called()


class Receipts(unittest.TestCase):
    def run_receipts(self,n,with_partial=False):
        c=ctx(); fonts=np.eye(7,dtype=np.float32)
        ids=[104701,110301,133001,134901,109101]
        seen=lambda rows,more=False:frame("dlg_join",(tuple(rows),more))
        c.eyes.join_view=lambda im: (tuple(fonts[i] for i in im[0]),im[1],False)
        reads=[]
        def read(im):
            reads.append(im)
            return [Joined(None if with_partial and i==2 and reads.count(im)==1 else ids[i]) for i in im[0]]
        c.eyes.joined=read
        f=seen([0]);second=seen(range(1,min(n,3)+1),n==4);end=seen([2,3,4]) if n==4 else second
        c.r.swipe.return_value="tapped"
        clock=[0.]
        def now():clock[0]+=.35;return clock[0]
        def press(_c,current,*args,**kw):
            self.assertTrue(kw["same_content"](current))
            if current.img==f.img:
                self.assertFalse(kw["same_content"](second))
                self.assertFalse(kw["progress"](second))
                self.assertTrue(kw["progress"](second))
                return "tapped"
            return "stuck"  # 真正点不掉时再进一次，不能重算、重复加人。
        with patch.object(common.time,"monotonic",side_effect=now),patch.object(depart,"tap_key",side_effect=press):
            depart.on_join(c,f);depart.on_join(c,f)
            self.assertEqual(c.state.roster,[ids[0]])
            for _ in range(2+int(with_partial)):depart.on_join(c,second)
            if n==4:
                self.assertEqual(c.state.roster,[ids[0]])
                self.assertTrue(c.r.swipe.called)
                for _ in range(4):depart.on_join(c,end)
            else:depart.on_join(c,end)
            self.assertEqual(c.state.roster,ids[:n+1])
            self.assertEqual(c.state.unknown_joins,0)
            self.assertEqual(c.judge.precompute.call_count,2)
            self.assertEqual(c.r.swipe.call_count,int(n==4))

    def test_two_and_three_and_scrolled_four(self):
        for n in (2,3,4):
            with self.subTest(n=n): self.run_receipts(n)

    def test_partial_ocr_recovered_before_closing(self):
        self.run_receipts(3,True)

    def test_no_click_on_blanks_animations_or_busy(self):
        c=ctx();c.eyes.join_view=lambda _:None
        with patch.object(depart,"tap_key") as tap,patch.object(common.time,"monotonic",side_effect=[0.,9.]):
            depart.on_join(c,frame("dlg_join",None,busy=True))
            with self.assertRaises(Halt):depart.on_join(c,frame("dlg_join",None))
            tap.assert_not_called()


class Extreme(unittest.TestCase):
    def test_database_ambiguity_count_and_shuffled_slot(self):
        q=quest(10,[265000,313709]); changed=quest(11,[265000,313709]); double=quest(12,[322702,313709])
        self.assertEqual(extreme_id.resolve([q],313709,2,1)[0],10)
        for qs,count,slot in (([q,changed],2,1),([q],5,None),([q],2,0),([double],2,1),([],2,None)):
            self.assertIsNone(extreme_id.resolve(qs,313709,count,slot)[0])

    def test_ocr_exact_roles_and_disagreements(self):
        for label,expect in (("★5 栞(魔法少女)的暗影",612301),("栞的暗影",None),("凯露（公主）的暗影",None),
                             ("治愈·遗物",None),("胡桃的暗影",602101),("克蕾琪塔的暗影",618001),
                             ("美空",313709),("黄蜂女王",322702)):
            with patch.object(ex.ocr,"label_reads",return_value=[("a",label),("b",label)]):
                self.assertEqual(ex.read_detail(None)[0],expect)
        with patch.object(ex.ocr,"label_reads",return_value=[("a","美空"),("b","黄蜂女王")]):
            self.assertIsNone(ex.read_detail(None)[0])

    def test_special_positive_vs_same_device_and_unknown_negative(self):
        img=np.zeros((720,1280,3),np.uint8)
        for special,shadow,dev in ((313709,612001,265000),(322702,602101,261000)):
            c=ctx();c.judge.difficulty=5
            special_q=quest(88,[dev,special]);five=quest(77,[11,12,shadow,13,dev])
            c.judge.gd.quests_for.return_value=[special_q,five]
            for count,scores,expected in [(2,{special:.98},88),(5,{shadow:.96},77),
                                           (5,{special:.98},None),(2,{shadow:.95},None),
                                           (2,{},None),(5,{},None)]:
                c.eyes.can_read_detail=lambda:False
                c.eyes.extreme_scene=lambda _:(list(range(count)),scores)
                got,_,_=extreme_id.identify(c,frame("battle_ready",img),4,"回复装置")
                self.assertEqual(got,expected,(count,scores))

    def test_weak_and_conflicting_art_does_not_choose(self):
        self.assertIsNone(ex.identify_art({612301:.80})[0])
        self.assertIsNone(ex.identify_art({612301:.92,612001:.87})[0])

    def detail_return(self, choose):
        # 只重放日志中的克蕾琪塔第三层阵容、第五站位；图片为受控场景守卫输入，不冒充该局原图。
        img=np.zeros((720,1280,3),np.uint8);other=img.copy();other[210:419]=255
        ready=frame("battle_ready",img);detail=frame("dlg_monster",img)
        wrong=frame("battle_ready",other)
        boxes=[(275+i*200,408,22,27) for i in range(5)]
        c=ctx();clock=[0.];closed=[None];look_times=[]
        def sleep(seconds):clock[0]+=seconds
        c.r=Runner(NS(grabber=NS(name="MuMu 接口")),Mock(),Mock(),c.log,
                   NS(check=Mock(),sleep=sleep),step_mode=False)
        c.r.release=Mock()
        c.eyes.extreme_scene=lambda im: (boxes,{})
        c.eyes.can_read_detail=lambda:True
        c.eyes.extreme_detail=lambda _:(618001,[("单行·描字","克蕾琪塔的暗影"),("单行·原图","克蕾琪塔的暗影")])
        q=quest(770320801,[250300,250600,262000,606701,618001])
        c.judge.difficulty=5;c.judge.gd.quests_for.return_value=[q]
        def tap(old,box,_label,*args,**kw):
            if old.page=="battle_ready":
                self.assertEqual(box,boxes[4]);self.assertTrue(kw["same_content"](old))
            else:
                self.assertEqual(box,BOX["monster.close"]);closed[0]=clock[0]
            return "tapped"
        def look():
            if closed[0] is None:return detail
            t=clock[0]-closed[0];look_times.append(t)
            return choose(t,ready,wrong,detail,c)
        c.r.tap=Mock(side_effect=tap);c.r.look=look
        with patch.object(runner.time,"monotonic",side_effect=lambda:clock[0]):
            got,_,still=extreme_id.identify(c,ready,3,"破防装置")
        c.r.release.assert_not_called()
        self.assertEqual(c.r.tap.call_count,2)  # 只有详情打开、关闭；无再点详情/挑战/补抬手
        return got,still,clock[0]-closed[0],look_times

    def test_detail_probe_really_returns_before_selecting_a_quest(self):
        for label,choose,expected in (
                ("same",lambda t,s,w,d,c:s,770320801),
                ("other",lambda t,s,w,d,c:frame("map",s.img),None),
                ("wrong enemies",lambda t,s,w,d,c:w,None),
                ("still detail",lambda t,s,w,d,c:d,None),
                ("manual change",lambda t,s,w,d,c:(c.r.hand_asks.append(.1) or s),None)):
            with self.subTest(label=label):
                got,still,elapsed,_=self.detail_return(choose)
                self.assertEqual((got,still),(expected,expected is not None))
                self.assertLessEqual(elapsed,extreme_id.DETAIL_RETURN_WINDOW)
                if label in ("same","other"):self.assertEqual(elapsed,0.)
                else:self.assertAlmostEqual(elapsed,1.5)

    def test_detail_close_timing_real_log_regression(self):
        # 真日志按关闭 638.325 s、首次识别失败 638.884 s（+0.559 s）、
        # 恢复战前页 639.186 s（+0.861 s）的时序驱动；首个不完整阵容并非真实截图。
        got,still,elapsed,reads=self.detail_return(
            lambda t,s,w,d,c:d if t < .559 else w if t < .861 else s)
        self.assertEqual((got,still),(770320801,True))
        self.assertTrue(any(.559<=t<.861 for t in reads))
        self.assertGreaterEqual(elapsed,.861)
        self.assertLess(elapsed,1.3)  # 一旦确认即可结束，不等满 1.5 s

    def test_two_phase_device_only_no_lookup_no_fast_exact(self):
        c=ctx();s=c.state;s.area=4;f=Fight(kind="extreme"); img=np.zeros((720,1280,3),np.uint8)
        c.eyes.enemy=lambda _:{'bar':False,'name':'回复装置','how':'lineup'}
        c.eyes.extreme_scene=lambda _:([],{})
        c.judge.gd.quests_for.return_value=[quest(17,[265000,313709])]
        c.judge.difficulty=5
        self.assertTrue(battle._read_enemy(c,frame("battle_ready",img),f))
        self.assertIsNone(f.quest);c.judge.quest_of.assert_not_called()

    def test_single_enemy_without_long_bar_is_not_forced_to_multi(self):
        c=ctx();c.judge.gd.quests_for.return_value=[quest(17,[310707])];c.judge.difficulty=5
        c.judge.quest_of.return_value=17;c.eyes.extreme_scene=lambda _:([object()],{})
        self.assertEqual(extreme_id.identify(c,frame("battle_ready",None),3,"好朋友X")[0],17)

    def test_untouched_name_bar_normal_and_boss(self):
        for kind,name,bar,expected in (("normal","护盾装置",False,None),("extreme","好朋友X",True,100),
                                       ("extreme","岛鲸",True,100),("boss","厄勒克特拉夫人",False,100)):
            c=ctx();c.judge.quest_of.return_value=100;c.eyes.enemy=lambda _:dict(name=name,bar=bar)
            f=Fight(kind=kind)
            self.assertTrue(battle._read_enemy(c,frame("battle_ready",None),f));self.assertEqual(f.quest,expected)


@unittest.skipUnless(os.getenv("LNPCR_RECOGNITION_DB"),"需指定本机国服快照")
class RealDatabase(unittest.TestCase):
    def test_five_floors_match_on_unit_not_quest_suffix(self):
        gd=GameData.load(Path(os.environ["LNPCR_RECOGNITION_DB"]))
        found=0
        for area in range(1,6):
            qs=gd.quests_for("extreme",area,5)
            for unit in [*ex.SHADOW,*ex.SPECIAL]:
                count=2 if unit in ex.SPECIAL else 5
                q,_,_=extreme_id.resolve(qs,unit,count)
                if unit in ex.SPECIAL and area<4:self.assertIsNone(q);continue
                self.assertIn(q,[a.id for a in qs]);found+=1
        self.assertEqual(found,34)


@unittest.skipUnless(os.getenv("LNPCR_RECOGNITION_REPLAY"),"需指定现有 GPU 跑批截图")
class RealFrames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=Path(os.environ["LNPCR_RECOGNITION_REPLAY"]);cls.book=PageBook("assets/pages")
    def test_real_45_buttons_and_3_red_annotation_controls(self):
        # 3 张旧 WIN 图是带红色日志框、笔画被划过的双队按钮，不是真正“无按钮”的实机图。
        for key,n,expected in (("*_win_next_*.jpg",45,"win_next"),("*_win_[0-9]*.jpg",3,"win")):
            files=list(self.root.glob("*/shots/"+key));self.assertEqual(len(files),n)
            for p in files:
                r=self.book.recognize(imread(p))
                self.assertEqual(r.page,expected,p.name)
                self.assertEqual("win_next_btn" in r.hits,expected=="win_next")
                self.assertNotIn("win_next_boss_btn",r.hits)

    def test_real_other_blue_buttons_are_not_victory_next(self):
        # 准备页也有相似蓝色按钮；整个真实画面不能被认成结果页。
        images=list(self.root.glob("*/shots/*_battle_ready_*.jpg"))
        images+=list(self.root.glob("*/shots/*_defeat_*.jpg"))
        images+=list(sorted(self.root.glob("*/shots/*_map_*.jpg")))[:8]
        self.assertEqual(len(images),39)
        for p in images:
            r=self.book.recognize(imread(p))
            self.assertNotEqual(r.page,"win_next",p.name)
            self.assertNotIn("win_next_boss_btn",r.hits,p.name)
    def test_actual_fourth_clipped_and_three_other_lengths(self):
        counts={}
        for p in self.root.glob("*/shots/*dlg_join*.jpg"):
            img=imread(p);key=(len(cards.join_rows(img)),cards.join_scroll_bounds(img)[0]);counts[key]=1+counts.get(key,0)
        self.assertEqual(counts,{(1,False):38,(2,False):3,(3,False):16,(3,True):1})
    def test_scrolled_fourth_row_control_at_non_grid_y(self):
        # 用真实截图片段构造“已滚到底”的受控位置。第四格示例不是历史实战的第四个角色。
        from longniang_pcr.ops.vision.pages import to_norm
        top=to_norm(imread(next(self.root.glob("*/shots/0161_dlg_join_6475.jpg"))))
        extra=to_norm(imread(next(self.root.glob("*/shots/0160_dlg_join_6474.jpg"))))
        # 四行列表向上滚了 66 px；第二/三行仍重叠，第四行刚好完整露出。
        scrolled=top.copy()
        bank=np.concatenate([top[215:497,334:932],extra[215:309,334:932]],axis=0)
        scrolled[215:525,334:932]=bank[66:376]
        scrolled[227:512,937:941]=top[227:512,937:941][::-1]
        first,final=cards.join_rows(top),cards.join_rows(scrolled)
        self.assertEqual((len(first),len(final)),(3,3))
        self.assertEqual(cards.join_scroll_bounds(scrolled),(False,True))
        self.assertTrue(all(cards.same_card(l["fp"],r["fp"])>.98 for l,r in zip(first[1:],final[:2])))
        self.assertGreater(cards.same_card(final[2]["fp"],cards.join_rows(extra)[0]["fp"]),.98)
        self.assertLess(max(cards.same_card(final[2]["fp"],v["fp"]) for v in first),cards.FP_SAME)

    def test_original_lineups_and_non_target_controls(self):
        samples={"0169_battle_ready_":612001,"0372_battle_ready_":606301,"0572_battle_ready_":602901,
                 "0408_battle_ready_":612301,"0463_battle_ready_":612001,"0030_battle_ready_":None}
        for prefix,expected in samples.items():
            files=list(self.root.glob("*/shots/"+prefix+"*.jpg"));self.assertTrue(files,prefix)
            for p in files:
                img=imread(p);boxes,scores=ex.inspect_scene(self.book,img)
                self.assertEqual(ex.identify_art(scores)[0],expected,p.name)
                if expected:self.assertEqual(len(boxes),5)


@unittest.skipUnless(os.getenv("LNPCR_RECOGNITION_LIVE_REPLAY"),"需指定 1.6 实机异常截图目录")
class LiveBossFrames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=Path(os.environ["LNPCR_RECOGNITION_LIVE_REPLAY"])
        cls.book=PageBook("assets/pages")

    def test_real_dual_boss_button_and_safe_click_box(self):
        files=list(sorted(self.root.glob("*.png")))
        self.assertEqual(len(files),16)
        c=ctx()
        for p in files:
            img=imread(p);r=self.book.recognize(img);seen=Seen(img,r)
            self.assertEqual(r.page,"win_next",p.name)
            self.assertIn("win_next_boss_btn",r.hits,p.name)
            self.assertNotIn("win_next_btn",r.hits,p.name)
            with patch.object(battle,"tap_key") as tap:
                battle.on_win(c,seen)
                self.assertEqual(tap.call_args.args[2],"win.next_boss",p.name)
                self.assertTrue(tap.call_args.kwargs["same_content"](seen))
        x,y,w,h=BOX["win.next_boss"]
        # 真图上按钮边框约 x=940..1215,y=642..708 (1280x720)，内缩留足随机点与小幅漂移空间。
        self.assertGreaterEqual(x,960);self.assertLessEqual(x+w,1195)
        self.assertGreaterEqual(y,650);self.assertLessEqual(y+h,699)

    def test_controlled_logo_without_button_never_taps(self):
        from longniang_pcr.ops.vision.pages import to_norm
        p=next(self.root.glob("*win_next_missing.png"))
        # 真实胜利截图的下部按钮区域受控遮盖；这是程序守卫的反例，不是实机录到的无按钮帧。
        img=to_norm(imread(p)).copy()
        img[625:715,932:1250]=0
        r=self.book.recognize(img)
        self.assertEqual(r.page,"win")
        self.assertNotIn("win_next_btn",r.hits);self.assertNotIn("win_next_boss_btn",r.hits)
        c=ctx();c.r.wait_leave.return_value=True
        with patch.object(battle,"tap_key") as tap:
            battle.on_win(c,Seen(img,r))
            tap.assert_not_called()
