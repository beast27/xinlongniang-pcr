"""同类奖励/结算推进：可重复运行的离线反例，不启动模拟器或调用模拟后端。"""
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from longniang_pcr.judge.answers import Choice
from longniang_pcr.maze import common, depart, finish, reward
from longniang_pcr.maze.eyes import Joined, Eyes
from longniang_pcr.maze.state import RunState
from longniang_pcr.ops import runner
from longniang_pcr.ops.vision.pages import PageBook, PageResult
from longniang_pcr.ops.vision import reward as RV


BOXES = [(211 + 370*i, 575, 120, 60) for i in range(3)]


def view(count, group=0, page="recruit_pick"):
    fp = np.eye(3, dtype=np.float32)[group]
    return RV.RewardView(page, count, page, (group,)*3, (fp,)*3,
                         tuple((271 + 370*i, 605) for i in range(3)))


def seen(img, page="recruit_pick", kind="page"):
    return NS(img=img, page=page, res=PageResult(page, page, kind, wait=kind=="wait"))


def badge(n):
    img = np.zeros((720, 1280, 3), np.uint8)
    img[146:180, 570:710] = (80, 100, 230)
    img[149:177, 593:687][RV._REFS[n]] = 255
    return img


def fake_ctx():
    c = NS(state=RunState(), log=Mock(), r=Mock(), judge=Mock(), keep_going=Mock(),
           opts=NS(boss3=False), services={}, eyes=NS())
    c.eyes.names = NS(name=str)
    c.eyes.choose_buttons = lambda _: BOXES
    c.eyes.reward_view = lambda data, page, **kw: data if isinstance(data, RV.RewardView) else None
    c.eyes.reward_remaining = lambda data: data.left if isinstance(data, RV.RewardView) else None
    c.eyes.recruits = lambda data: [NS(unit=u) for u in (10,11,12) if data.labels[0] == 0] or [NS(unit=u) for u in (20,21,22)]
    c.judge.pick_unit.return_value = Choice(0)
    return c


def pick(view_):
    return reward.PendingPick(view_.page, "选人", [10,11,12], 0, "choose 1", view_)


class ContentProgressTest(unittest.TestCase):
    def test_badge_requires_correct_digit_and_background(self):
        for n in (1, 2):
            self.assertEqual(RV.remaining(badge(n)), n)
        img = badge(1)
        roi = img[149:177,593:687]
        roi[:,52:67] = (80,100,230)  # 相同汉字但数字消失 / 非法
        self.assertIsNone(RV.remaining(img))
        img = badge(2); img[146:154,570:710] = 0
        # 轻微边缘变化无保证；整个徽标变灰必须拒绝。
        img[146:180,570:710] = img[146:180,570:710].mean(2,keepdims=True)
        self.assertIsNone(RV.remaining(img))
        self.assertIsNone(RV.remaining(np.zeros_like(img)))

    def test_existing_real_replay_and_result_controls(self):
        root = Path(__file__).resolve().parents[1]
        shots = root / "runtime/local-development/click-confirm-evidence"
        if not shots.exists():
            shots = root.parent / "xinlongniang-pcr/logs/laps/20261225-162721_01_maze/shots"
        files = [next(shots.glob(n+"*"), None) for n in ("0369","0370","0882","0883","0884")]
        if not all(files):
            self.skipTest("缺少本地实战回放")
        imgs = [cv2.imdecode(np.frombuffer(p.read_bytes(),np.uint8),1) for p in files]
        book = PageBook(root/"assets/pages")
        a,b = (RV.view(book, img, "recruit_pick") for img in imgs[:2])
        self.assertEqual((a.left,b.left),(2,1))
        self.assertFalse(RV.same_view(a,b))
        self.assertTrue(RV.same_view(a,a))
        eyes = Eyes(book,None,None,{})
        # 两张点击截图带红圈，覆盖按钮文字；原图 0883 可直接识别。
        self.assertEqual([eyes.result_button(img) for img in imgs[2:]], [None,"close",None])
        scores=[book.find_mark(imgs[2],key)[0] for key in ("result_next","result_close")]
        self.assertGreater(scores[0],scores[1])
        for keys, expected in (({"result_next"},"next"),({"result_close"},"close"),
                               ({"result_next","result_close"},None),(set(),None)):
            eyes.book=NS(marks={"result_next":True,"result_close":True},has_mark=lambda _,key:key in keys)
            self.assertEqual(eyes.result_button(None),expected)

    def test_confirm_requires_count_decrement_and_stable_whole_group(self):
        c = fake_ctx()
        p = reward._progress(c,view(2))
        clock=[0.]
        with patch.object(common.time,"monotonic",side_effect=lambda:clock[0]):
            for t,img,kind in ((0,view(2,1),"page"),(.4,view(2,1),"page"),
                               (.5,view(1,1),"page"),(.9,view(1,1),"wait"),
                               (1.,view(1,1),"page"),(1.4,view(1,2),"page"),
                               (1.5,view(1,1),"page"),(1.65,view(1,1),"page")):
                clock[0]=t
                self.assertFalse(p(seen(img,kind=kind)))
            clock[0]=1.81
            self.assertTrue(p(seen(view(1,1))))
        self.assertEqual(p.confirmed.left,1)
        # 下一题恰好候选相同，计数确凿递减仍是新题；相同计数永远不是。
        p = reward._progress(c,view(2))
        with patch.object(common.time,"monotonic",side_effect=[0.,.31]):
            self.assertFalse(p(seen(view(1))))
            self.assertTrue(p(seen(view(1))))
        self.assertIsNone(reward._progress(c,view(None)))
        self.assertIsNone(reward._progress(c,view(1)))

    def test_real_wait_path_early_confirm_or_real_release(self):
        for advance in (True,False):
            with self.subTest(advance=advance):
                t=[0.]
                def sleep(seconds): t[0]+=seconds
                def look():
                    return seen(view(1,1) if advance and t[0]>=.36 else view(2))
                r=runner.Runner(NS(grabber=NS(name="MuMu 接口")),Mock(),Mock(),Mock(),
                                NS(sleep=sleep,check=Mock()))
                r.look=look
                r.tap=Mock(return_value="tapped")
                r.release=Mock()
                c=fake_ctx(); c.r=r
                progress=reward._progress(c,view(2))
                with patch.object(runner.time,"monotonic",side_effect=lambda:t[0]):
                    result=common.tap_wait(c,seen(view(2)),BOXES[0],"pick",fast=True,
                                           progress=progress,same_content=lambda f: True)
                if advance:
                    self.assertEqual(result,"tapped")
                    self.assertLess(t[0],1.)
                    r.release.assert_not_called()
                    self.assertEqual(r.log.event.call_args.kwargs["action"],"content_advance")
                else:
                    self.assertEqual(result,"stuck")
                    self.assertAlmostEqual(t[0],10.)
                    r.release.assert_called_once()

    def test_prepress_guard_rejects_same_page_but_new_group(self):
        img=np.zeros((720,1280,3),np.uint8)
        r=runner.Runner(NS(size=(1280,720)),Mock(),Mock(),Mock(),Mock(),step_mode=False)
        r.human.react_delay.return_value=0.
        before=runner.Seen(img,PageResult("recruit_pick","pick","page"))
        r.look=lambda: runner.Seen(img,PageResult("recruit_pick","pick","page"))
        r._press=Mock()
        self.assertEqual(r.tap(before,BOXES[0],"old",same_content=lambda _:False),"changed")
        r._press.assert_not_called()
        self.assertEqual(r.log.event.call_args.kwargs["why"],"content")

    def test_consecutive_recruit_commits_before_next_choice_and_aggregate(self):
        c=fake_ctx()
        def judge(s,opts):
            self.assertEqual(s.roster, [] if opts[0]==10 else [10])
            return Choice(0)
        c.judge.pick_unit.side_effect=judge
        def tap(_ctx,_seen,_box,_label,**kw):
            if kw["progress"]:
                with patch.object(common.time,"monotonic",side_effect=[0.,.31]):
                    self.assertFalse(kw["progress"](seen(view(1,1))))
                    self.assertTrue(kw["progress"](seen(view(1,1))))
                self.assertFalse(kw["same_content"](seen(view(1,1))))
            else:
                kw["on_arrival"](seen(None,"dlg_join"))
            return "tapped"
        with patch.object(reward,"tap_wait",side_effect=tap):
            reward.on_recruit(c,seen(view(2)))
            reward.on_recruit(c,seen(view(1,1)))
        self.assertEqual(c.state.roster,[10,20])
        self.assertEqual(c.services["recruit_commits"],[(10,True),(20,True)])
        c.eyes.joined=lambda _: [Joined(10),Joined(20)]
        with patch.object(depart,"tap_key",side_effect=["stuck","tapped"]):
            depart.on_join(c,seen(None,"dlg_join"))
            depart.on_join(c,seen(None,"dlg_join"))
        self.assertEqual(c.state.roster,[10,20])
        self.assertEqual(c.state.unknown_joins,0)
        c.judge.precompute.assert_called_once()
        self.assertNotIn("recruit_commits",c.services)

    def test_stuck_retries_old_selection_not_new_judge_late_commit_once(self):
        c=fake_ctx()
        v=view(2)
        p=pick(v)
        with patch.object(reward,"tap_wait",return_value="stuck"):
            reward._perform(c,seen(v),BOXES,p)
            self.assertTrue(reward._pending_before(c,seen(v)))
        self.assertEqual(c.state.roster,[])
        c.judge.pick_unit.assert_not_called()
        def wait(_page,_time,**kw):
            with patch.object(common.time,"monotonic",side_effect=[0.,.31]):
                self.assertFalse(kw["progress"](seen(view(1,1))))
                self.assertTrue(kw["progress"](seen(view(1,1))))
            return True
        c.r.wait_leave.side_effect=wait
        self.assertTrue(reward._pending_before(c,seen(view(1,1))))
        self.assertEqual(c.state.roster,[10])
        self.assertFalse(reward._pending_before(c,seen(view(1,1))))
        self.assertEqual(c.services["recruit_commits"],[(10,True)])

    def test_same_counter_changed_group_not_retried_and_unknown_count_not_retried(self):
        for original,new in ((view(2),view(2,1)),(view(None),view(None))):
            c=fake_ctx();p=pick(original)
            c.services["reward_pending"]=p
            c.r.wait_leave.return_value=False
            with patch.object(reward,"tap_wait") as tap:
                for _ in range(2):
                    self.assertTrue(reward._pending_before(c,seen(new)))
                with self.assertRaises(runner.Halt):
                    reward._pending_before(c,seen(new))
                tap.assert_not_called()
            self.assertEqual(c.state.roster,[])

    def test_aggregate_partial_and_stable_mismatch(self):
        for rows,expected,unknown in (([Joined(10),Joined(None)],[5,10,20],0),
                                      ([Joined(10),Joined(30)],[5,10,30],0)):
            c=fake_ctx();s=c.state;s.roster=[5,10,20];s.borrowed=[20];s.roster_hands=8
            c.services["recruit_commits"]=[(10,True),(20,True)]
            c.eyes.joined=lambda _:rows
            with patch.object(depart,"tap_key",return_value="stuck") as tap:
                for _ in range(4): depart.on_join(c,seen(None,"dlg_join"))
            self.assertEqual(s.roster,expected)
            self.assertEqual(s.unknown_joins,unknown)
            c.judge.precompute.assert_called_once()
            if 30 in expected:
                self.assertEqual(s.borrowed,[])
                self.assertEqual(s.roster_hands,-1)

    def test_relic_advance_and_aggregate_dedup(self):
        c=fake_ctx()
        for count, number in ((2,101),(1,102)):
            v=view(count,page="relic_pick")
            p=reward.PendingPick("relic_pick","选遗物",[number,103,104],0,"pick",v)
            def tap(*_a,**kw):
                if kw["progress"]:
                    with patch.object(common.time,"monotonic",side_effect=[0.,.31]):
                        self.assertFalse(kw["progress"](seen(view(1,1,"relic_pick"),"relic_pick")))
                        self.assertTrue(kw["progress"](seen(view(1,1,"relic_pick"),"relic_pick")))
                else:
                    kw["on_arrival"](seen(None,"dlg_items"))
                return "tapped"
            with patch.object(reward,"tap_wait",side_effect=tap):
                reward._perform(c,seen(v,"relic_pick"),BOXES,p)
        depart.note_relics(c,[101,102])
        self.assertEqual(c.state.relics,[101,102])

    def test_aggregate_transient_mismatch_does_not_remove_existing(self):
        c=fake_ctx();s=c.state;s.roster=[5,10,20]
        c.services["recruit_commits"]=[(10,True),(20,True)]
        rows=iter(([Joined(10),Joined(30)],[Joined(10),Joined(20)]))
        c.eyes.joined=lambda _:next(rows)
        with patch.object(depart,"tap_key",return_value="stuck") as tap:
            depart.on_join(c,seen(None,"dlg_join"))
            tap.assert_not_called()
            self.assertEqual(s.roster,[5,10,20])
            depart.on_join(c,seen(None,"dlg_join"))
        self.assertEqual(s.roster,[5,10,20])
        c.judge.precompute.assert_called_once()

    def test_partial_card_view_requires_visual_and_manual_does_not_guess(self):
        c=fake_ctx()
        old=view(2);p=pick(old);p.view=None
        with patch.object(reward,"tap_wait") as tap:
            reward._perform(c,seen(old),BOXES,p)
            tap.assert_not_called()
        self.assertEqual(c.state.roster,[])
        p=pick(old)
        def manual(*_a,**kw):
            with patch.object(common.time,"monotonic",side_effect=[0.,.31]):
                self.assertFalse(kw["progress"](seen(view(1,1))))
                self.assertTrue(kw["progress"](seen(view(1,1))))
            return "manual"
        with patch.object(reward,"tap_wait",side_effect=manual):
            reward._perform(c,seen(old),BOXES,p)
        self.assertEqual(c.state.roster,[])
        self.assertEqual(c.services["recruit_commits"],[(None,False)])

    def test_detected_user_intervention_does_not_attribute_choice(self):
        c=fake_ctx(); c.r.hands=NS(hits=12)
        p=pick(view(2))
        def tap(*_a,**kw):
            c.r.hands.hits += 1
            with patch.object(common.time,"monotonic",side_effect=[0.,.31]):
                self.assertFalse(kw["progress"](seen(view(1,1))))
                self.assertTrue(kw["progress"](seen(view(1,1))))
            return "tapped"
        with patch.object(reward,"tap_wait",side_effect=tap):
            reward._perform(c,seen(view(2)),BOXES,p)
        self.assertEqual(c.state.roster,[])
        self.assertEqual(c.services["recruit_commits"],[(None,False)])

    def test_r01_missing_buttons_preserve_slots_all_three_reward_types(self):
        for kind,page in (("选人","recruit_pick"),("选遗物","relic_pick"),("印记","relic_pick")):
            for missing in range(3):
                for selected in range(3):
                    c=fake_ctx()
                    c.state.tmp.settle_tries=8
                    c.eyes.choose_buttons=lambda _:[b for i,b in enumerate(BOXES) if i!=missing]
                    v=view(1,page=page)
                    p=reward.PendingPick(page,kind,[10,11,12],selected,"pick",v)
                    mapped=reward._buttons(c,seen(v,page),"test")
                    self.assertIsNone(mapped[missing])
                    def tap(_c,_s,box,_label,**kw):
                        self.assertEqual(box,BOXES[selected])
                        self.assertTrue(kw["same_content"](seen(v,page)))
                        kw["on_arrival"](seen(None,"dlg_join" if kind=="选人" else "dlg_items"))
                        return "tapped"
                    with patch.object(reward,"tap_wait",side_effect=tap) as run:
                        reward._perform(c,seen(v,page),mapped,p)
                    self.assertEqual(run.call_count,int(selected!=missing))

    def test_r01_absent_selected_slot_waits_without_more_judging(self):
        c=fake_ctx();c.state.tmp.settle_tries=8
        c.eyes.choose_buttons=lambda _: BOXES[1:]
        with patch.object(reward,"tap_wait") as tap:
            for _ in range(3):
                reward.on_recruit(c,seen(view(1)))
            tap.assert_not_called()
        c.judge.pick_unit.assert_called_once()
        c.eyes.choose_buttons=lambda _:BOXES
        def ok(*_a,**kw):
            kw["on_arrival"](seen(None,"dlg_join"));return "tapped"
        with patch.object(reward,"tap_wait",side_effect=ok):
            reward.on_recruit(c,seen(view(1)))
        self.assertEqual(c.state.roster,[10])
        self.assertEqual(c.judge.pick_unit.call_count,2)

    def test_r01_real_screenshot_masks_left_middle_right_for_all_types(self):
        root=Path(__file__).resolve().parents[1]
        shots=root/"runtime/local-development/click-confirm-evidence"
        files=[next(shots.glob(n+"*"),None) for n in ("0369","0060","0036")]
        if not all(files): self.skipTest("缺少本地实图")
        from longniang_pcr.ops.vision.pages import to_norm
        book=PageBook(root/"assets/pages");e=Eyes(book,None,None,{})
        for file,kind,page in zip(files,("选人","选遗物","印记"),("recruit_pick","relic_pick","relic_pick")):
            img=to_norm(cv2.imdecode(np.frombuffer(file.read_bytes(),np.uint8),1))
            buttons=e.choose_buttons(img)
            self.assertEqual(len(buttons),3)
            for i,(x,y,w,h) in enumerate(buttons):
                masked=img.copy()
                masked[int(y)-4:int(y+h)+5,int(x)-4:int(x+w)+5]=0
                mapped=RV.slots(e.choose_buttons(masked))
                self.assertIsNone(mapped[i])
                self.assertEqual([j for j,b in enumerate(mapped) if b], [j for j in range(3) if j!=i])
                c=fake_ctx();c.eyes.choose_buttons=e.choose_buttons
                c.eyes.reward_view=e.reward_view;c.eyes.reward_remaining=e.reward_remaining
                for choose in range(3):
                    p=reward.PendingPick(page,kind,[10,11,12],choose,"choose",e.reward_view(masked,page))
                    c.services.clear()
                    def tap(_c,_s,box,_l,**kw):
                        self.assertEqual(box,mapped[choose])
                        self.assertTrue(kw["same_content"](seen(masked,page)))
                        kw["on_arrival"](seen(None,"dlg_join" if kind=="选人" else "dlg_items"))
                        return "tapped"
                    with patch.object(reward,"tap_wait",side_effect=tap) as run:
                        reward._perform(c,seen(masked,page),mapped,p)
                    self.assertEqual(run.call_count,int(choose!=i))

    def test_r02_actual_partial_old_group_never_pressed_on_next_group(self):
        root=Path(__file__).resolve().parents[1]
        shots=root/"runtime/local-development/click-confirm-evidence"
        files=[next(shots.glob(n+"*"),None) for n in ("0369","0370")]
        if not all(files): self.skipTest("缺少本机实际截图")
        from longniang_pcr.ops.vision.pages import to_norm
        before,after=[to_norm(cv2.imdecode(np.frombuffer(p.read_bytes(),np.uint8),1)) for p in files]
        old=before.copy();old[146:180,570:710]=0;old[345:439,100:435]=0
        book=PageBook(root/"assets/pages")
        c=fake_ctx();e=Eyes(book,None,None,{})
        c.eyes.choose_buttons=e.choose_buttons
        c.eyes.reward_view=e.reward_view
        c.eyes.reward_remaining=e.reward_remaining
        self.assertIsNone(e.reward_view(old,"recruit_pick"))
        self.assertIsNone(e.reward_remaining(old))
        same_counter=after.copy();same_counter[146:180,570:710]=0
        for new,accepted in ((old,True),(after,False),(same_counter,False)):
            p=reward.PendingPick("recruit_pick","选人",[10,11,12],0,"old",None)
            btns=RV.slots(e.choose_buttons(old))
            def tap(_c,_s,_b,_l,**kw):
                ok=kw["same_content"](seen(new))
                self.assertEqual(ok,accepted)
                if ok:
                    kw["on_arrival"](seen(None,"dlg_join"))
                    return "tapped"
                return "changed"
            c.state.roster.clear();c.services.clear()
            with patch.object(reward,"tap_wait",side_effect=tap):
                reward._perform(c,seen(old),btns,p)
            self.assertEqual(c.state.roster,[10] if accepted else [])
        # Partial old group still may have a trustworthy count; count alone does not replace images.
        old[146:180,570:710]=before[146:180,570:710]
        same_counter[146:180,570:710]=before[146:180,570:710]
        self.assertEqual(e.reward_remaining(old),e.reward_remaining(same_counter))
        p=reward.PendingPick("recruit_pick","选人",[10,11,12],0,"old",None)
        with patch.object(reward,"tap_wait") as tap:
            tap.side_effect=lambda *a,**kw: "changed" if not kw["same_content"](seen(same_counter)) else self.fail("只靠相同次数错误放行")
            reward._perform(c,seen(old),RV.slots(e.choose_buttons(old)),p)

    def test_r02_partial_new_group_with_verified_decrement_still_advances(self):
        root=Path(__file__).resolve().parents[1]
        shots=root/"runtime/local-development/click-confirm-evidence"
        p=next(shots.glob("0370*"),None)
        if p is None:self.skipTest("缺少本机实图")
        from longniang_pcr.ops.vision.pages import to_norm
        img=to_norm(cv2.imdecode(np.frombuffer(p.read_bytes(),np.uint8),1))
        img[345:439,100:435]=0
        c=fake_ctx();e=Eyes(PageBook(root/"assets/pages"),None,None,{})
        c.eyes.choose_buttons=e.choose_buttons;c.eyes.reward_view=e.reward_view
        c.eyes.reward_remaining=e.reward_remaining
        self.assertIsNone(e.reward_view(img,"recruit_pick"))
        self.assertEqual(e.reward_remaining(img),1)
        tracker=reward._progress(c,view(2))
        with patch.object(common.time,"monotonic",side_effect=[0.,.31]):
            self.assertFalse(tracker(seen(img)))
            self.assertTrue(tracker(seen(img)))
        self.assertEqual(tracker.confirmed.left,1)

    def test_r03_recovery_without_receipt_never_credits_old_choice(self):
        for kind,page,receipt in (("选人","recruit_pick","dlg_join"),("选遗物","relic_pick","dlg_items"),("印记","relic_pick","dlg_items")):
            for arrival in ("dlg_daychange","home",receipt):
                c=fake_ctx();v=view(1,page=page)
                p=reward.PendingPick(page,kind,[10,11,12],0,"pick",v)
                def tap(*_a,**kw):
                    kw["on_arrival"](seen(None,arrival));return "tapped"
                with patch.object(reward,"tap_wait",side_effect=tap):
                    reward._perform(c,seen(v,page),BOXES,p)
                if arrival!=receipt:
                    self.assertFalse(c.state.roster or c.state.relics or c.state.tmp.mark_wait_until)
                    self.assertIn((kind,arrival),c.services["reward_unverified"])
                    self.assertFalse(c.state.synced)
                    reward.observe_reward_flow(c,seen(None,"dlg_daychange"))
                    self.assertTrue(c.services["reward_unverified"])
                else:
                    self.assertNotIn("reward_unverified",c.services)
                    self.assertTrue(c.state.roster or c.state.relics or c.state.tmp.mark_wait_until)

    def test_r04_partial_or_excess_receipt_unknown_bounds(self):
        cases=([None],[20],[None,None],[10,20,None],[10,20,30],[None,None,None])
        for rows,expected in zip(cases,(0,0,0,1,0,1)):
            c=fake_ctx();s=c.state;s.roster=[10,20];s.tmp.join_tries=2
            c.services["recruit_commits"]=[(10,True),(20,True)]
            c.eyes.joined=lambda _: [Joined(u) for u in rows]
            with patch.object(depart,"tap_key",return_value="stuck"):
                depart.on_join(c,seen(None,"dlg_join"))
                depart.on_join(c,seen(None,"dlg_join"))
            self.assertEqual(s.unknown_joins,expected,rows)
            self.assertEqual(set(s.roster),{10,20}|{u for u in rows if u is not None})
            if len(rows)<2:self.assertEqual(s.roster_hands,-1)

    def test_result_next_close_and_animation_no_false_success(self):
        c=fake_ctx(); c.state.cleared=True
        c.eyes.result_button=lambda x:x
        with patch.object(finish,"tap_key") as tap:
            finish.on_result(c,seen("next","result"))
            kw=tap.call_args.kwargs
            tracker=kw["progress"]
            self.assertFalse(kw["same_content"](seen("close","result")))
            self.assertTrue(kw["same_content"](seen("next","result")))
            with patch.object(common.time,"monotonic",side_effect=[0.,.4,1.,1.31]):
                self.assertFalse(tracker(seen("close","result")))
                self.assertFalse(tracker(seen(None,"result")))
                self.assertFalse(tracker(seen("close","result")))
                self.assertTrue(tracker(seen("close","result")))
            self.assertEqual(tracker.confirmed,"close")
