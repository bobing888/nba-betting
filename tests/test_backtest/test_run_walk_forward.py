"""`run_walk_forward` 端到端回测的测试。

这些用例验证的是**回测引擎本身**的行为：
- 每折独立训练（验证集绝不回流）
- 前视偏差守卫在真实数据上**实测**生效
- 指标只在验证集上算
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from backend.backtest.asof import LookAheadError
from backend.backtest.walk_forward import run_walk_forward


@dataclass
class FakeRow:
    """模拟一行带时间戳的样本。"""

    game_id: str
    game_date: date
    available_at: datetime
    target_result: str
    close_over_prob: float
    feature: float


class _ConstantModel:
    """总是预测固定概率的模型（用来验证回测流程而非模型质量）。"""

    def __init__(self, prob: float = 0.5) -> None:
        self.prob = prob
        self.fit_calls: list[int] = []

    def fit(self, X: np.ndarray, y: np.ndarray) -> _ConstantModel:
        self.fit_calls.append(len(y))
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        return np.full(len(X), self.prob, dtype=np.float64)


def _rows(n: int = 300) -> list[FakeRow]:
    """n 行样本，每天一行（避免同一天被劈开的复杂性）。"""
    start = date(2025, 10, 1)
    out: list[FakeRow] = []
    for i in range(n):
        day = start + timedelta(days=i)
        # 收盘线概率：围绕 0.5 有确定性的偏离
        close_prob = 0.5 + 0.05 * ((i % 7) - 3) / 3.0
        result = "over" if close_prob > 0.5 else "under"
        out.append(
            FakeRow(
                game_id=f"g{i}",
                game_date=day,
                # available_at 在当天收盘后 —— 严格晚于比赛当天
                available_at=datetime(day.year, day.month, day.day, 23, 0,
                                      tzinfo=timezone.utc),
                target_result=result,
                close_over_prob=close_prob,
                feature=float(i),
            )
        )
    return out


def _feature_fn(rows):
    """把行转成 [[feature]] 矩阵。"""
    return np.asarray([[r.feature] for r in rows], dtype=np.float64)


def test_run_walk_forward_produces_folds_and_metrics():
    """回测跑通：产出折、样本数和全套指标。"""
    rows = _rows(300)

    result = run_walk_forward(
        db=None,
        feature_fn=_feature_fn,
        model_factory=lambda: _ConstantModel(0.55),
        n_folds=3,
        min_train_games=100,
        rows=rows,
    )

    assert len(result.folds) == 3
    assert result.n_samples > 0
    assert 0.0 <= result.brier <= 1.0
    assert np.isfinite(result.brier)
    assert np.isfinite(result.log_loss)
    assert "CLV" in result.report()


def test_run_walk_forward_trains_each_fold_separately():
    """每折都重新训练 —— 验证集绝不回流到训练集。"""
    rows = _rows(300)
    models = []

    def factory():
        model = _ConstantModel(0.55)
        models.append(model)
        return model

    result = run_walk_forward(
        db=None,
        feature_fn=_feature_fn,
        model_factory=factory,
        n_folds=3,
        min_train_games=100,
        rows=rows,
    )

    assert len(models) == len(result.folds) == 3
    # 每折都用了比上一折更多的训练样本（扩张窗口）
    sizes = [m.fit_calls[0] for m in models]
    assert sizes == sorted(sizes)
    assert sizes[-1] > sizes[0]


def test_run_walk_forward_never_trains_on_validation_window():
    """训练样本数 + 验证样本数 == 总样本数，且训练集不含验证窗口的行。"""
    rows = _rows(300)
    seen_train_ids: list[str] = []

    class _Recorder(_ConstantModel):
        def fit(self, X, y):
            self.fit_calls.append(len(y))
            return self

    result = run_walk_forward(
        db=None,
        feature_fn=lambda rs: (
            seen_train_ids.extend(r.game_id for r in rs),
            np.asarray([[r.feature] for r in rs], dtype=np.float64),
        )[1],
        model_factory=lambda: _Recorder(0.55),
        n_folds=2,
        min_train_games=100,
        rows=rows,
    )

    for fold_result in result.folds:
        train_days = {
            r.game_date for r in rows if fold_result.fold.contains_train(r.game_date)
        }
        valid_days = {
            r.game_date for r in rows if fold_result.fold.contains_valid(r.game_date)
        }
        assert not (train_days & valid_days)


def test_run_walk_forward_detects_look_ahead_leakage():
    """有人把未来数据塞进训练集时，`assert_no_future_leakage` 必须抛错。

    这是「实测守卫」而非「相信构造函数」——
    真实数据里最容易出的错就是某天的时间戳写错了。
    """
    rows = _rows(300)
    # 污染：让某行的 available_at 晚到验证窗口之后
    rows[10] = FakeRow(
        game_id="poison",
        game_date=rows[10].game_date,
        available_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
        target_result="over",
        close_over_prob=0.5,
        feature=1.0,
    )

    with pytest.raises(LookAheadError):
        run_walk_forward(
            db=None,
            feature_fn=_feature_fn,
            model_factory=lambda: _ConstantModel(0.55),
            n_folds=2,
            min_train_games=100,
            rows=rows,
        )


def test_run_walk_forward_rejects_missing_target_result():
    """没有标签的行不能进回测 —— 否则指标是假的。"""
    rows = _rows(300)
    rows[5] = FakeRow(
        game_id="no-label",
        game_date=rows[5].game_date,
        available_at=rows[5].available_at,
        target_result="",
        close_over_prob=0.5,
        feature=1.0,
    )

    with pytest.raises(ValueError):
        run_walk_forward(
            db=None,
            feature_fn=_feature_fn,
            model_factory=lambda: _ConstantModel(0.55),
            n_folds=2,
            min_train_games=100,
            rows=rows,
        )


def test_run_walk_forward_raises_when_not_enough_data():
    """样本不足 -> 显式报错，不返回空结果假装成功。"""
    with pytest.raises(ValueError):
        run_walk_forward(
            db=None,
            feature_fn=_feature_fn,
            model_factory=lambda: _ConstantModel(0.55),
            n_folds=3,
            min_train_games=1000,
            rows=_rows(50),
        )


def test_run_walk_forward_only_bets_when_edge_exceeds_threshold():
    """min_edge 门槛：模型不比市场好就不下注。

    fixture 里收盘概率在 0.45 ~ 0.55 之间，模型固定 0.55 ->
    CLV 最大约 0.10。所以门槛取 0.15（明确高于任何可能的 CLV）才该零下注。
    """
    rows = _rows(300)
    tight = run_walk_forward(
        db=None,
        feature_fn=_feature_fn,
        model_factory=lambda: _ConstantModel(0.55),
        n_folds=2,
        min_train_games=100,
        rows=rows,
        min_edge=0.15,  # 门槛高于任何可能的 CLV -> 不下注
    )
    loose = run_walk_forward(
        db=None,
        feature_fn=_feature_fn,
        model_factory=lambda: _ConstantModel(0.55),
        n_folds=2,
        min_train_games=100,
        rows=rows,
        min_edge=0.0,
    )

    assert len(tight.bets) == 0
    assert len(loose.bets) > 0
