"""Walk-forward 折切分的测试。

核心不变量：**训练集永远不碰未来**。
随机切分会让「用未来数据预测过去」，回测结果虚高。
"""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta

import pytest

from backend.backtest.walk_forward import Fold, make_expanding_folds


def _dates(n: int) -> list[date]:
    """n 个连续日期（每天一个「比赛日」）。"""
    start = date(2025, 10, 1)
    return [start + timedelta(days=i) for i in range(n)]


def test_fold_never_trains_on_future_games():
    """每折的训练集最大日期必须**严格早于**验证集最小日期。"""
    folds = make_expanding_folds(_dates(400), n_folds=5, min_train_games=100)

    assert len(folds) > 0
    for fold in folds:
        assert fold.train_end < fold.valid_start
        assert fold.train_start <= fold.train_end
        assert fold.valid_start <= fold.valid_end


def test_folds_are_chronological():
    """折与折之间按时间推进，验证窗口不倒退。"""
    folds = make_expanding_folds(_dates(400), n_folds=5, min_train_games=100)

    assert len(folds) > 1
    for prev, curr in zip(folds, folds[1:]):
        assert curr.fold_index == prev.fold_index + 1
        assert curr.valid_start > prev.valid_end
        assert curr.train_start >= prev.train_start


def test_fold_uses_expanding_window():
    """扩张窗口：第 2 折的训练集比第 1 折大（训练起点不移动）。"""
    folds = make_expanding_folds(_dates(400), n_folds=5, min_train_games=100)

    assert len(folds) > 1
    first, second = folds[0], folds[1]
    # 训练起点相同（扩张，不是滑窗）
    assert first.train_start == second.train_start
    # 训练终点推进
    assert second.train_end > first.train_end


def test_make_expanding_folds_rejects_nonpositive_n_folds():
    """非法参数必须显式报错，而不是静默返回空列表。"""
    with pytest.raises(ValueError):
        make_expanding_folds(_dates(100), n_folds=0)


def test_make_expanding_folds_returns_empty_when_data_too_small():
    """样本不够训练时返回空列表 —— 没有折就没法回测。"""
    assert make_expanding_folds(_dates(10), n_folds=5, min_train_games=100) == []


def test_fold_is_frozen_dataclass():
    """Fold 是不可变的 —— 回测过程中不能被意外改写。"""
    fold = Fold(
        fold_index=0,
        train_start=date(2025, 10, 1),
        train_end=date(2025, 11, 1),
        valid_start=date(2025, 11, 2),
        valid_end=date(2025, 11, 10),
    )

    with pytest.raises(dataclasses.FrozenInstanceError):
        fold.fold_index = 5  # type: ignore[misc]
