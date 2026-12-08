"""高斯过程代理模型（《黎明界迷宫：各功能怎么判断》第 3 节「高斯过程模型（两种判断共用）」）。

一支队记成名单上的 0/1 向量（队里的人是 1）。两支队的「重合人数」O 只能是 0～size。核函数：
    k = w_add · O / size + ρ^(size − O)
第一项是「每个人自己的强弱相加」（等价于给每个人一个系数的贝叶斯线性回归），第二项是「像不像」（只换 1 人相关 ρ，换 2 人 ρ²）。
价值先标准化；噪声 0.001（模拟是确定的）。超参数在 ρ ∈ {0.2, 0.35, 0.5} × w_add ∈ {0.3, 1.0} 里按对数边际似然挑。
模型只用来决定下一步去模拟哪些队，答案永远是真打出来的。这里不算任何战斗数值。
"""
from __future__ import annotations

import itertools
import math
import os
import threading
import time
import warnings
from functools import lru_cache, wraps
from typing import Iterable, Sequence

import numpy as np

RHOS = (0.2, 0.35, 0.5)
W_ADDS = (0.3, 1.0)
NOISE = 1e-3
KAPPA = 1.0                        # 乐观估计 = 预测 + κ × 不确定度
VAR_TOP = 3000                     # 不确定度只给预测前这么多名算
CUDA_MIN_TEAMS = 64                # 小模型留在 CPU，避免显卡启动和复制开销
_cuda_error = False
_model_timing = threading.local()
_cuda_warming = threading.Event()
_cuda_warm_thread: threading.Thread | None = None


def warm_cuda() -> None:
    """在工作锁之外预热常用 kernel，预热期间现场使用 CPU。"""
    global _cuda_warm_thread
    if _cuda_warm_thread is not None:
        return

    def warm():
        try:
            roster = list(range(16))
            candidates = all_combos(roster, 5)
            train = candidates[::32][:96]
            model = TeamGP(roster, 5).fit(train, np.linspace(0, 1, len(train)))
            model.predict(candidates)
            model.predict(candidates[:96], var=True)
        finally:
            _cuda_warming.clear()

    _cuda_warming.set()
    _cuda_warm_thread = threading.Thread(target=warm, name="cuda-model-warm", daemon=True)
    _cuda_warm_thread.start()


def begin_model_timing() -> None:
    _model_timing.seconds = 0.0


def end_model_timing() -> float:
    seconds = _model_timing.seconds
    _model_timing.seconds = None
    return seconds


def _measure_model(call):
    @wraps(call)
    def timed(*args, **kwargs):
        if getattr(_model_timing, "seconds", None) is None:
            return call(*args, **kwargs)
        start = time.perf_counter()
        try:
            return call(*args, **kwargs)
        finally:
            _model_timing.seconds += time.perf_counter() - start
    return timed


@lru_cache(maxsize=1)
def _load_cuda():
    # CUDA 12 wheels resolve their DLLs from separate package directories.
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r"^CUDA path could not be detected[.] Set CUDA_PATH environment variable if CuPy fails to load[.]$",
            category=UserWarning,
            module=r"^cupy[.]_environment$",
        )
        import cupy
    from cupyx.scipy.linalg import solve_triangular

    if cupy.cuda.runtime.getDeviceCount() < 1:
        raise RuntimeError("没有可用的 CUDA 设备")
    return cupy, solve_triangular


def _disable_cuda(error: Exception) -> None:
    global _cuda_error
    _cuda_error = True
    warnings.warn(f"编队搜索 CUDA 加速已切回 CPU：{error}", RuntimeWarning, stacklevel=2)


class TeamGP:
    def __init__(self, roster: Sequence[int], size: int):
        self.roster = list(roster)
        self.idx = {u: i for i, u in enumerate(self.roster)}
        self.n = len(self.roster)
        self.size = max(1, int(size))
        self.fitted = False
        self.mu, self.sd = 0.0, 1.0
        self.rho, self.w = RHOS[0], W_ADDS[0]
        self._xp = np
        self._cpu_fit = None

    @property
    def backend(self) -> str:
        return "CUDA" if self._xp is not np else "CPU"

    # ---------------------------------------------------------------- 表示
    def rows(self, teams: Iterable[Sequence[int]]) -> np.ndarray:
        """队 → 名单下标（每行 size 个，比 size 少的队用 -1 补；-1 不算重合）。"""
        out = []
        for t in teams:
            r = [self.idx[u] for u in t if u in self.idx][: self.size]
            out.append(r + [-1] * (self.size - len(r)))
        return np.asarray(out, dtype=np.int32).reshape(-1, self.size)

    def _overlap(self, a: np.ndarray, X: np.ndarray) -> np.ndarray:
        """a：候选的下标（k × size），X：打过的队的 0/1 矩阵（m × n）。返回重合人数（k × m）。"""
        xp = self._xp
        XT = xp.vstack([X.T, xp.zeros((1, X.shape[0]), dtype=X.dtype)])      # 最后一行给 -1 用（全 0）
        a2 = xp.where(a < 0, self.n, a)
        out = xp.zeros((a.shape[0], X.shape[0]), dtype=xp.int16)
        for j in range(a.shape[1]):
            out += XT[a2[:, j]]
        return out

    def _table(self, rho: float, w: float) -> np.ndarray:
        s = self.size
        return self._xp.array([w * o / s + rho ** (s - o) for o in range(s + 1)], dtype=np.float64)

    # ---------------------------------------------------------------- 拟合
    @_measure_model
    def fit(self, teams: Sequence[Sequence[int]], values: Sequence[float]) -> "TeamGP":
        y = np.asarray(values, dtype=np.float64)
        rows = self.rows(teams)
        self._cpu_fit = None
        warming_elsewhere = _cuda_warming.is_set() and threading.current_thread() is not _cuda_warm_thread
        if len(y) >= CUDA_MIN_TEAMS and not _cuda_error and not warming_elsewhere and os.environ.get("LNPCR_SEARCH_BACKEND") == "cuda":
            try:
                xp, triangular = _load_cuda()
                self._fit_arrays(rows, y, xp, triangular)
                if self.fitted:
                    self._cpu_fit = rows, y
                    return self
            except Exception as exc:
                _disable_cuda(exc)
        return self._fit_arrays(rows, y)

    def _fit_arrays(self, rows: np.ndarray, y: np.ndarray, xp=np, triangular=None) -> "TeamGP":
        self._xp = xp
        if len(y) == 0:
            self.fitted = False
            return self
        self.mu = float(y.mean())
        self.sd = float(y.std()) or 1.0
        z = xp.asarray((y - self.mu) / self.sd)
        X = np.zeros((len(rows), self.n), dtype=np.int16)
        for i, r in enumerate(rows):
            X[i, r[r >= 0]] = 1
        rows, X = xp.asarray(rows), xp.asarray(X)
        O = self._overlap(rows, X)
        noise = NOISE * xp.eye(len(y))
        best = None
        for rho in RHOS:
            for w in W_ADDS:
                K = self._table(rho, w)[O] + noise
                try:
                    if triangular is None:
                        L = np.linalg.cholesky(K)
                        alpha = np.linalg.solve(L.T, np.linalg.solve(L, z))
                    else:
                        L = xp.linalg.cholesky(K)
                        alpha = triangular(L, triangular(L, z, lower=True, check_finite=False),
                                           lower=True, trans="T", check_finite=False)
                except np.linalg.LinAlgError:
                    continue
                ll = float(-0.5 * (z @ alpha) - xp.log(xp.diag(L)).sum()) - 0.5 * len(z) * math.log(2 * math.pi)
                if math.isfinite(ll) and (best is None or ll > best[0]):
                    best = (ll, rho, w, L, alpha)
        if best is None:
            self.fitted = False
            return self
        _ll, self.rho, self.w, self.L, self.alpha = best
        self.Linv = None                               # 要算不确定度时再求一次 L 的逆（之后每次只做矩阵乘法）
        self.X = X
        self.tab = self._table(self.rho, self.w)
        self.train_rows = rows
        self._sub = None                               # 快速预测用的「子集表」（第一次用到时再造）
        self.fitted = True
        return self

    # ---------------------------------------------------------------- 快速预测（只要预测值时）
    def _keys(self, rows, mult):
        return rows @ mult if self._xp is np else (rows * mult).sum(axis=1)

    def _subsets(self) -> dict | None:
        """预测值 = Σ_j α_j k(重合人数)。k = w·O/s + ρ^(s−O)，而 ρ^(s−O) = ρ^s · Π_{队里的人}(1 + a·[他也在第 j 队])（a = 1/ρ − 1），
        展开以后只和「候选队的每个子集，被几支打过的队整个包含」有关：A(S) = Σ_j α_j [S ⊆ 第 j 队]。
        打过的队每支只有 2^s 个子集，所以 A 很稀疏；1～4 人的子集用稠密表（下标从小到大），5 人的用排好序的编号查。"""
        n, s = self.n, self.size
        if s > 5 or n == 0 or (s >= 4 and n ** 4 > 13_000_000):
            return None
        rows = self.train_rows
        xp = self._xp
        if (rows < 0).any():
            return None
        a = self.alpha
        tabs: dict[int, np.ndarray] = {}
        for k in range(1, min(s, 4) + 1):
            tabs[k] = xp.zeros(n ** k, dtype=xp.float64)
            mult = xp.array([n ** (k - 1 - i) for i in range(k)], dtype=xp.int64)
            for comb in itertools.combinations(range(s), k):
                sub = xp.sort(rows[:, list(comb)], axis=1).astype(xp.int64)
                xp.add.at(tabs[k], self._keys(sub, mult), a)
        full = None
        if s == 5:
            mult5 = xp.array([n ** (4 - i) for i in range(5)], dtype=xp.int64)
            keys = self._keys(xp.sort(rows, axis=1).astype(xp.int64), mult5)
            order = xp.argsort(keys)
            if xp is np:
                uk, start = np.unique(keys[order], return_index=True)
                sums = np.add.reduceat(a[order], start) if len(order) else np.zeros(0)
            else:
                uk, groups = xp.unique(keys[order], return_inverse=True)
                sums = xp.zeros(len(uk))
                xp.add.at(sums, groups, a[order])
            full = (uk, sums, mult5)
        return {"tabs": tabs, "full": full, "a0": float(a.sum())}

    def _fast_mean(self, cand: np.ndarray) -> np.ndarray | None:
        if self._xp is np:
            return self._fast_mean_arrays(cand)
        try:
            mean = self._fast_mean_arrays(self._xp.asarray(cand))
            return self._xp.asnumpy(mean) if mean is not None else None
        except Exception as exc:
            self._fallback(exc)
            return self._fast_mean_arrays(cand)

    def _fast_mean_arrays(self, cand: np.ndarray) -> np.ndarray | None:
        if self._sub is None:
            self._sub = self._subsets() or {}
        if not self._sub or (cand < 0).any() or cand.shape[1] != self.size:
            return None
        n, s = self.n, self.size
        xp = self._xp
        c = xp.sort(cand, axis=1).astype(xp.int64)
        rho = self.rho
        av = 1.0 / rho - 1.0
        tabs = self._sub["tabs"]
        tot2 = xp.full(c.shape[0], self._sub["a0"])            # Σ 子集 a^|S| A(S)
        beta_sum = xp.zeros(c.shape[0])
        for k in range(1, min(s, 4) + 1):
            mult = xp.array([n ** (k - 1 - i) for i in range(k)], dtype=xp.int64)
            acc = xp.zeros(c.shape[0])
            for comb in itertools.combinations(range(s), k):
                acc += tabs[k][self._keys(c[:, list(comb)], mult)]
            tot2 += (av ** k) * acc
            if k == 1:
                beta_sum = acc
        if s == 5 and self._sub["full"] is not None:
            uk, sums, mult5 = self._sub["full"]
            if len(uk):
                key = self._keys(c, mult5)
                pos = xp.minimum(xp.searchsorted(uk, key), len(uk) - 1)
                tot2 += (av ** 5) * xp.where(uk[pos] == key, sums[pos], 0.0)
        mean = (self.w / s) * beta_sum + (rho ** s) * tot2
        return mean * self.sd + self.mu

    # ---------------------------------------------------------------- 预测
    def _fallback(self, error: Exception) -> None:
        _disable_cuda(error)
        rows, y = self._cpu_fit
        self._cpu_fit = None
        self._fit_arrays(rows, y)

    @_measure_model
    def predict(self, cand: np.ndarray, var: bool = False) -> tuple[np.ndarray, np.ndarray | None]:
        """cand：候选的下标（rows() 的样子）。返回（预测的价值, 不确定度或 None），都按原来的尺度。"""
        if not self.fitted or cand.shape[0] == 0:
            return np.full(cand.shape[0], self.mu), (np.full(cand.shape[0], self.sd) if var else None)
        if not var and cand.shape[0] > 2000:
            fast = self._fast_mean(cand)
            if fast is not None:
                return fast, None
        if self._xp is np:
            return self._predict_arrays(cand, var)
        try:
            mean, sd = self._predict_arrays(self._xp.asarray(cand), var)
            return self._xp.asnumpy(mean), self._xp.asnumpy(sd) if sd is not None else None
        except Exception as exc:
            self._fallback(exc)
            return self._predict_arrays(cand, var)

    def _predict_arrays(self, cand: np.ndarray, var: bool) -> tuple[np.ndarray, np.ndarray | None]:
        xp = self._xp
        kc = self.tab[self._overlap(cand, self.X)]
        mean = kc @ self.alpha * self.sd + self.mu
        if not var:
            return mean, None
        if self.Linv is None:
            self.Linv = xp.linalg.inv(self.L)
        v = self.Linv @ kc.T
        kxx = self.w * 1.0 + 1.0
        s2 = xp.maximum(kxx - (v * v).sum(axis=0), 1e-12)
        return mean, xp.sqrt(s2) * self.sd


def all_combos(roster: Sequence[int], size: int, cap: int | None = None) -> np.ndarray:
    """名单里全部 size 人组合的下标（按名单的顺序）。超过 cap 时返回空数组（太多，列不动）。"""
    n = len(roster)
    size = min(size, n)
    total = math.comb(n, size)
    if cap is not None and total > cap:
        return np.zeros((0, size), dtype=np.int32)
    return np.fromiter(itertools.chain.from_iterable(itertools.combinations(range(n), size)), dtype=np.int32,
                       count=total * size).reshape(total, size)
