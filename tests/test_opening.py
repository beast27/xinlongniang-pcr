from dataclasses import replace
from types import SimpleNamespace as Row
import unittest

from longniang_pcr.maze.opening import OpeningError, PERFECT, TYPES, find_routes, map_payload, reroll
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.ops.stop import StopFlag, Stopped


def map_blocks():
    blocks = []
    for area, pattern in PERFECT.items():
        for column, kinds in enumerate(pattern, 1):
            block_id = area * 100 + column
            blocks.append(Row(block_id=block_id, area=area, column=column,
                              block_type=TYPES[kinds.split()[0]], quest_id=area * 10,
                              row=0, ChangeBlockType=None, is_visited=0, IsAreaLastPoint=column == len(pattern),
                              next_block_id_list=[block_id + 1] if column < len(pattern) else []))
    return blocks


class OpeningRouteTest(unittest.TestCase):
    def test_specific_tiles_and_bosses_apply_without_perfect_start(self):
        opts = RunOptions(opening_area2="遗物", opening_area35="遗物")
        routes, _ = find_routes(map_blocks(), opts, {3: {30, 31}, 5: {50}}, int)
        self.assertEqual(list(routes), [1, 2, 3, 4, 5])
        for update, targets in [({"opening_area2": "商店"}, {3: {30}}),
                                ({"opening_area35": "事件"}, {3: {30}}), ({}, {5: {51}})]:
            with self.subTest(update=update, targets=targets):
                self.assertFalse(find_routes(map_blocks(), replace(opts, **update), targets, int)[0])

    def test_perfect_start_checks_connectivity_and_each_region(self):
        blocks = map_blocks()
        opts = RunOptions(opening_perfect=True)
        self.assertTrue(find_routes(blocks, opts, {}, int)[0])
        blocks[2].next_block_id_list = []
        self.assertFalse(find_routes(blocks, opts, {}, int)[0])
        blocks = map_blocks()
        next(b for b in blocks if (b.area, b.column) == (4, 3)).block_type = TYPES["normal"]
        self.assertFalse(find_routes(blocks, opts, {}, int)[0])

    def test_region_five_is_required_on_fixed_difficulty(self):
        opts = RunOptions.from_dict({"opening_difficulty": 1})
        with self.assertRaisesRegex(OpeningError, "区域 5"):
            find_routes([b for b in map_blocks() if b.area < 5], opts, {}, int)


class MockGame:
    def __init__(self, maps, enter_id=None, highest=4):
        self.maps = iter(maps)
        self.enter_id = enter_id
        self.highest = highest
        self.mutations = []

    async def top(self):
        return Row(enter_id=self.enter_id, guild_cleared_difficulty_list=[Row(difficulty=self.highest)])

    async def labyrinth_enter(self, guild, difficulty):
        assert self.enter_id is None
        self.enter_id = 100 + len(self.mutations)
        self.mutations.append(("enter", guild, difficulty))
        return Row(enter_id=self.enter_id, map_list=next(self.maps))

    async def labyrinth_retire(self, enter_id):
        assert enter_id == self.enter_id
        self.mutations.append(("retire", enter_id))
        self.enter_id = None


class OpeningRetryTest(unittest.IsolatedAsyncioTestCase):
    async def roll(self, client, **settings):
        opts = RunOptions(opening_tries=2, **settings)
        return await reroll(client, client.top, 5, opts, {}, int, StopFlag(), lambda _message: None)

    async def test_existing_progress_is_protected(self):
        client = MockGame([], enter_id=200)
        with self.assertRaisesRegex(OpeningError, "已有一局"):
            await self.roll(client)
        self.assertEqual(client.mutations, [])

    async def test_locked_difficulty_is_checked_before_retreat(self):
        client = MockGame([], enter_id=200, highest=2)
        with self.assertRaisesRegex(OpeningError, "难度 3"):
            await self.roll(client, opening_replace=True)
        self.assertEqual(client.mutations, [])

    async def test_no_match_at_cap_leaves_last_attempt(self):
        client = MockGame([map_blocks(), map_blocks()])
        self.assertFalse(await self.roll(client, opening_area2="商店"))
        self.assertEqual(client.mutations, [("enter", 5, 5), ("retire", 100), ("enter", 5, 5)])
        self.assertEqual(client.enter_id, 102)

    async def test_success_hands_off_all_nodes_without_another_game_request(self):
        blocks = map_blocks()
        client = MockGame([blocks])
        payloads = []
        matched = lambda entered: payloads.append(map_payload(entered, "暮光流星群", "test-profile", "test-login"))
        self.assertTrue(await reroll(client, client.top, 5, RunOptions(), {}, int, StopFlag(), lambda _: None,
                                     until_match=True, matched=matched))
        self.assertEqual(client.mutations, [("enter", 5, 5)])
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["enter_id"], client.enter_id)
        self.assertEqual(len(payloads[0]["blocks"]), len(blocks))
        self.assertEqual({b["area"] for b in payloads[0]["blocks"]}, set(range(1, 6)))

    async def test_automatic_maze_keeps_retrying_until_match(self):
        rejected = map_blocks()
        matched = map_blocks()
        next(b for b in matched if (b.area, b.column) == (2, 4)).block_type = TYPES["shop"]
        client = MockGame([rejected] * 4 + [matched])
        log = []
        opts = RunOptions(opening_tries=2, opening_area2="商店")
        self.assertTrue(await reroll(client, client.top, 5, opts, {}, int, StopFlag(), log.append, until_match=True))
        self.assertEqual([m[0] for m in client.mutations], ["enter", "retire"] * 4 + ["enter"])
        self.assertTrue(any("已尝试 4 次，继续刷取" in line for line in log))
        self.assertEqual(client.enter_id, 108)

    async def test_match_preserves_map_after_explicit_replacement(self):
        client = MockGame([map_blocks()], enter_id=200)
        self.assertTrue(await self.roll(client, opening_replace=True, opening_area2="遗物"))
        self.assertEqual(client.mutations, [("retire", 200), ("enter", 5, 5)])
        self.assertEqual(client.enter_id, 101)

    async def test_stop_after_enter_prevents_retreat(self):
        client = MockGame([map_blocks()])
        stop = StopFlag()
        original_enter = client.labyrinth_enter

        async def enter(*args):
            result = await original_enter(*args)
            stop.set("测试停止")
            return result

        client.labyrinth_enter = enter
        with self.assertRaises(Stopped):
            await reroll(client, client.top, 5, RunOptions(opening_area2="商店"), {}, int, stop,
                         lambda _message: None, until_match=True)
        self.assertEqual(client.mutations, [("enter", 5, 5)])
