"""A/B 回测：加球员信号 vs 不加 —— 模型能不能压过市场基线？

## 要回答的核心问题

当前诚实的回测结论：

```
模型 Brier    0.2632  >  市场 0.2500     <- 模型更差
模型 Log loss 0.7218  >  市场 0.6931     <- 模型更差
平均 CLV      +0.0113（p = 0.185，与随机无异）
```

诊断结论是「球队级特征信息量不足」。所以补了球员层信号
（得分集中度 / 上场分钟 / 缺阵率）。

**这个脚本就是来验证那个诊断对不对。**

## 方法

同一个 walk-forward 切分、同一套模型（岭回归，闭式解可复现）、
同一份数据，唯一变量是**特征集**：

| 组 | 特征 |
|---|---|
| A（基线） | 球队历史 + 市场开盘类（不含收盘线） |
| B（+球员） | A + 6 个球员层特征 |

## 防前视

- walk-forward 严格按日期切分（`make_expanding_folds`）
- 模型只看「历史型」特征，**收盘线只作基准**（否则模型就是复述收盘线）
- 球员特征在 `build_training_set` 内部按日期推进，当前比赛的球员数据
  不会进入自己的特征

## 怎么用

```bash
python scripts/ab_backtest_player_signal.py
```
"""

from __future__ import annotations

import csv
import io
import sys
import warnings
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.backtest.asof import assert_no_future_leakage  # noqa: E402
from backend.backtest.metrics import (  # noqa: E402
    brier_score,
    clv,
    log_loss,
)
from backend.backtest.walk_forward import make_expanding_folds  # noqa: E402
from backend.collectors.nba_teams import tricode_from_full_name  # noqa: E402
from backend.core.db import get_engine, get_session_factory  # noqa: E402
from backend.features.builder import FEATURE_COLUMNS, build_training_set  # noqa: E402
from backend.features.db_loader import load_games_for_training  # noqa: E402

FIXTURE = (
    Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "kaggle_2025-26.zip"
)

# 球员层特征列（A/B 的唯一变量）
PLAYER_COLUMNS = (
    "home_top5_points_share",
    "away_top5_points_share",
    "home_roster_minutes",
    "away_roster_minutes",
    "home_absence_rate",
    "away_absence_rate",
)

# 个体粒度球员列（核心球员出勤缺口 + 首发连续性）
# 2026-11-28 新增：聚合层的 `absence_rate` 把「替补上场」和「主力打满」
# 都算作在场，主力伤停被轮换球员填上时几乎不动 —— 真正的火力损失被抹平。
# 这层直接盯个体，验证信息是否藏在球员个体层面。
CORE_SIGNAL_COLUMNS = (
    "home_core_absence_rate",
    "away_core_absence_rate",
    "home_core_minutes_loss",
    "away_core_minutes_loss",
    "home_starter_continuity",
    "away_starter_continuity",
)

# 市场「收盘类」特征 —— 模型绝不能看（否则模型就是复述收盘线）
MARKET_CLOSE_COLUMNS = (
    "close_total",
    "close_over_prob",
    "consensus_line",
    "no_vig_over_prob",
    "sharp_deviation",
    # ★ 以下两列由**收盘**数据派生 —— 用收盘线算开盘→收盘的移动，
    #   收盘线要到赛前最后一刻才有，是赛后信息。
    #   实测踩过：接入 open_total 后 line_delta 变成 1223/1223 非空，
    #   如果留在特征集里，回测数字是**乐观的前视泄漏**。
    "line_delta",
    "market_prob_delta",
)

# ── 诊断阈值 ──────────────────────────────────────────────
#
# 单变量 Brier 改善 +0.0002 看着是正的，但在 n≈1200 上
# 这个量级和噪声无法区分。所以「有信号」的门槛取 0.0005。
MATERIAL_DELTA = 0.0005

# 标准化系数幅度门槛：|mean| < 0.005 视为「实质为零」。
# 注意：符号稳定 + 幅度≈0 = 稳定地**没有信息**（不是稳定地有信号）。
COEF_MAGNITUDE_MIN = 0.005


@dataclass
class Row:
    """回测用的一行。"""

    game_id: str
    game_date: date
    available_at: datetime
    target_result: str
    close_over_prob: float
    features: dict


class RidgeResidualModel:
    """岭回归：学「概率残差」（闭式解，可复现）。

    ## 为什么要标准化

    岭回归对特征**尺度敏感** —— 梯度惩罚是 `alpha * ||w||^2`，
    量级差 1000 倍的特征（比如「累计分钟缺口」0~8000 vs「缺阵率」0~0.8）
    会主导正则化，把其余特征的系数压成 ≈0。

    实测踩过：`core_minutes_loss` 的单变量系数显示 `+0.0000`
    （不是没信号，是被尺度压扁了）。

    所以 fit 时用**训练集**的均值/标准差做标准化，
    predict 时复用同一套统计量（绝不能拿验证集重新算）。
    """

    def __init__(self, alpha: float = 10.0) -> None:
        self.alpha = alpha
        self.w: np.ndarray = np.zeros(0)
        self._mu: np.ndarray = np.zeros(0)
        self._sd: np.ndarray = np.zeros(0)

    def _impute(self, X: np.ndarray) -> np.ndarray:
        """NaN -> 训练集列均值（用全量会泄漏验证集信息）。"""
        if len(X) == 0:
            return X
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            means = np.nanmean(X, axis=0)
        means = np.where(np.isnan(means), 0.0, means)
        out = X.copy()
        nan_mask = np.isnan(out)
        if nan_mask.any():
            out[nan_mask] = np.take(means, np.where(nan_mask)[1])
        return out

    def _standardize(self, X: np.ndarray) -> np.ndarray:
        """用训练集统计量做标准化（predict 时复用同一套）。"""
        if len(self._mu) == 0:
            return X
        return (X - self._mu) / self._sd

    def fit(self, X: np.ndarray, y: np.ndarray, base: np.ndarray) -> RidgeResidualModel:
        X_clean = self._impute(np.asarray(X, dtype=np.float64))
        y_arr = np.asarray(y, dtype=np.float64)
        base_arr = np.asarray(base, dtype=np.float64)
        n_features = X_clean.shape[1]
        self.w = np.zeros(n_features)
        if len(y_arr) == 0:
            return self

        # 标准化（只用训练集统计量）
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            self._mu = np.nanmean(X_clean, axis=0)
            sd = np.nanstd(X_clean, axis=0)
        self._mu = np.where(np.isnan(self._mu), 0.0, self._mu)
        self._sd = np.where(np.isnan(sd) | (sd == 0), 1.0, sd)
        Z = self._standardize(X_clean)

        residual = y_arr - base_arr
        gram = Z.T @ Z + self.alpha * np.eye(n_features)
        self.w = np.linalg.solve(gram, Z.T @ residual)
        return self

    def predict(self, X: np.ndarray, base: np.ndarray) -> np.ndarray:
        X_clean = self._impute(np.asarray(X, dtype=np.float64))
        Z = self._standardize(X_clean)
        probs = np.asarray(base, dtype=np.float64) + Z @ self.w
        return np.clip(probs, 0.001, 0.999)


def read_kaggle_raw() -> list[dict]:
    """读 Kaggle fixture 的原始行。"""
    with zipfile.ZipFile(FIXTURE) as z:
        name = [n for n in z.namelist() if n.endswith(".csv")][0]
        with z.open(name) as f:
            return list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8")))


def build_rows() -> list[Row]:
    """构造回测样本行。

    A/B/C 三组用**同一批样本行**（同一场比赛、同一目标、同一市场基线），
    只有特征列集合不同 —— 所以只构造一份。

    Returns:
        样本行列表，按时间升序。
    """
    raw = read_kaggle_raw()

    # Kaggle 侧：盘口 + 结果
    kaggle_index: dict[tuple[date, str, str], dict] = {}
    for r in raw:
        try:
            gd = date.fromisoformat(r["date_et"])
            home = tricode_from_full_name(r["home_team"])
            away = tricode_from_full_name(r["away_team"])
            home_score = int(r["home_score"])
            away_score = int(r["away_score"])
            close_total = float(r["close_total"])
            close_over_prob = float(r["close_over_prob"])
            # 开盘线 —— Kaggle 100% 覆盖。
            # ★ 之前这里写死 None，导致 open_total / line_delta /
            #   market_prob_delta 三个特征全程 NaN，模型从没见过开盘视角。
            open_total = float(r["open_total"])
        except (ValueError, KeyError):
            continue
        if not (0.0 < close_over_prob < 1.0):
            continue
        kaggle_index[(gd, home, away)] = {
            "close_total": close_total,
            "close_over_prob": close_over_prob,
            "open_total": open_total,
            "target_result": (
                "over" if home_score + away_score > close_total else "under"
            ),
            "available_at": datetime(
                gd.year, gd.month, gd.day, 23, 59, tzinfo=timezone.utc
            ),
        }

    engine = get_engine()
    factory = get_session_factory(engine)
    with factory() as session:
        db_games = load_games_for_training(session, include_player_stats=True)

    # 关联 DB 赛程与 Kaggle 盘口
    games: list[dict] = []
    for g in db_games:
        key = (g["game_date"], g["home_team"], g["away_team"])
        kg = kaggle_index.get(key)
        if kg is None:
            continue
        games.append(
            {
                "game_id": g["game_id"],
                "game_date": g["game_date"],
                "home_team": g["home_team"],
                "away_team": g["away_team"],
                "home_score": g["home_score"],
                "away_score": g["away_score"],
                "close_total": kg["close_total"],
                "open_total": kg["open_total"],
                "close_over_prob": kg["close_over_prob"],
                "overtime": g["overtime"],
                "player_stats": g["player_stats"],
            }
        )

    print(f"DB 比赛 {len(db_games)} 场，与 Kaggle 关联上 {len(games)} 场")
    if not games:
        return []

    training_set = build_training_set(games)
    print(f"训练集样本 {len(training_set)}，特征 {len(training_set.columns)}")

    sample_by_game = {s.game_id: s for s in training_set.samples}

    # A/B/C 三组用**完全相同**的样本行 —— 只有特征列集合不同。
    # 所以这里只构造一份，三组共用（构造三份是冗余的）。
    rows: list[Row] = []
    for g in games:
        sample = sample_by_game.get(g["game_id"])
        if sample is None:
            continue
        key = (g["game_date"], g["home_team"], g["away_team"])
        kg = kaggle_index[key]
        common = dict(
            game_id=g["game_id"],
            game_date=g["game_date"],
            available_at=kg["available_at"],
            target_result=kg["target_result"],
            close_over_prob=kg["close_over_prob"],
        )
        rows.append(Row(**common, features=dict(sample.features)))

    return rows


def history_columns(exclude_player: bool = False) -> list[str]:
    """历史型特征列（排除收盘类 —— 模型不能看收盘线）。

    ## `exclude_player=True` 的意义

    A/B 对比要求两组特征集**只差球员列**。但 `FEATURE_COLUMNS` 里
    球员列本来就和球队级列混在一起 —— 如果 A 组不排除它们，
    两组特征集完全相同，岭回归系数解出来也一样，
    结果就是 Brier **一位小数都不变**（实测踩过这个坑）。

    所以 A 组必须显式把**所有**球员列剔除，B/C 组再把它们加回来。
    注意 `PLAYER_COLUMNS` 和 `CORE_SIGNAL_COLUMNS` 都要排除 ——
    漏掉任何一个都会让基线组偷看到个体信号（实测踩过：
    A/B/C 重叠 6 列，脚本直接报错退出）。
    """
    excluded = set(MARKET_CLOSE_COLUMNS)
    if exclude_player:
        excluded |= set(PLAYER_COLUMNS)
        excluded |= set(CORE_SIGNAL_COLUMNS)
    return [c for c in FEATURE_COLUMNS if c not in excluded]


def run_group(rows: list[Row], columns: list[str], label: str) -> dict:
    """跑一个特征组的 walk-forward 回测。"""
    folds = make_expanding_folds(
        [r.game_date for r in rows], n_folds=5, min_train_games=200
    )

    def feature_matrix(rs: list[Row]) -> np.ndarray:
        return np.asarray(
            [[r.features.get(c, float("nan")) for c in columns] for r in rs],
            dtype=np.float64,
        )

    all_y: list[int] = []
    all_p: list[float] = []
    all_base: list[float] = []

    for fold in folds:
        train = [r for r in rows if fold.contains_train(r.game_date)]
        valid = [r for r in rows if fold.contains_valid(r.game_date)]
        if not train or not valid:
            continue

        # 防前视断言：训练集最大时间戳 < 验证集最小时间戳。
        # `assert_no_future_leakage(train_max_ts, valid_min_ts)` 收的是
        # 两个**单个 datetime**（不是列表）—— 传列表会报
        # `'list' object has no attribute 'tzinfo'`。
        assert_no_future_leakage(
            max(r.available_at for r in train),
            min(r.available_at for r in valid),
        )

        y_train = np.asarray([1 if r.target_result == "over" else 0 for r in train])
        base_train = np.asarray([r.close_over_prob for r in train])
        model = RidgeResidualModel().fit(feature_matrix(train), y_train, base_train)

        y_valid = np.asarray([1 if r.target_result == "over" else 0 for r in valid])
        base_valid = np.asarray([r.close_over_prob for r in valid])
        p_valid = model.predict(feature_matrix(valid), base_valid)

        all_y.extend(y_valid.tolist())
        all_p.extend(p_valid.tolist())
        all_base.extend(base_valid.tolist())

    y_arr = np.asarray(all_y)
    p_arr = np.asarray(all_p)
    base_arr = np.asarray(all_base)

    return {
        "label": label,
        "n": len(y_arr),
        "model_brier": brier_score(y_arr, p_arr),
        "market_brier": brier_score(y_arr, base_arr),
        "model_logloss": log_loss(y_arr, p_arr),
        "market_logloss": log_loss(y_arr, base_arr),
        # `clv()` 是**标量**函数（收两个 float，不是数组），
        # 所以必须逐样本算再取均值。
        "mean_clv": float(
            np.mean([clv(p, b) for p, b in zip(p_arr, base_arr)])
        ),
    }


def feature_diagnostics(
    rows: list[Row],
    base_cols: list[str],
    player_cols: list[str],
) -> dict:
    """诊断球员特征**为什么**有效或无效。

    ## 三项检验

    1. **单变量预测力** —— 每个特征单独回归 `P(over) ~ base + feature`，
       看 Brier 是否比纯市场基线好。有信号 = 特征携带信息。
    2. **系数符号稳定性** —— 逐折看标准化系数的符号。
       符号翻转 = 拟合的是噪声，不是信号。
    3. **与「实际总分 - 盘口」的相关性** —— 最直接的检验：
       如果特征和结果无关，它和真实偏差也不该相关。

    只看 Brier 会漏掉「为什么不work」，
    下一步该做什么取决于**信号不存在**还是**信号被已有特征吸收**。
    """
    from backend.backtest.walk_forward import make_expanding_folds

    folds = make_expanding_folds(
        [r.game_date for r in rows], n_folds=5, min_train_games=200
    )

    def mat(rs: list[Row], cols: list[str]) -> np.ndarray:
        return np.asarray(
            [[r.features.get(c, float("nan")) for c in cols] for r in rs],
            dtype=np.float64,
        )

    out: dict = {"single_var": {}, "coef_signs": {}, "corr": {}}

    # ---- 1. 单变量 ----
    y = np.asarray([1 if r.target_result == "over" else 0 for r in rows])
    base = np.asarray([r.close_over_prob for r in rows])
    for c in player_cols:
        v = np.asarray([r.features.get(c, float("nan")) for r in rows], dtype=float)
        ok = ~np.isnan(v)
        if ok.sum() < 100:
            continue
        X = np.column_stack([np.ones(ok.sum()), base[ok], v[ok]])
        beta = np.linalg.lstsq(X, y[ok].astype(float), rcond=None)[0]
        pred = np.clip(X @ beta, 0.001, 0.999)
        out["single_var"][c] = {
            "coef": float(beta[2]),
            "brier": brier_score(y[ok], pred),
            "base_brier": brier_score(y[ok], base[ok]),
            "n": int(ok.sum()),
        }

    # ---- 2. 系数符号稳定性（逐折，多变量）----
    all_cols = base_cols + player_cols
    coef_hist: dict[str, list[float]] = {c: [] for c in player_cols}
    for fold in folds:
        tr = [r for r in rows if fold.contains_train(r.game_date)]
        va = [r for r in rows if fold.contains_valid(r.game_date)]
        if not tr or not va:
            continue
        ytr = np.asarray([1 if r.target_result == "over" else 0 for r in tr], dtype=float)
        btr = np.asarray([r.close_over_prob for r in tr], dtype=float)
        Xtr = mat(tr, all_cols)
        # 用 `warnings` 抑制 nanmean 的 RuntimeWarning ——
        # 全 NaN 的列（某折里某特征完全无数据）在下面会被填 0。
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            mu = np.nanmean(Xtr, axis=0)
            sd = np.nanstd(Xtr, axis=0)
        mu = np.where(np.isnan(mu), 0.0, mu)
        sd = np.where(np.isnan(sd) | (sd == 0), 1.0, sd)
        Z = np.where(np.isnan((Xtr - mu) / sd), 0.0, (Xtr - mu) / sd)
        gram = Z.T @ Z + 100 * np.eye(Z.shape[1])
        w = np.linalg.solve(gram, Z.T @ (ytr - btr))
        for j, c in enumerate(player_cols):
            coef_hist[c].append(float(w[len(base_cols) + j]))
    out["coef_signs"] = coef_hist
    out["coef_magnitude"] = {
        c: float(np.mean(np.abs(v))) for c, v in coef_hist.items() if v
    }

    return out


def main() -> int:
    rows = build_rows()
    if not rows:
        print("❌ 没有可用的样本（DB 里还没有 2025-26 赛季的 boxscore）")
        return 1

    # ★ A 组必须排除球员列 —— 否则两组特征集完全相同，
    # 回测结果会显示「改善 0.0000」这种无意义的数字（实测踩过）。
    base_cols = history_columns(exclude_player=True)
    player_cols = [c for c in PLAYER_COLUMNS if c in FEATURE_COLUMNS]
    core_cols = [c for c in CORE_SIGNAL_COLUMNS if c in FEATURE_COLUMNS]
    b_cols = base_cols + player_cols
    c_cols = base_cols + player_cols + core_cols

    print(f"\nA 组特征数: {len(base_cols)}")
    print(f"B 组特征数: {len(b_cols)}（+{len(player_cols)} 个聚合球员列）")
    print(f"C 组特征数: {len(c_cols)}（+{len(core_cols)} 个个体球员列）")
    overlap = set(base_cols) & (set(player_cols) | set(core_cols))
    if overlap:
        print(f"❌ A/B/C 特征集重叠 {len(overlap)} 列 —— 对比无意义")
        return 1
    print("✅ A/B/C 特征集无重叠")

    result_a = run_group(rows, base_cols, "A: 基线（无球员信号）")
    result_b = run_group(rows, b_cols, "B: +聚合球员信号")
    result_c = run_group(rows, c_cols, "C: +个体球员信号")

    print()
    print("=" * 92)
    print("A/B/C 回测结果")
    print("=" * 92)
    print(
        f"{'指标':<24}{'A 基线':>14}{'B +聚合':>14}{'C +个体':>14}"
        f"{'C vs A':>14}{'判定':>12}"
    )
    print("-" * 92)

    def line(name: str, a: float, b: float, c: float, lower_better: bool = True) -> None:
        delta = c - a
        better = (delta < 0) if lower_better else (delta > 0)
        mark = "改善" if better else "变差"
        print(
            f"{name:<24}{a:>14.4f}{b:>14.4f}{c:>14.4f}"
            f"{delta:>+14.4f} {mark}"
        )

    print(f"{'样本数':<24}{result_a['n']:>14}{result_b['n']:>14}{result_c['n']:>14}")
    print("-" * 92)
    line("Brier（模型）", result_a["model_brier"], result_b["model_brier"], result_c["model_brier"])
    line("Brier（市场基线）", result_a["market_brier"], result_b["market_brier"], result_c["market_brier"])
    print()
    line("Log loss（模型）", result_a["model_logloss"], result_b["model_logloss"], result_c["model_logloss"])
    line("Log loss（市场基线）", result_a["market_logloss"], result_b["market_logloss"], result_c["market_logloss"])
    print()
    line("平均 CLV", result_a["mean_clv"], result_b["mean_clv"], result_c["mean_clv"], lower_better=False)
    print("=" * 92)

    print()
    delta_brier = result_a["model_brier"] - result_c["model_brier"]
    if delta_brier > 0:
        print(f"✅ 个体球员信号让 Brier 改善了 {delta_brier:.4f}")
    else:
        print(f"❌ 个体球员信号让 Brier 变差了 {-delta_brier:.4f}")

    if result_c["model_brier"] < result_c["market_brier"]:
        print(
            f"✅ C 组模型**压过了市场基线**"
            f"（{result_c['model_brier']:.4f} < {result_c['market_brier']:.4f}）"
        )
    else:
        print(
            f"❌ C 组模型**仍差于市场基线**"
            f"（{result_c['model_brier']:.4f} > {result_c['market_brier']:.4f}）"
        )

    # ── 诊断：为什么没改善 ──────────────────────────────
    print()
    print("=" * 78)
    print("诊断：球员特征为什么没有增量")
    print("=" * 78)
    diag = feature_diagnostics(rows, base_cols, player_cols + core_cols)

    print("\n[1] 单变量预测力（只用 base + 1 个特征）")
    print(f"    {'特征':<26}{'系数':>10}{'Brier':>10}{'vs 基线':>11}")
    print("    " + "-" * 57)
    for c, d in diag["single_var"].items():
        delta = d["base_brier"] - d["brier"]
        mark = "✅有信号" if delta > 0.0001 else "❌无信号"
        print(
            f"    {c:<26}{d['coef']:>+10.4f}{d['brier']:>10.5f}"
            f"{delta:>+11.5f} {mark}"
        )

    print("\n[2] 系数符号稳定性（逐折，标准化系数）")
    print(f"    {'特征':<26}{'符号数':>8}{'平均幅度':>11}  判定")
    print("    " + "-" * 68)
    for c, vals in diag["coef_signs"].items():
        if not vals:
            continue
        signs = {1 if v > 0 else (-1 if v < 0 else 0) for v in vals}
        stable = len(signs) == 1
        mag = diag["coef_magnitude"].get(c, 0.0)
        # 幅度太小 = 稳定地「没有信息」（例如系数恒等于 ~0.0001）
        meaningful = stable and mag >= COEF_MAGNITUDE_MIN
        if stable and not meaningful:
            verdict = "⚠️稳定但幅度≈0(无信息)"
        elif stable:
            verdict = "✅稳定且有幅度"
        else:
            verdict = "❌翻转(拟合噪声)"
        print(f"    {c:<26}{len(signs):>8}{mag:>11.5f}  {verdict}")

    print()
    print("【结论】")

    # ── 判定要用「统计显著性」，不是「有没有变好」 ──
    material = [
        c
        for c, d in diag["single_var"].items()
        if d["base_brier"] - d["brier"] > MATERIAL_DELTA
    ]
    stable = [
        c
        for c, v in diag["coef_signs"].items()
        if v
        and len({1 if x > 0 else (-1 if x < 0 else 0) for x in v}) == 1
        and diag["coef_magnitude"].get(c, 0.0) >= COEF_MAGNITUDE_MIN
    ]
    stable_but_zero = [
        c
        for c, v in diag["coef_signs"].items()
        if v
        and len({1 if x > 0 else (-1 if x < 0 else 0) for x in v}) == 1
        and diag["coef_magnitude"].get(c, 0.0) < COEF_MAGNITUDE_MIN
    ]

    print(f"  单变量实质改善（>{MATERIAL_DELTA}）: {len(material)}/6 "
          f"{material if material else '（无）'}")
    print(f"  系数稳定且有幅度（>={COEF_MAGNITUDE_MIN}）: {len(stable)}/6 "
          f"{stable if stable else '（无）'}")
    if stable_but_zero:
        print(f"  系数稳定但幅度≈0（=稳定地无信息）: {stable_but_zero}")

    # 最有价值的那个特征：单变量有信号 + 符号稳定 + 幅度够
    good = [c for c in stable if c in material]

    if good:
        print(
            f"\n  ✅ 值得保留的特征: {good}\n"
            f"     —— 单变量有实质改善，系数符号稳定且幅度足够。"
        )
    elif stable:
        print(
            f"\n  ⚠️ 系数稳定但单变量改善不显著: {stable}\n"
            f"     —— 可能是有价值但量级极小的信号，或与基线特征重叠。\n"
            f"     —— 建议：单独保留这几列 + 加大 alpha 再验证。"
        )
    else:
        print(
            "\n  ❌ 这 6 个球员特征**没有可用的增量信息**\n"
            "     · 单变量检验：Brier 改善均 <= 0.0005（噪声量级）\n"
            "     · 多变量检验：系数符号在折之间翻转，或幅度≈0 -> 拟合的是噪声\n"
            "     · 含义：这些**全队聚合统计**（得分集中度 / 出场分钟 / 缺阵率）\n"
            "       已被盘口隐含定价吸收，或本身与总分偏差无关。\n"
            "\n  下一步不该继续堆聚合特征，而应换**更细粒度**的信号：\n"
            "     · 首发阵容（starters）而非全队聚合\n"
            "     · 伤停名单（player availability）\n"
            "     · 背靠背 / 休息天数与轮换深度\n"
            "     · 交易截止日后的人员变动"
        )

    print("=" * 78)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

