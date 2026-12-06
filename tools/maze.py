"""黎明界迷宫：照排队表一局一局打。选项见 longniang_pcr/options.py，怎么打见 longniang_pcr/maze/。

用法（平时从图形界面点「开始」）：
    python tools/maze.py --queue 咲恋救济院:3,刷分:2 --spend --settle 60000
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr.ui import console  # noqa: E402

if __name__ == "__main__":
    if "--opening_only" in sys.argv[1:]:
        from opening import main
        code = main(sys.argv[1:])
    else:
        from longniang_pcr.maze.run import main
        code = main()
    console.pause()
    sys.exit(code)
