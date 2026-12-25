"""同样标题的招募回执：用头像判翻页，用蓝色滚动条判是否还有名单。"""
from __future__ import annotations

import time

from longniang_pcr.maze.common import StableContent, halt
from longniang_pcr.ops.vision.cards import FP_SAME, same_card


def same_view(a, b):
    return (a is not None and b is not None and a[1:] == b[1:] and len(a[0]) == len(b[0])
            and all(same_card(x, y) >= FP_SAME for x, y in zip(a[0], b[0])))


class Receipt:
    def __init__(self, read):
        self.read = read
        self.gate = StableContent("dlg_join", self.value, same_view)
        self.unstable_since = None
        self.handled = None
        self.buffer = []             # (头像，读出的名字)，仅在同一张回执滚动时保留。
        self.scrolls = 0
        self.partial = False
        self.to_top = 0

    def value(self, frame):
        if frame.page != "dlg_join" or frame.res.busy or frame.res.wait:
            return None
        return self.read(frame.img)

    def stable(self, ctx, seen):
        if self.gate(seen):
            self.unstable_since = None
            return self.gate.confirmed
        now = time.monotonic()
        if self.unstable_since is None:
            self.unstable_since = now
        if now - self.unstable_since >= 8:
            halt(ctx, seen, "join_unstable", "「角色加入」的名单一直看不清；没有关闭或猜人。")
        ctx.keep_going()
        ctx.r.pause(.18)
        return None

    def current(self, before):
        return lambda frame: same_view(before, self.value(frame))

    def changed(self, before):
        def new(frame):
            view = self.value(frame)
            return view if view is not None and not same_view(before, view) else None
        return StableContent("dlg_join", new, same_view)

    def collect(self, ctx, seen, view, rows):
        """只沿相邻重叠行向下合并；不能证明确实是同一框，就不拼接名单。"""
        fps, more, at_offset = view
        if at_offset and not self.buffer:
            # 手动滚动过，或在名单中部接手。先回到顶部，再用重叠行接到末尾。
            if self.to_top < 2:
                self.to_top += 1
                ctx.r.swipe(seen, (745, 315), (745, 465), "从头核对角色加入名单", .34,
                            same_content=self.current(view))
                ctx.keep_going()
                return None
            self.partial = True
            ctx.state.synced, ctx.state.roster_hands = False, -1
            ctx.log.event("join_scroll_top_unverified")
        if len(fps) != len(rows):
            halt(ctx, seen, "join_scan_changed", "招募行数和已确认的画面不符，没有关闭。")
        if not more and not self.buffer:
            return rows  # 普通一屏回执的 OCR 复读须使用新读数，而非缓存旧结果。
        if self.buffer and not any(same_card(fp, old) >= FP_SAME for fp in fps for old, _ in self.buffer):
            # 拖动期间用户换了一框或场景改变。不要把两份名单报成一份。
            ctx.state.roster_hands = -1
            ctx.state.synced = False
            ctx.log.event("join_scroll_interrupted")
            self.buffer.clear()
            self.scrolls = 0
        for fp, row in zip(fps, rows):
            i = next((i for i,(old, _) in enumerate(self.buffer) if same_card(fp, old) >= FP_SAME), None)
            if i is None:
                self.buffer.append((fp, row))
            elif self.buffer[i][1].unit is None and row.unit is not None:
                self.buffer[i] = (fp, row)
        if more:
            if self.scrolls >= 3:
                self.partial = True
                ctx.state.synced, ctx.state.roster_hands = False, -1
                ctx.log.event("join_scroll_unverified", known_rows=len(self.buffer))
                ctx.log.say("      招募名单没能翻到底；只记已看到的角色，下一次编队重新核对。")
                return [row for _, row in self.buffer]
            result = ctx.r.swipe(seen, (745, 464), (745, 330), "翻看角色加入名单", .34,
                                 same_content=self.current(view))
            self.scrolls += 1
            ctx.log.event("join_scroll", attempt=self.scrolls, visible=len(rows), result=result)
            ctx.keep_going()
            return None
        return [row for _, row in self.buffer]

    def committed(self, view):
        self.handled = view
        self.to_top = 0
        self.partial = False
        self.buffer.clear()
        self.scrolls = 0
