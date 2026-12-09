import itertools
import unittest
from dataclasses import replace
from time import time
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from longniang_pcr.account.store import Account, UnitBuild
from longniang_pcr.judge import TeamAnswer, boss
from longniang_pcr.judge.judge import Judge
from longniang_pcr.judge.onet import Budget
from longniang_pcr.judge.search import SEEDS
from longniang_pcr.maze import team
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import Fight, Hud, INSIDE, RunState
from longniang_pcr.ops.runner import Halt
from longniang_pcr.ops.layout import BOX
from longniang_pcr.sim.gamedata import Enemy, GameData, Quest, Unit
from longniang_pcr.sim.request import Outcome, RESULT_WIN, RESULT_TIMEOUT


QUEST = 770531601
TEAMS = tuple(tuple(range(n, n + 5)) for n in (1, 6, 11, 16))
ROSTER = list(range(1, 21))
NOW = NS(img=object(), page="dlg_team")


def outcome(t, seed, damage=100, seconds=59):
    return Outcome(True, result=RESULT_WIN if damage == 100 else RESULT_TIMEOUT, frames=seconds * 60,
                   boss_hp=100, boss_left=100 - damage, players=list(t), seed=seed)


class FinalJudgeTest(unittest.TestCase):
    def setUp(self):
        self.state = RunState(area=5, stage=INSIDE, roster=list(ROSTER[:15]), bosses=[None, "奇美拉"],
                              fight=Fight(kind="boss", quest=QUEST), relics=[11], hud=Hud(coins=5000))
        gd = GameData("replay", quests={QUEST: Quest(QUEST, "boss", 5, 701, (Enemy(701, "奇美拉", 701, 100),))},
                      units={u: Unit(u, str(u), 1, u, (), "", talent=1) for u in ROSTER},
                      relic_scaling={11: (), 12: ((1, 1, 99),), 13: ((1, 30, 5000),)})
        account = Account(units={u: UnitBuild(u, 100, 5, 20, [0] * 6, [100] * 4) for u in ROSTER})
        self.sim = NS(ready=True, run=Mock(side_effect=lambda jobs, *_args, **_kw: [outcome(j.team, j.seed) for j in jobs]))
        self.judge = Judge(self.sim, account, {"maze": {"difficulty": 2}}, Mock())
        self.judge.gd = gd

    def define_search(self, n, partial=False):
        def search(ev, quest, *_args, **_kwargs):
            damages = (100, 55, 35) if n == 1 else (65, 56, 36) if n == 2 else (45, 40, 36)
            for t, dmg in zip(TEAMS, damages):
                for seed in SEEDS[:1] if partial else SEEDS:
                    ev.memo[t, quest, seed] = outcome(t, seed, dmg)
            return boss.BossBook(ev, quest).plan(TEAMS[:n])
        return search

    def test_first_challenge_uses_minimum_verified_teams(self):
        for n in (1, 2, 3):
            with self.subTest(needed=n):
                self.judge.evs.clear()
                with patch.object(boss, "quick_boss", side_effect=self.define_search(n)):
                    answer = self.judge.team(self.state)
                self.assertEqual(answer.teams, list(map(list, TEAMS[:n])))
                self.assertEqual(answer.predicted["复核种子"], 5)
                self.assertEqual(len(answer.reserve), 3 - n)
        self.sim.run.assert_not_called()

    def test_partial_seed_halts_even_with_two_reserve_teams(self):
        self.sim.run.side_effect = lambda jobs, *_a, **_kw: [None] * len(jobs)
        actual = self.define_search(1, partial=True)
        with patch.object(boss, "quick_boss", side_effect=actual):
            answer = self.judge.team(self.state)
        self.assertEqual((answer.teams, answer.reserve), ([], []))
        self.assertIn("1/5", answer.reason)
        self.assertTrue(self.sim.run.called)
        self.assertTrue(all(call.kwargs["deadline"] is not None for call in self.sim.run.call_args_list))
        with patch.object(boss, "quick_boss", side_effect=actual):
            expired = self.judge._final_team(self.state, self.judge.situation(self.state), QUEST, [],
                                             Budget(deadline=time() - 1), time())
        self.assertFalse(expired.teams)

    def test_background_locks_a_verified_team_and_reuses_with_unrelated_joins(self):
        self.judge.pre_boss(self.state)
        spec = self.judge._queue[0]
        ev = self.judge._final_ev(spec[1], QUEST, self.state.game_id)
        ev.memo[TEAMS[0], QUEST, SEEDS[0]] = outcome(TEAMS[0], SEEDS[0])
        with patch("longniang_pcr.judge.judge.full_one") as search:
            self.assertTrue(self.judge._full_step(spec))
            search.assert_not_called()
        locked = self.judge._final_lock
        self.assertEqual((locked.team, locked.order, len(locked.results)), (TEAMS[0], TEAMS[0], 5))
        self.state.roster.append(16)
        self.sim.run.reset_mock()
        with patch.object(boss, "quick_boss") as search:
            self.judge.pre_boss(self.state)
            answer = self.judge.team(self.state)
            search.assert_not_called()
        self.sim.run.assert_not_called()
        self.assertEqual((answer.teams, answer.reserve), ([list(TEAMS[0])], []))

    def lock(self):
        self.judge.pre_boss(self.state)
        spec = self.judge._queue[0]
        ev = self.judge._final_ev(spec[1], QUEST, self.state.game_id)
        ev.memo.update({(TEAMS[0], QUEST, seed): outcome(TEAMS[0], seed) for seed in SEEDS})
        self.assertTrue(self.judge._full_step(spec))

    def test_changed_input_only_rechecks_locked_team_or_searches_after_failed_recheck(self):
        self.lock()
        self.state.relics = [12]
        self.judge.pre_boss(self.state)
        with patch("longniang_pcr.judge.judge.full_one") as search:
            self.assertTrue(self.judge._full_step(self.judge._queue[0]))
            search.assert_not_called()
        self.assertEqual([(j.team, j.seed) for j in self.sim.run.call_args.args[0]], [(TEAMS[0], seed) for seed in SEEDS])
        self.state.roster.append(16)  # uncapped roster effect
        self.sim.run.side_effect = lambda jobs, *_a, **_kw: [outcome(j.team, j.seed, 30) for j in jobs]
        with patch.object(boss, "quick_boss", side_effect=self.define_search(2)) as search:
            self.assertEqual(len(self.judge.team(self.state).teams), 2)
            search.assert_called_once()

    def test_gear_and_uncapped_coins_require_new_evidence(self):
        self.state.relics = [13]
        self.lock()
        self.state.hud.coins = 6000  # remains capped
        self.assertEqual(self.judge.team(self.state).sims, 0)
        self.state.hud.coins = 4999
        self.judge.account.units[1].exEquip[0] = 809001
        answer = self.judge.team(self.state)
        self.assertEqual(answer.method, "复验第五层预计算")
        self.assertTrue(all(j.team == TEAMS[0] for j in self.sim.run.call_args.args[0]))

    def test_wrong_lap_quest_and_unavailable_member_exclude_lock(self):
        self.lock()
        sit = self.judge.situation(self.state)
        self.assertIsNone(self.judge._final_candidate("other", QUEST, sit))
        self.assertIsNone(self.judge._final_candidate(self.state.game_id, QUEST + 1, sit))
        self.assertIsNone(self.judge._final_candidate(self.state.game_id, QUEST, replace(sit, roster=sit.roster[1:])))
        self.judge.invalidate_boss(self.state.game_id, QUEST)
        self.assertIsNone(self.judge._final_candidate(self.state.game_id, QUEST, sit))

    def test_retry_rechecks_reserve_against_current_roster_and_lost_team(self):
        self.lock()
        self.state.fight.attempt = 1
        self.state.fight.lost = [list(TEAMS[0])]
        self.state.fight.reserve = [list(t) for t in (TEAMS[0], TEAMS[1], TEAMS[2])]
        self.state.roster.remove(11)
        self.state.hud.coins += 1

        def search(ev, quest, *_a, openings, exclude, **_kw):
            self.assertEqual(openings[0], TEAMS[1])
            self.assertNotIn(TEAMS[0], openings)
            self.assertNotIn(TEAMS[2], openings)
            self.assertEqual(exclude, [TEAMS[0]])
            ev.memo[TEAMS[1], quest, SEEDS[0]] = outcome(TEAMS[1], SEEDS[0])
            return boss.BossBook(ev, quest).plan([TEAMS[1]])

        with patch.object(boss, "quick_boss", side_effect=search):
            self.assertEqual(self.judge.team(self.state).teams, [list(TEAMS[1])])
        self.assertEqual([(job.team, job.seed) for job in self.sim.run.call_args.args[0]],
                         [(TEAMS[1], seed) for seed in SEEDS[1:]])

    def test_single_seed_never_locks_and_stable_61_seconds_remains_usable(self):
        self.judge.pre_boss(self.state)
        spec = self.judge._queue[0]
        ev = self.judge._final_ev(spec[1], QUEST, self.state.game_id)
        ev.memo[TEAMS[0], QUEST, SEEDS[0]] = outcome(TEAMS[0], SEEDS[0], seconds=61)
        self.sim.run.side_effect = lambda jobs, *_a, **_kw: [None] * len(jobs)
        with patch("longniang_pcr.judge.judge.full_one"):
            self.judge._full_step(spec)
            self.assertIsNone(self.judge._final_lock)
            ev.memo.update({(TEAMS[0], QUEST, seed): outcome(TEAMS[0], seed, seconds=61) for seed in SEEDS})
            self.judge._full[spec].done = False
            self.judge._full_step(spec)
        self.assertEqual(self.judge.team(self.state).predicted["用时秒"], 61)


class TeamReplay:
    """Same page/member transitions for baseline and current code. All actions are in memory."""
    def __init__(self, wanted, initial, *, equip=False, attempt=0, unstable=False):
        self.wanted = [list(t) for t in wanted]
        self.lineups = [list(t) for t in initial]
        self.tab = 1
        self.started = False
        self.unstable = unstable
        self.taps = []
        self.seconds = []
        self.boxes = {u: (u, 100, 10, 10) for u in ROSTER}
        self.slot_boxes = [(i, 600, 10, 10) for i in range(5)]
        self.runner = Mock(hands=None, hand_asks=[])
        self.runner.tap.side_effect = self.tap
        self.runner.last_action_shot = "previous.png"
        self.eyes = Mock()
        self.eyes.team.side_effect = lambda _: self.screen()
        self.eyes.names.name.side_effect = str
        self.log = Mock()
        state = RunState(area=5, stage=INSIDE, roster=ROSTER[:], hud=Hud(chars=len(ROSTER)),
                         fight=Fight(kind="boss", quest=QUEST, attempt=attempt))
        self.judge = Mock()
        self.judge.team.return_value = TeamAnswer(self.wanted, predicted={"赢": True})
        self.ctx = NS(state=state, opts=RunOptions(equip=equip), log=self.log, eyes=self.eyes, judge=self.judge,
                      services={}, r=self.runner, keep_going=Mock(), cfg={"maze": {"defeat_retries": 2}})

    def screen(self):
        members = self.lineups[self.tab - 1]
        others = set(itertools.chain.from_iterable(t for i, t in enumerate(self.lineups, 1) if i != self.tab))
        return TeamScreen(tab="all", boss_tab=self.tab, one_screen=True, members=self.slot_boxes[:len(members)] +
                          [None] * (5 - len(members)), member_units=members + [None] * (5 - len(members)),
                          member_lent=[False] * len(members) + [None] * (5 - len(members)),
                          cards=[ListCard(u, u, u in members, u in others, self.boxes[u], 100) for u in self.boxes])

    def tap(self, _seen, box, label, *_args, **_kwargs):
        self.taps.append((self.tab, label))
        if box in self.slot_boxes:
            self.lineups[self.tab - 1].pop(self.slot_boxes.index(box))
        elif box in self.boxes.values():
            self.lineups[self.tab - 1].append(box[0])
        elif box == BOX["team.start"] and self.tab < 3 and not self.unstable:
            self.tab += 1
        elif box == BOX["team.cancel"] and self.tab > 1 and not self.unstable:
            self.tab -= 1
        elif box == BOX["team.start"] and "战斗开始" in label:
            self.started = True
        elif box == BOX["team.equip"]:
            self.ctx.services["edit"].equipped = True
        return "tapped"

    def run(self):
        with patch.object(team, "TAB_SETTLE", 0):
            for _ in range(120):
                team.on_team(self.ctx, NOW)
                if self.started:
                    return


class FinalTeamReplayTest(unittest.TestCase):
    def test_clear_before_judging_and_build_only_required_teams(self):
        for n, equip, attempt in ((1, False, 0), (2, True, 0), (3, True, 1)):
            with self.subTest(n=n, equip=equip, attempt=attempt):
                replay = TeamReplay(TEAMS[:n], (TEAMS[3], TEAMS[0], TEAMS[1]), equip=equip, attempt=attempt)
                replay.judge.team.side_effect = lambda *_a, **_kw: (
                    self.assertEqual(replay.lineups[1:], [[], []]) or replay.judge.team.return_value)
                replay.run()
                self.assertTrue(replay.started, replay.taps)
                self.assertEqual([set(t) for t in replay.lineups], [set(t) for t in (*TEAMS[:n], *([()] * (3 - n)))])
                self.assertEqual(sum("清空队伍" in label for _, label in replay.taps), 10)
                if equip:
                    self.assertEqual([tab for tab, label in replay.taps if "EX 倒着装，队伍" in label],
                                     list(range(n, 0, -1)))

    def test_empty_teams_and_already_correct_team_one_have_no_member_taps(self):
        replay = TeamReplay(TEAMS[:1], (TEAMS[0], (), ()))
        replay.run()
        self.assertTrue(replay.started)
        self.assertEqual(len(replay.taps), 7)
        self.assertFalse(any(label.startswith(("上场", "下场")) or "清空队伍" in label for _, label in replay.taps))

    def test_tab_instability_and_insufficient_seeds_never_start(self):
        replay = TeamReplay(TEAMS[:1], (TEAMS[0], (), ()), unstable=True)
        with self.assertRaises(Halt):
            # Frame never moves. Make retry reentry observable without a real page transition.
            with patch.object(team, "_reopen", side_effect=lambda ctx, *_: (_ for _ in ()).throw(Halt("bounded retry"))):
                replay.run()
        self.assertFalse(replay.started)
        self.assertEqual(len(replay.taps), 1)
        replay = TeamReplay((), (TEAMS[0], (), ()))
        replay.judge.team.return_value = TeamAnswer([], reason="已复核 1/5")
        with self.assertRaises(Halt):
            replay.run()
        self.assertFalse(replay.started)
        self.assertEqual(len(replay.taps), 4)
