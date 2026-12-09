import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from longniang_pcr.judge import TeamAnswer
from longniang_pcr.judge.boss import BossBook
from longniang_pcr.judge.judge import Judge
from longniang_pcr.judge.search import SEEDS
from longniang_pcr.maze import battle, team
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.route import Route
from longniang_pcr.maze.state import INSIDE, Fight, Hud, RunState
from longniang_pcr.sim.request import Outcome, RESULT_WIN


class ExperimentalSpeedTest(unittest.TestCase):
    def setUp(self):
        self.opts = RunOptions(experimental_speed=True)
        self.units = {u: SimpleNamespace(talent=(u - 1) % 5 + 1) for u in range(1, 17)}
        self.quest = SimpleNamespace(id=51, kind="extreme", enemies=[SimpleNamespace(hp=100)])
        self.sim = SimpleNamespace(ready=True, run=Mock(side_effect=self.simulate))
        self.log = Mock()
        self.judge = Judge(self.sim, SimpleNamespace(units=self.units), {"judge": {"experimental_speed": True}}, self.log)
        self.judge.gd = SimpleNamespace(units=self.units, npc={}, quests={51: self.quest},
                                        quests_for=lambda kind, *_: [self.quest] if kind == self.quest.kind else [])
        self.state = RunState(stage=INSIDE, area=3, roster=list(range(1, 7)),
                              hud=Hud(chars=6, coins=5000), fight=Fight(kind="extreme", quest=51), roster_hands=0)
        self.ctx = SimpleNamespace(state=self.state, opts=self.opts, judge=self.judge, log=self.log,
                                   services={}, r=Mock(hands=None, hand_asks=[]), eyes=Mock(), keep_going=Mock(),
                                   cfg={"maze": {"defeat_retries": 2}})
        self.ctx.eyes.names.name.side_effect = str

    @staticmethod
    def simulate(battles, *_args, **_kwargs):
        return [Outcome(True, result=RESULT_WIN, frames=1200, damage=100, seed=b.seed) for b in battles]

    def test_single_checkbox_is_opt_in_and_round_trips(self):
        self.assertFalse(RunOptions.from_dict({}).experimental_speed)
        specs = {s["key"]: s for s in RunOptions.specs()}
        spec = specs["experimental_speed"]
        self.assertEqual((spec["kind"], spec["group"]), ("bool", "main"))
        self.assertIn("实验性", spec["label"])
        self.assertTrue(RunOptions.from_dict(self.opts.to_dict(remembered_only=True)).experimental_speed)
        opts, rest = RunOptions.from_args(self.opts.to_args())
        self.assertEqual((opts, rest), (self.opts, []))

    def test_target_scan_reads_only_needed_attributes_and_keeps_other_roster_members(self):
        self.state.fight.teams = [[1, 6]]
        edit = team.Edit(0, phase="scan")
        seen = SimpleNamespace(img=object())
        cards = [ListCard(i, u, False, False, (0, 0, 1, 1), 0) for i, u in enumerate((1, 6), start=1)]
        frame = TeamScreen(tab="fire", cards=cards, row_full=True)
        team._target_scan(self.ctx, frame, edit)
        self.assertEqual(edit.targets, {"fire": {1, 6}})
        self.assertTrue(team._scan(self.ctx, seen, frame, edit))
        team._plan(self.ctx, seen, frame, edit)
        self.assertEqual(edit.queue, [("add", 1), ("add", 2)])
        self.assertEqual(self.state.roster, list(range(1, 7)))
        self.ctx.r.swipe.assert_not_called()

    def test_selected_card_uses_member_badge_when_checkmark_covers_list_badge(self):
        self.state.fight.teams = [[1, 6]]
        edit = team.Edit(0, phase="scan")
        box = (0, 0, 1, 1)
        frame = TeamScreen(tab="fire", members=[box], member_units=[1], member_lent=[False],
                           cards=[ListCard(1, 1, True, False, box, 0, None), ListCard(2, 6, False, False, box, 0)])
        seen = SimpleNamespace(img=object())
        team._target_scan(self.ctx, frame, edit)
        self.assertTrue(team._scan(self.ctx, seen, frame, edit))
        team._plan(self.ctx, seen, frame, edit)
        self.assertEqual(edit.queue, [("add", 2)])

    def test_wrong_borrow_marker_scans_in_place_and_preserves_an_unchanged_plan(self):
        self.state.fight.teams = [[1]]
        box = (0, 0, 1, 1)
        self.ctx.eyes.team.return_value = TeamScreen(tab="fire", cards=[ListCard(1, 1, False, False, box, 0, True)])
        with patch.object(team, "_reopen") as reopen:
            team.on_team(self.ctx, SimpleNamespace(img=object(), page="dlg_team"))
        reopen.assert_not_called()
        self.assertEqual((self.state.roster_hands, self.state.fight.teams), (-1, [[1]]))
        edit = self.ctx.services["edit"]
        self.assertTrue(edit.rescan)
        edit.tabs, edit.pool = ["fire"], [("fire", i, i, i) for i in self.state.roster]
        edit.borrow_known = set(self.state.roster)
        with patch.object(team, "decide") as decide:
            team._plan(self.ctx, SimpleNamespace(img=object()), TeamScreen(), edit)
        decide.assert_not_called()

    def test_corrected_borrow_status_forces_the_preview_to_be_recomputed(self):
        self.state.fight.teams, self.state.fight.reserve = [[1]], [[1], [2], [3]]
        edit = team.Edit(0, phase="plan", tabs=["fire"], rescan=True,
                         pool=[("fire", i, i, i) for i in self.state.roster], lent={1}, borrow_known=set(self.state.roster))
        with patch.object(self.judge, "team", return_value=TeamAnswer([[2]])) as choose:
            team._plan(self.ctx, SimpleNamespace(img=object()), TeamScreen(), edit)
        choose.assert_called_once()
        self.assertEqual(self.state.borrowed, [1])
        self.assertEqual(self.state.fight.teams, [[2]])
        self.assertFalse(self.state.fight.reserve)

    def test_route_queues_work_before_the_next_mark_and_reuses_its_job(self):
        self.state.route = Route([(1, 0), (2, 0), (3, 0)], kinds=["normal", "mark", "extreme"])
        team.pre_route(self.ctx)
        mark = next(iter(self.judge._marks.values()))
        self.assertFalse(mark.urgent)
        self.assertEqual({job[0] for job in self.judge._queue}, {"pre_extreme", "pre_mark"})
        self.state.col = 1
        team.pre_route(self.ctx)
        self.assertIs(next(iter(self.judge._marks.values())), mark)
        self.assertEqual(self.judge._queue[0], mark.spec)
        self.assertTrue(mark.urgent)
        self.state.hud.coins += 100
        team.pre_route(self.ctx)
        self.assertTrue(mark.cancel)
        self.assertNotIn(mark.spec, self.judge._queue)

    def test_exact_extreme_uses_verified_result_without_another_simulation(self):
        self.judge.pre_extremes(self.state, upcoming=True)
        spec = self.judge._queue[0]
        self.assertTrue(self.judge._step(spec))
        prepared = self.judge._full[spec]
        count = self.sim.run.call_count
        self.assertGreater(count, 0)
        result = self.judge.team(self.state)
        self.assertEqual(result.method, "提前算好的极难阵容")
        self.assertEqual(self.sim.run.call_count, count)
        self.state.hud.coins += 1
        self.judge.pre_extremes(self.state, upcoming=True)
        self.assertTrue(prepared.cancel)
        self.assertIs(self.judge._full[self.judge._queue[0]].prev, prepared)
        changed = self.judge.team(self.state)
        self.assertEqual(changed.method, "快速判断")
        self.assertGreater(self.sim.run.call_count, count)

    def test_prepared_mark_answer_compares_only_the_offered_attributes(self):
        self.judge.pre_marks(self.state, urgent=False)
        spec = self.judge._queue[0]
        self.assertTrue(self.judge._step(spec))
        count = self.sim.run.call_count
        offered = ["水属性的随机印记×3", "光属性的随机印记×3", "暗属性的随机印记×3"]
        choice = self.judge.pick_mark(self.state, offered)
        self.assertIn("后台已经算完了", choice.reason)
        self.assertEqual({entry["是什么"] for entry in choice.ranking}, set(offered))
        self.assertEqual(self.sim.run.call_count, count)

    def test_waiting_simulation_yields_to_live_work(self):
        started, release, entered = threading.Event(), threading.Event(), threading.Event()

        def run(battles, *_args, **_kwargs):
            started.set()
            release.wait(3)
            return self.simulate(battles)

        def ask():
            with self.judge._live():
                entered.set()

        self.sim.run.side_effect = run
        self.judge.pre_extremes(self.state, upcoming=True)
        self.judge._thread = threading.Thread(target=self.judge._background, daemon=True)
        front = threading.Thread(target=ask, daemon=True)
        self.judge._thread.start()
        try:
            self.assertTrue(started.wait(3))
            front.start()
            self.assertTrue(self.judge._urgent.wait(3))
            self.assertFalse(entered.is_set())
            release.set()
            self.assertTrue(entered.wait(3))
        finally:
            release.set()
            self.judge.close()
            if front.ident is not None:
                front.join(3)

    def test_boss_reserves_third_only_with_five_seeds_and_restores_it_after_loss(self):
        self.quest.kind = "boss"
        self.state.fight = Fight(kind="boss", quest=51)
        self.state.roster = list(range(1, 16))
        teams = [tuple(range(start, start + 5)) for start in (1, 6, 11)]
        ev = self.judge._ev(self.judge.situation(self.state), [51])
        win = Outcome(True, result=RESULT_WIN, frames=1200, boss_hp=100)
        loss = Outcome(True, result=1, boss_left=50, boss_hp=100)
        for seed in SEEDS:
            ev.memo[teams[0], 51, seed] = win
        for lineup in teams[1:]:
            ev.memo[lineup, 51, SEEDS[0]] = loss
        book = BossBook(ev, 51)
        plan = book.plan([teams[0]])
        ev.memo[teams[0], 51, SEEDS[-1]] = loss
        self.assertFalse(self.judge._boss_answer(ev, 51, plan, [], 0).defer_third)
        ev.memo[teams[0], 51, SEEDS[-1]] = win
        answer = self.judge._boss_answer(ev, 51, plan, [], 0)
        self.assertTrue(answer.defer_third)
        with patch.object(self.judge, "team", return_value=answer):
            self.assertTrue(team.decide(self.ctx))
        self.assertEqual(len(self.state.fight.teams), 2)
        self.assertFalse(self.judge.prepare_retry(self.state))
        with patch.object(battle, "_record"), patch.object(battle.console, "progress"), patch.object(battle, "tap_wait") as retry:
            battle._finish(self.ctx, self.state.fight, False, 15, None)
            battle.on_defeat(self.ctx, SimpleNamespace(img=object()))
        retry.assert_called_once()
        self.assertEqual(self.state.fight.teams, answer.teams)
        self.assertFalse(self.state.fight.reserve)
        self.assertEqual(self.state.fight.attempt, 1)

    def test_boss_first_challenge_finishes_seed_checks_before_sending_three_teams(self):
        self.quest.kind = "boss"
        self.state.fight = Fight(kind="boss", quest=51)
        self.state.roster = list(range(1, 16))
        first, second, third = [tuple(range(start, start + 5)) for start in (1, 6, 11)]
        ev = self.judge._ev(self.judge.situation(self.state), [51])
        win = Outcome(True, result=RESULT_WIN, frames=1200, boss_hp=100)
        loss = Outcome(True, result=1, boss_left=50, boss_hp=100)
        for lineup, result in ((first, win), (second, loss), (third, loss)):
            ev.memo[lineup, 51, SEEDS[0]] = result
        plan = BossBook(ev, 51).plan([first])
        partial = self.judge._boss_answer(ev, 51, plan, [], 0)
        self.assertIn("已复核 1/5 个种子，赢 1 次", partial.reason)
        self.assertFalse(partial.defer_third)
        self.sim.run.side_effect = lambda battles, *_args, **_kwargs: [win] * len(battles)
        with patch("longniang_pcr.judge.boss.quick_boss", return_value=plan):
            answer = self.judge.team(self.state)
        self.assertTrue(answer.defer_third)
        jobs = self.sim.run.call_args.args[0]
        self.assertEqual([(job.team, job.seed) for job in jobs], [(first, s) for s in SEEDS[1:]])

    def test_checkbox_off_uses_all_boss_teams_and_does_not_queue_route(self):
        self.ctx.opts = RunOptions()
        self.state.fight = Fight(kind="boss", quest=51)
        answer = TeamAnswer([[1], [2], [3]], spare=2, defer_third=True)
        with patch.object(self.judge, "team", return_value=answer):
            team.decide(self.ctx)
        team.pre_route(self.ctx, next_kind="extreme")
        self.assertEqual(self.state.fight.teams, answer.teams)
        self.assertFalse(self.judge._queue)
