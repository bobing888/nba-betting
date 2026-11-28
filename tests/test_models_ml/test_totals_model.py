"""TotalsModel 测试。

重点：
1. **分位数单调性** —— 模型会犯这个错，必须由代码兜住。
2. **walk-forward 切分** —— 绝不能前视。
3. **CDF 插值** —— EV 计算的基础。
"""

import numpy as np
import pytest

from backend.models_ml.totals_model import (
    DEFAULT_QUANTILES,
    QuantilePrediction,
    TotalsModel,
    enforce_monotonic,
    walk_forward_split,
)


@pytest.fixture
def synthetic_data():
    """合成数据：y = 220 + 3*x0 + noise。"""
    rng = np.random.default_rng(42)
    X = rng.random((300, 4))
    y = 220 + 3 * X[:, 0] + rng.normal(0, 4, 300)
    return X, y


@pytest.fixture
def trained_model(synthetic_data):
    X, y = synthetic_data
    model = TotalsModel(n_estimators=50, min_child_samples=10)
    model.fit(X, y, feature_names=["a", "b", "c", "d"])
    return model


# ── 单调性 ─────────────────────────────────────────────────


def test_enforce_monotonic_fixes_crossing_quantiles():
    """模型犯的错：P75 < P50。"""
    raw = {0.10: 200.0, 0.25: 210.0, 0.50: 220.0, 0.75: 215.0, 0.90: 235.0}

    fixed = enforce_monotonic(raw)

    assert fixed[0.75] == 220.0  # 抬到 P50
    assert fixed[0.90] == 235.0


def test_enforce_monotonic_keeps_valid_input():
    raw = {0.10: 200.0, 0.25: 210.0, 0.50: 220.0, 0.75: 230.0, 0.90: 240.0}

    assert enforce_monotonic(raw) == raw


def test_enforce_monotonic_handles_empty():
    assert enforce_monotonic({}) == {}


def test_predictions_are_always_monotonic(trained_model):
    """**核心保证**：任何输入下分位数都必须单调。"""
    rng = np.random.default_rng(7)
    X = rng.random((50, 4)) * 100  # 故意用极端输入逼出交叉

    for pred in trained_model.predict_quantiles(X):
        values = [pred.quantiles[q] for q in sorted(pred.quantiles)]
        assert values == sorted(values), values


def test_predict_quantile_matches_predict_quantiles(trained_model):
    """单分位数接口必须和批量接口一致（都做单调化）。"""
    X = np.random.default_rng(1).random((20, 4))

    batch = trained_model.predict_quantiles(X)
    single = trained_model.predict_quantile(X, 0.50)

    for i, pred in enumerate(batch):
        assert abs(pred.quantiles[0.50] - single[i]) < 1e-9


# ── 训练 ───────────────────────────────────────────────────


def test_model_is_trained_after_fit(trained_model):
    assert trained_model.is_trained


def test_model_rejects_empty_data():
    model = TotalsModel()

    with pytest.raises(ValueError, match="empty"):
        model.fit(np.zeros((0, 3)), np.zeros(0))


def test_model_rejects_length_mismatch():
    model = TotalsModel()

    with pytest.raises(ValueError, match="mismatch"):
        model.fit(np.zeros((10, 3)), np.zeros(5))


def test_predict_before_fit_raises():
    model = TotalsModel()

    with pytest.raises(RuntimeError, match="not trained"):
        model.predict_quantiles(np.zeros((1, 3)))


def test_model_learns_the_signal(trained_model):
    """y = 220 + 3*x0，模型应该学到这个关系。"""
    X = np.zeros((2, 4))
    X[1, 0] = 1.0
    preds = trained_model.predict_quantiles(X)

    assert preds[1].median - preds[0].median > 1.0


def test_model_stores_feature_names(trained_model):
    assert trained_model.feature_names == ["a", "b", "c", "d"]


def test_default_quantiles_are_standard():
    assert DEFAULT_QUANTILES == (0.10, 0.25, 0.50, 0.75, 0.90)


# ── 持久化 ─────────────────────────────────────────────────


def test_model_roundtrips_through_disk(trained_model, tmp_path):
    path = tmp_path / "model.pkl"
    trained_model.save(path)

    loaded = TotalsModel.load(path)

    assert loaded.is_trained
    assert loaded.feature_names == trained_model.feature_names
    X = np.random.default_rng(3).random((5, 4))
    original = trained_model.predict_quantiles(X)
    restored = loaded.predict_quantiles(X)
    for a, b in zip(original, restored):
        assert a.quantiles == b.quantiles


# ── walk-forward 切分 ───────────────────────────────────────


def test_walk_forward_split_has_no_overlap():
    from datetime import date, timedelta

    dates = [date(2025, 1, 1) + timedelta(days=i) for i in range(300)]

    splits = walk_forward_split(dates, n_splits=5, min_train_size=50)

    assert len(splits) == 5
    for train_idx, test_idx in splits:
        assert set(train_idx).isdisjoint(set(test_idx))


def test_walk_forward_split_train_is_always_in_the_past():
    """**防前视的核心断言**：训练集的所有日期都早于测试集。"""
    from datetime import date, timedelta

    dates = [date(2025, 1, 1) + timedelta(days=i) for i in range(300)]

    splits = walk_forward_split(dates, n_splits=5, min_train_size=50)

    for train_idx, test_idx in splits:
        max_train_date = max(dates[i] for i in train_idx)
        min_test_date = min(dates[i] for i in test_idx)
        assert max_train_date < min_test_date


def test_walk_forward_split_grows_over_time():
    """后面的折训练集更大（模拟真实部署）。"""
    from datetime import date, timedelta

    dates = [date(2025, 1, 1) + timedelta(days=i) for i in range(300)]

    splits = walk_forward_split(dates, n_splits=4, min_train_size=50)

    sizes = [len(train) for train, _ in splits]
    assert sizes == sorted(sizes)
    assert sizes[-1] > sizes[0]


def test_walk_forward_split_handles_small_dataset():
    from datetime import date, timedelta

    dates = [date(2025, 1, 1) + timedelta(days=i) for i in range(20)]

    assert walk_forward_split(dates, n_splits=5, min_train_size=50) == []


def test_walk_forward_split_handles_empty():
    assert walk_forward_split([], n_splits=3) == []


def test_walk_forward_split_handles_unsorted_dates():
    """输入没排序也要正确 —— 内部会自己排。"""
    from datetime import date

    dates = [date(2025, 3, 1), date(2025, 1, 1), date(2025, 2, 1)] * 60

    splits = walk_forward_split(dates, n_splits=3, min_train_size=50)

    assert splits
    for train_idx, test_idx in splits:
        max_train = max(dates[i] for i in train_idx)
        min_test = min(dates[i] for i in test_idx)
        assert max_train < min_test


def test_walk_forward_split_never_splits_the_same_day():
    """**关键**：同一天的比赛不能既在训练集又在测试集。

    NBA 一天最多 10 场，按行号切会把当天劈成两半 ->
    模型可能见过测试样本当天的上下文。
    """
    from datetime import date, timedelta

    # 每天 5 场，连续 60 天
    dates = []
    for day in range(60):
        for _game in range(5):
            dates.append(date(2025, 1, 1) + timedelta(days=day))

    splits = walk_forward_split(dates, n_splits=3, min_train_size=50)

    for train_idx, test_idx in splits:
        train_days = {dates[i] for i in train_idx}
        test_days = {dates[i] for i in test_idx}
        assert train_days.isdisjoint(test_days)


# ── CDF / 概率 ──────────────────────────────────────────────


def _prediction() -> QuantilePrediction:
    return QuantilePrediction(quantiles={
        0.10: 200.0, 0.25: 210.0, 0.50: 220.0, 0.75: 230.0, 0.90: 240.0,
    })


def test_cdf_at_median_is_half():
    pred = _prediction()

    assert abs(pred.cdf(220.0) - 0.5) < 1e-9


def test_cdf_is_monotonic():
    pred = _prediction()
    values = [pred.cdf(v) for v in range(190, 251, 5)]

    assert values == sorted(values)


def test_cdf_below_range_is_zero():
    pred = _prediction()

    assert pred.cdf(100.0) == 0.0


def test_cdf_above_range_is_one():
    pred = _prediction()

    assert pred.cdf(1000.0) == 1.0


def test_prob_above_is_complement_of_cdf():
    pred = _prediction()

    for value in (200.0, 220.0, 235.0):
        assert abs(pred.prob_above(value) + pred.cdf(value) - 1.0) < 1e-9


def test_prob_above_at_median_is_half():
    pred = _prediction()

    assert abs(pred.prob_above(220.0) - 0.5) < 1e-9


def test_iqr_measures_spread():
    pred = _prediction()

    assert pred.iqr == 20.0


def test_as_dict_uses_p_prefix():
    pred = _prediction()

    d = pred.as_dict()

    assert d["p10"] == 200.0
    assert d["p50"] == 220.0
    assert set(d) == {"p10", "p25", "p50", "p75", "p90"}


# ── 校准 ───────────────────────────────────────────────────


def test_fit_calibration_records_empirical_quantiles():
    model = TotalsModel()
    residuals = np.array([-20.0, -10.0, 0.0, 10.0, 20.0])

    model.fit_calibration(residuals)

    assert model._calibration[0.50] == 0.0
    # np.quantile 会线性插值，所以不是端点值
    assert model._calibration[0.10] == pytest.approx(-16.0)
    assert model._calibration[0.90] == pytest.approx(16.0)


def test_fit_calibration_rejects_empty():
    model = TotalsModel()

    with pytest.raises(ValueError, match="empty"):
        model.fit_calibration(np.array([]))


def test_apply_calibration_without_calibration_is_identity():
    model = TotalsModel()
    q = {0.10: -20.0, 0.50: 0.0, 0.90: 20.0}

    assert model.apply_calibration(q) == q


def test_apply_calibration_corrects_under_dispersed_quantiles():
    """模型预测过窄（P10=-14.5 而真值 -23.1）-> 校准后应接近真值。"""
    model = TotalsModel()
    model.fit_calibration(np.array([-23.0, -12.0, 0.0, 12.0, 23.0]))

    calibrated = model.apply_calibration({
        0.10: -14.5, 0.25: -7.3, 0.50: 0.9, 0.75: 9.2, 0.90: 17.4,
    })

    # 校准后应精确落到经验分位上（模型只保留相对形状）
    assert calibrated[0.10] == pytest.approx(-18.6, abs=0.1)
    assert calibrated[0.25] == pytest.approx(-12.0, abs=0.1)
    assert calibrated[0.50] == pytest.approx(0.0, abs=0.1)
    assert calibrated[0.75] == pytest.approx(12.0, abs=0.1)
    assert calibrated[0.90] == pytest.approx(18.6, abs=0.1)


def test_apply_calibration_preserves_monotonicity():
    model = TotalsModel()
    model.fit_calibration(np.array([-23.0, -12.0, 0.0, 12.0, 23.0]))

    calibrated = model.apply_calibration({
        0.10: -14.5, 0.25: -7.3, 0.50: 0.9, 0.75: 9.2, 0.90: 17.4,
    })

    values = [calibrated[q] for q in sorted(calibrated)]
    assert values == sorted(values)


def test_calibration_survives_save_load(trained_model):
    trained_model.fit_calibration(np.array([-23.0, -12.0, 0.0, 12.0, 23.0]))

    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "m.pkl"
        trained_model.save(path)
        loaded = TotalsModel.load(path)

        assert loaded._calibration[0.10] == pytest.approx(
            float(np.quantile(np.array([-23.0, -12.0, 0.0, 12.0, 23.0]), 0.10))
        )


def test_predict_totals_adds_base_line(trained_model):
    """预测总分 = 残差分位 + 收盘线。

    注意：`trained_model` 是用**原始 y** 训练的（不是残差），
    所以这里只验证「基线被加上了」，不验证数值合理性。
    残差训练的正确性由集成测试覆盖。
    """
    X = np.zeros((2, 4))
    base = np.array([220.0, 230.0])

    preds = trained_model.predict_totals(X, base)

    assert len(preds) == 2
    # 模型输出（~219）+ base(220) 应该 ~439
    for pred, b in zip(preds, base):
        assert pred.median > b


def test_predict_totals_on_residual_model_is_correct():
    """残差模型 + 基线 = 合理的总分。"""
    rng = np.random.default_rng(11)
    X = rng.random((200, 3))
    base = np.full(200, 220.0)
    residual_y = rng.normal(0, 18, 200)

    model = TotalsModel(n_estimators=50, min_child_samples=10)
    model.fit(X, residual_y)

    preds = model.predict_totals(X, base)

    medians = np.array([p.median for p in preds])
    assert abs(medians.mean() - 220.0) < 5.0


def test_predict_totals_rejects_length_mismatch(trained_model):
    with pytest.raises(ValueError, match="base_lines length"):
        trained_model.predict_totals(np.zeros((2, 4)), np.array([220.0]))
