"""岭回归残差模型 —— 标准化与不变量。

## 为什么测标准化

岭回归对特征**尺度敏感**：`alpha * ||w||^2` 的惩罚是均匀的，
但特征的方差不同 —— 量级差 1000 倍的特征会主导正则化，
把其余特征的系数压成 ≈0。

实测踩过：新增的 `core_minutes_loss`（0~8000）单变量系数显示 `+0.0000`，
不是没信号，是被尺度压扁了。

所以模型必须在 fit 时标准化，且 predict 时复用**同一套**训练集统计量。
"""

from __future__ import annotations

import numpy as np

from scripts.ab_backtest_player_signal import RidgeResidualModel


def _toy_data(n: int = 400, seed: int = 7) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """造一份「一个强信号 + 一个弱信号」的数据。

    第 0 列量级 1，第 1 列量级 5000 —— 未标准化时后者会压扁前者。
    """
    rng = np.random.default_rng(seed)
    x0 = rng.normal(size=n)
    x1 = rng.normal(size=n) * 5000.0
    X = np.column_stack([x0, x1])
    base = np.full(n, 0.5)
    y = np.clip(0.5 + 0.08 * x0 + 0.00002 * x1 + rng.normal(scale=0.05, size=n), 0, 1)
    return X, y, base


def test_standardization_keeps_small_scale_feature_from_being_flattened():
    """未标准化时被压扁的小尺度特征，标准化后应恢复非零系数。"""
    X, y, base = _toy_data()
    model = RidgeResidualModel(alpha=10.0).fit(X, y, base)

    # 两个特征都应有可观系数
    assert abs(model.w[0]) > 1e-4, "强信号特征被压扁"
    assert abs(model.w[1]) > 1e-8, "弱信号特征被尺度压成 0"


def test_standardization_invariant_to_feature_scaling():
    """特征整体放大 1000 倍，预测结果应不变。

    这是标准化的定义性质 —— 岭回归（带标准化）
    对特征缩放不变；未标准化时结果会剧烈变化。
    """
    X, y, base = _toy_data()
    model = RidgeResidualModel(alpha=10.0).fit(X, y, base)
    p1 = model.predict(X, base)

    scaled = RidgeResidualModel(alpha=10.0).fit(X * 1000.0, y, base)
    p2 = scaled.predict(X * 1000.0, base)

    assert np.allclose(p1, p2, atol=1e-9)


def test_predict_uses_training_statistics_only():
    """predict 必须复用训练的均值/标准差，不能拿输入重算。

    如果 predict 自己算标准化，验证集的信息就会泄漏进变换。
    """
    X, y, base = _toy_data()
    model = RidgeResidualModel(alpha=10.0).fit(X, y, base)

    train_mu = model._mu.copy()
    train_sd = model._sd.copy()

    # 用一批偏移很大的验证数据做预测
    model.predict(X + 5000.0, base)

    assert np.allclose(model._mu, train_mu)
    assert np.allclose(model._sd, train_sd)


def test_constant_column_does_not_break_fit():
    """常数列（标准差为 0）不应导致除零崩溃。"""
    X = np.column_stack([np.ones(50), np.arange(50.0)])
    y = np.full(50, 0.5)
    base = np.full(50, 0.5)

    model = RidgeResidualModel(alpha=10.0).fit(X, y, base)
    preds = model.predict(X, base)

    assert np.all(np.isfinite(preds))
