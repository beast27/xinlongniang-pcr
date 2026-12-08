"""用固定截图和候选规模比较 CPU、DirectML 与 CUDA，不连接设备或模拟服务。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import site
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr.judge import gp
from longniang_pcr.judge.onet import GP_CHUNK
from longniang_pcr.ops import gpu, imgio, ocr
from longniang_pcr.ops.vision.pages import to_norm

MODES = {"cpu": ("cpu", "cpu"), "directml": ("directml", "cpu"),
         "cuda": ("cpu", "cuda"), "both": ("directml", "cuda")}


def sample(call):
    wall, cpu = time.perf_counter(), time.process_time()
    result = call()
    return result, ((time.perf_counter() - wall) * 1000, (time.process_time() - cpu) * 1000)


def measured(call, rounds):
    result, cold = sample(call)
    _, warmup = sample(call)
    warm = [sample(call)[1] for _ in range(rounds)]
    return result, {"cold_wall_ms": round(cold[0], 2), "cold_cpu_ms": round(cold[1], 2),
                    "warmup_wall_ms": round(warmup[0], 2),
                    "warm_wall_ms": round(statistics.median(row[0] for row in warm), 2),
                    "warm_cpu_ms": round(statistics.median(row[1] for row in warm), 2)}


def worker(args):
    wanted_ocr, wanted_search = MODES[args.mode]
    os.environ["LNPCR_OCR_BACKEND"] = "cpu"
    os.environ["LNPCR_SEARCH_BACKEND"] = "cpu"
    dml = args.runtime / "gpu" / "directml-1.24.4"
    cuda = args.runtime / "gpu" / "cuda12-14.2.0"
    if wanted_ocr == "directml" and dml.is_dir():
        sys.path.insert(0, str(dml))
        os.environ["LNPCR_OCR_BACKEND"] = "directml"
    if wanted_search == "cuda" and cuda.is_dir():
        sys.path.append(str(cuda))
        site.PREFIXES.append(str(cuda))
        os.environ["LNPCR_SEARCH_BACKEND"] = "cuda"

    frames = [to_norm(imgio.imread(p)) for p in args.image]
    full, full_stats = measured(lambda: [ocr.read_items(frame) for frame in frames], args.rounds)
    x, y, w, h = args.crop
    crops = [frame[y:y + h, x:x + w] for frame in frames]
    small, small_stats = measured(lambda: [ocr.read_line(crop) for crop in crops], args.rounds)
    shots = {}
    for ext, params in ((".jpg", imgio.JPG_90), (".png", imgio.PNG_FAST)):
        original_frames = [imgio.imread(p) for p in args.image]
        with TemporaryDirectory(dir=args.scratch) as tmp:
            encoded, encode = measured(lambda: [imgio.encode(frame, ext, params) for frame in original_frames], args.rounds)
            _, write = measured(lambda: [(Path(tmp) / f"{i}{ext}").write_bytes(data)
                                         for i, data in enumerate(encoded)], args.rounds)
        shots[ext] = {"encode": encode, "write": write, "bytes": sum(map(len, encoded))}
    roster = list(range(args.roster))
    combos = gp.all_combos(roster, 5)
    rng = np.random.default_rng(137)
    train = combos[rng.choice(len(combos), size=min(args.train, len(combos)), replace=False)]
    values = rng.normal(size=len(train))
    candidates = combos[:args.candidates]
    variance = candidates[:min(3000, len(candidates))]
    checked_cuda = False

    def search():
        nonlocal checked_cuda
        if wanted_search == "cuda" and cuda.is_dir() and not checked_cuda:
            checked_cuda = True
            try:
                cupy, _ = gp._load_cuda()
                if not str(cuda).isascii():
                    gpu._use_relative_nvrtc_paths(cupy.cuda.compiler.nvrtc)
            except Exception as exc:
                gp._disable_cuda(exc)
        model = gp.TeamGP(roster, 5).fit(train, values)
        mean = np.concatenate([model.predict(candidates[i:i + GP_CHUNK])[0]
                               for i in range(0, len(candidates), GP_CHUNK)])
        vmean, sd = model.predict(variance, var=True)
        return model.backend, [a.tolist() for a in (mean, vmean, sd)]

    (backend, nums), timings = measured(search, args.rounds)
    return {"ocr_backend": ocr.backend_name(), "search_backend": backend,
            "search_fallback": str(gp._cuda_error or ""),
            "ocr_full": full_stats, "ocr_crop": small_stats, "capture": shots,
            "search": timings, "candidates": len(candidates), "train": len(train), "variance": len(variance),
            "_outputs": {"full": [[it[0] for it in frame] for frame in full], "crop": small, "search": nums}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True, help="已安装的便携 runtime；只读")
    parser.add_argument("--image", type=Path, nargs="+", required=True)
    parser.add_argument("--crop", type=int, nargs=4, default=(545, 309, 185, 34), metavar=("X", "Y", "W", "H"))
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--roster", type=int, default=30)
    parser.add_argument("--train", type=int, default=240)
    parser.add_argument("--candidates", type=int, default=142506)
    parser.add_argument("--scratch", type=Path, help="临时编码文件和 CUDA 缓存的父目录")
    parser.add_argument("--mode", choices=MODES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    x, y, w, h = args.crop
    if min(args.rounds, args.train, args.candidates) < 1 or not 5 <= args.roster <= 40:
        parser.error("轮数、训练和候选规模必须为正，名单须为 5–40 人")
    if min(x, y) < 0 or min(w, h) < 1 or x + w > 1280 or y + h > 720:
        parser.error("裁片须在 1280×720 画面内")
    if args.mode:
        print(json.dumps(worker(args), ensure_ascii=False))
        return
    reports, reference = {}, None
    argv = ["--runtime", str(args.runtime.resolve()), "--rounds", str(args.rounds),
            "--roster", str(args.roster), "--train", str(args.train), "--candidates", str(args.candidates),
            "--crop", *map(str, args.crop), "--image", *(str(p.resolve()) for p in args.image)]
    if args.scratch:
        argv += ["--scratch", str(args.scratch.resolve())]
    for mode in MODES:
        with TemporaryDirectory(dir=args.scratch) as cache:
            env = dict(os.environ, CUPY_CACHE_DIR=cache, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                       PYTHONNOUSERSITE="1")
            proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), *argv, "--mode", mode],
                                  cwd=args.runtime.resolve().parent, env=env, capture_output=True,
                                  encoding="utf-8")
            if proc.returncode:
                raise RuntimeError(f"{mode} 子进程失败\n{proc.stderr or proc.stdout}")
        report = json.loads(proc.stdout.strip().splitlines()[-1])
        outs = report.pop("_outputs")
        if reference is None:
            reference = outs
        arrays = [(np.array(a), np.array(b)) for a, b in zip(reference["search"], outs["search"])]
        reports[mode] = {**report, "ocr_full_same_frames": sum(a == b for a, b in zip(reference["full"], outs["full"])),
                         "ocr_crop_same": sum(a == b for a, b in zip(reference["crop"], outs["crop"])),
                         "same_numeric": all(np.allclose(a, b, atol=1e-8, rtol=1e-8) for a, b in arrays),
                         "max_abs_difference": max(float(np.max(np.abs(a - b))) for a, b in arrays)}
    print(json.dumps({"frames": len(args.image), "rounds": args.rounds, "modes": reports}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
