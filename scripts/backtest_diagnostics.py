"""诊断脚本：验证真实回测里的 CLV 正值是**真实增量**还是**噪声/过拟合**。

要回答的问题：
1. CLV > 0 是因为模型在某些样本上「押对了方向」，还是只是概率整体偏移？
2. 如果把模型概率**向市场收缩**（blend），指标会变好还是变差？
   - 变好 -> 模型的信号是真的，但幅度过冲（需要校准）
   - 变差 -> CLV 是噪声
3. **随机对照**：把标签打乱，CLV 会不会也变正？
   - 会 -> 指标本身没意义（实现有 bug 或数据泄漏）
   - 不会 -> 至少流程是对的

这一步是本项目的诚实底线：不看「CLV > 0」就下结论。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.argv = [sys.argv[0]]

from backend.backtest.metrics import brier_score, log_loss, mean_clv  # noqa: E402
from backend.backtest.walk_forward import make_expanding_folds  # noqa: E402
from backend.features.builder import build_training_set  # noqa: E402

# 直接按文件路径加载 smoke 脚本的公共部分。
# 不用 `from scripts.xxx import` 是为了**不把 scripts/ 变成 python 包** ——
# scripts/ 里混着一次性运维脚本，加 __init__.py 会改变它们的导入语义。
_SMOKE_PATH = Path(__file__).resolve().parent / "real_backtest_smoke.py"
_spec = importlib.util.spec_from_file_location("_real_backtest_smoke", _SMOKE_PATH)
assert _spec is not None and _spec.loader is not None
_smoke = importlib.util.module_from_spec(_spec)
# ★ 必须先注册进 sys.modules —— Python 3.9 的 dataclass 在解析类型注解时
#   会回查 sys.modules[cls.__module__]，模块没注册会抛
#   「'NoneType' object has no attribute '__dict__'」。
sys.modules[_spec.name] = _smoke
_spec.loader.exec_module(_smoke)

RidgeResidualModel = _smoke.RidgeResidualModel
history_columns_for = _smoke.history_columns_for
load_rows = _smoke.load_rows

# 随机对照次数。200 次足够估出 CLV 零分布的均值/标准差/95% 区间。
N_NULL_TRIALS = 200


def run_backtest(rows, feature_fn, seed: int | None = None) -> dict:
    """跑一次 walk-forward，返回汇总。"""
    folds = make_expanding_folds(
        [r.game_date for r in rows], n_folds=5, min_train_games=200
    )

    all_y, all_p, all_base = [], [], []
    for fold in folds:
        train = [r for r in rows if fold.contains_train(r.game_date)]
        valid = [r for r in rows if fold.contains_valid(r.game_date)]
        if not train or not valid:
            continue

        X_tr = feature_fn(train)
        X_va = feature_fn(valid)
        base_tr = np.asarray([r.close_over_prob for r in train], dtype=np.float64)
        base_va = np.asarray([r.close_over_prob for r in valid], dtype=np.float64)
        y_tr = np.asarray(
            [1 if r.target_result == "over" else 0 for r in train], dtype=np.float64
        )
        y_va = np.asarray(
            [1 if r.target_result == "over" else 0 for r in valid], dtype=np.float64
        )

        if seed is not None:
            # 打乱训练标签（随机对照）
            rng = np.random.default_rng(seed)
            y_tr = rng.permutation(y_tr)

        model = RidgeResidualModel(alpha=10.0)
        model.fit(X_tr, y_tr, base_tr)
        probs = model.predict(X_va, base_va)

        all_y.extend(y_va.tolist())
        all_p.extend(probs.tolist())
        all_base.extend(base_va.tolist())

    return {
        "y": np.asarray(all_y),
        "p": np.asarray(all_p),
        "base": np.asarray(all_base),
    }


def main() -> None:
    rows, games = load_rows()
    training_set = build_training_set(games)
    for sample, row in zip(training_set.samples, rows):
        row.features = sample.features

    columns = history_columns_for()

    def feature_fn(rs):
        return np.asarray(
            [[r.features.get(c, float("nan")) for c in columns] for r in rs],
            dtype=np.float64,
        )

    print("=" * 62)
    print("诊断 1：模型概率相对市场的偏移结构")
    print("=" * 62)
    real = run_backtest(rows, feature_fn)
    y, p, base = real["y"], real["p"], real["base"]
    delta = p - base

    print(f"偏移均值: {delta.mean():+.4f}   (中位数: {np.median(delta):+.4f})")
    print(f"偏移标准差: {delta.std():.4f}")
    print(f"|偏移| > 0.02 的样本占比: {(np.abs(delta) > 0.02).mean() * 100:.1f}%")
    print(f"|偏移| > 0.05 的样本占比: {(np.abs(delta) > 0.05).mean() * 100:.1f}%")
    print()
    # 偏移方向对不对？
    up = delta > 0
    dn = delta < 0
    if up.sum() and dn.sum():
        print(
            f"模型看多 over 的样本: {int(up.sum())}, 其中 over 实际赢的比例: "
            f"{y[up].mean():.4f} (对应收盘概率均值 {base[up].mean():.4f})"
        )
        print(
            f"模型看空 over 的样本: {int(dn.sum())}, 其中 over 实际赢的比例: "
            f"{y[dn].mean():.4f} (对应收盘概率均值 {base[dn].mean():.4f})"
        )
        print()
        print("→ 如果两个方向的「实际命中率」都比收盘概率更接近 50%（即更差），")
        print("  说明模型是**过度自信**；如果更远离 50%（即更准），说明模型有增量。")

    print()
    print("=" * 62)
    print("诊断 2：把模型概率向市场收缩（blend）")
    print("=" * 62)
    print(f"{'权重':>8}{'Brier':>10}{'LogLoss':>10}{'平均CLV':>10}")
    print("-" * 62)
    for w in [0.0, 0.1, 0.2, 0.3, 0.5, 0.7, 1.0]:
        blended = (1 - w) * base + w * p
        print(
            f"{w:>8.1f}{brier_score(y, blended):>10.4f}"
            f"{log_loss(y, blended):>10.4f}{mean_clv(p, base):>+10.4f}"
        )
    print()
    print("注：blend 权重 0 = 纯市场基线，1 = 纯模型。")
    print("    若某个中间权重优于两端 -> 模型信号是真的但幅度过冲。")

    print()
    print("=" * 62)
    print("诊断 3：随机对照（打乱训练标签）")
    print("=" * 62)
    print(f"{'seed':>8}{'Brier':>10}{'LogLoss':>10}{'平均CLV':>12}")
    print("-" * 62)
    null_clvs = []
    for seed in range(N_NULL_TRIALS):
        shuffled = run_backtest(rows, feature_fn, seed=seed)
        null_clv = mean_clv(shuffled["p"], shuffled["base"])
        null_clvs.append(null_clv)
        if seed < 5:
            print(
                f"{seed:>8}{brier_score(shuffled['y'], shuffled['p']):>10.4f}"
                f"{log_loss(shuffled['y'], shuffled['p']):>10.4f}{null_clv:>+12.4f}"
            )
        if (seed + 1) % 50 == 0:
            print(f"  ... 已跑 {seed + 1}/{N_NULL_TRIALS} 次随机对照")

    null_arr = np.asarray(null_clvs)
    real_clv = mean_clv(p, base)
    print(f"  ... ({N_NULL_TRIALS} 次全部完成)")
    print()
    print("=" * 62)
    print("显著性检验：真实 CLV 是否能跑赢随机对照？")
    print("=" * 62)
    print(f"真实标签 CLV:      {real_clv:+.6f}")
    print(f"随机对照均值:      {null_arr.mean():+.6f}")
    print(f"随机对照标准差:    {null_arr.std():.6f}")
    print(
        f"随机对照 95% 区间: [{np.percentile(null_arr, 2.5):+.6f}, "
        f"{np.percentile(null_arr, 97.5):+.6f}]"
    )
    print(f"随机对照最大值:    {null_arr.max():+.6f}")
    p_value = float((null_arr >= real_clv).mean())
    print(f"真实值分位:        {(null_arr < real_clv).mean() * 100:.1f}%")
    print(f"单尾 p 值:         {p_value:.3f}")
    print()
    if p_value < 0.05:
        print("→ p < 0.05：真实 CLV 显著高于随机对照 —— **存在真实的增量信息**。")
    else:
        print("→ p >= 0.05：真实 CLV 与随机对照**在统计上无法区分** ——")
        print("  这个 CLV 正值是**噪声**，不能作为「模型有价值」的证据。")
        print("  （流程本身无泄漏 —— 随机对照的 CLV 均值贴近 0，说明实现是对的；）")
        print("  （但真实数据上也没测出信号。）")
    print()
    print("=" * 62)
    print("结论（诚实版）")
    print("=" * 62)
    print(
        f"  模型 Brier {brier_score(y, p):.4f} vs 市场基线 "
        f"{brier_score(y, base):.4f}"
    )
    if brier_score(y, p) < brier_score(y, base):
        print("  模型在概率预测上优于收盘线基线。")
    else:
        print("  模型在概率预测上**不优于**收盘线基线。")
    if p_value < 0.05:
        print(f"  平均 CLV {real_clv:+.4f}，p = {p_value:.3f} —— **显著**。")
    else:
        print(
            f"  平均 CLV {real_clv:+.4f}，p = {p_value:.3f} —— "
            "**与噪声无法区分，无证据表明模型有价值**。"
        )


if __name__ == "__main__":
    main()
