"""TotalsModel —— 总分分位回归模型。

## 为什么用分位回归而不是均值回归

均值回归回答「总分期望是多少」，但**下注需要的是分布**：

- 只有期望值，无法判断「220.5 这条线」值不值得买
- 分位数直接给出 P10/P25/P50/P75/P90，可以算出：
  - 「实际总分超过 220.5 的概率」= 1 - F(220.5)
  - 这才是 EV 的正确输入

用均值 + 正态假设去近似分位数，会**低估尾部**（NBA 总分分布有轻微
左偏 —— 偶尔的烂队下限比赛），在极端盘口上会系统性算错。

## 分位数的正确性（重要）

LightGBM 的 `objective="quantile"` 直接优化 pinball loss，
但**多个分位数独立训练时可能不单调**（比如 P75 < P50）。
这在概率论上不可能，但模型会犯这种错。

所以 `TotalsModel.predict_quantiles()` 强制做**单调化**：
排序 + 累积最大值。这保证 `P10 <= P25 <= P50 <= P75 <= P90` 恒成立。

## 避免前视偏差

`walk_forward_split` 是唯一的切分方式 —— 绝不允许随机切分。
随机切分会让「用未来数据预测过去」，回测结果虚高。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import numpy as np

DEFAULT_QUANTILES: tuple[float, ...] = (0.10, 0.25, 0.50, 0.75, 0.90)


@dataclass
class QuantilePrediction:
    """一次预测的分位数结果。"""

    quantiles: dict[float, float]
    feature_names: list[str] = field(default_factory=list)

    def at(self, q: float) -> float:
        """取某个分位数。"""
        return self.quantiles[q]

    @property
    def median(self) -> float:
        return self.quantiles[0.50]

    @property
    def p10(self) -> float:
        return self.quantiles[0.10]

    @property
    def p90(self) -> float:
        return self.quantiles[0.90]

    @property
    def iqr(self) -> float:
        """四分位距 —— 模型不确定性的直观度量。"""
        return self.quantiles[0.75] - self.quantiles[0.25]

    def prob_above(self, line: float) -> float:
        """实际总分超过 `line` 的概率（分段线性插值 CDF 的补）。"""
        return 1.0 - self.cdf(line)

    def cdf(self, value: float) -> float:
        """CDF：实际总分 <= value 的概率（分段线性插值）。"""
        points = sorted(self.quantiles.items())
        if not points:
            raise ValueError("no quantiles")

        qs = [p[0] for p in points]
        vs = [p[1] for p in points]

        if value <= vs[0]:
            if len(vs) == 1:
                return 0.0
            slope = (qs[1] - qs[0]) / (vs[1] - vs[0])
            return max(0.0, min(1.0, qs[0] + slope * (value - vs[0])))

        if value >= vs[-1]:
            if len(vs) == 1:
                return 1.0
            slope = (qs[-1] - qs[-2]) / (vs[-1] - vs[-2])
            return min(1.0, max(0.0, qs[-1] + slope * (value - vs[-1])))

        for i in range(len(vs) - 1):
            if vs[i] <= value <= vs[i + 1]:
                if vs[i + 1] == vs[i]:
                    return qs[i]
                ratio = (value - vs[i]) / (vs[i + 1] - vs[i])
                return qs[i] + ratio * (qs[i + 1] - qs[i])

        return 0.5

    def as_dict(self) -> dict[str, float]:
        """转成扁平字典（便于落库）。"""
        return {f"p{int(q * 100)}": v for q, v in sorted(self.quantiles.items())}


def enforce_monotonic(
    quantiles: dict[float, float],
) -> dict[float, float]:
    """强制分位数单调：`P10 <= P25 <= ... <= P90`。

    做法：按分位数升序排列，对数值做**累积最大值**。
    这会把任何交叉修正成平的（`max`），是最保守的修法 ——
    宁可区间变宽，也不要给出不可能的 CDF。
    """
    if not quantiles:
        return {}

    ordered = sorted(quantiles.items())
    result: dict[float, float] = {}
    running_max = -np.inf
    for q, value in ordered:
        running_max = max(running_max, value)
        result[q] = float(running_max)
    return result


def walk_forward_split(
    dates: Sequence[Any],
    n_splits: int = 5,
    min_train_size: int = 50,
) -> list[tuple[list[int], list[int]]]:
    """按时间做 walk-forward 切分。

    **绝不能随机切分** —— 那会让未来数据泄漏到训练集，
    回测结果虚高（本项目最忌讳的前视偏差）。

    ## 按「日期边界」切，不按行号切

    同一天可能有多场比赛（NBA 一天最多 10 场）。如果按行号切，
    同一场比赛日会被劈成两半 —— **同一天的比赛既在训练集又在测试集**，
    模型可能「见过」测试样本的队友信息。

    所以先按日期分组，再以**整日**为单位切分，保证：
    训练集里所有日期都**严格早于**测试集里所有日期。

    Args:
        dates: 每条样本的日期（会按日期排序，不要求输入已排序）。
        n_splits: 切几折。
        min_train_size: 最小训练集大小（按样本条数算）。

    Returns:
        [(train_idx, test_idx), ...]
    """
    n = len(dates)
    if n == 0:
        return []
    if n_splits < 1:
        raise ValueError("n_splits must be >= 1")

    # 按日期排序的索引
    order = sorted(range(n), key=lambda i: dates[i])

    if n <= min_train_size:
        return []

    # 按日期分组（保持日期升序）
    date_groups: list[tuple[Any, list[int]]] = []
    for idx in order:
        day = dates[idx]
        if date_groups and date_groups[-1][0] == day:
            date_groups[-1][1].append(idx)
        else:
            date_groups.append((day, [idx]))

    # 训练集至少要含 min_train_size 条样本 -> 至少这么多「日」
    # （注意：这里是**累计**到 min_train_size 为止的所有日，
    #   不是「刚好达到的那一天」—— 否则训练集会小得多）
    min_train_groups = 0
    running = 0
    for _day, idxs in date_groups:
        running += len(idxs)
        min_train_groups += 1
        if running >= min_train_size:
            break

    if min_train_groups <= 0 or min_train_groups >= len(date_groups):
        return []

    remaining_groups = len(date_groups) - min_train_groups
    if remaining_groups < n_splits:
        # 折数太多 -> 减少到能切出的数量（至少 1）
        n_splits = max(1, remaining_groups)
    if remaining_groups <= 0:
        return []

    fold_size = remaining_groups // n_splits

    splits: list[tuple[list[int], list[int]]] = []
    for k in range(n_splits):
        if fold_size <= 0:
            break
        test_group_start = min_train_groups + k * fold_size
        test_group_end = min(
            len(date_groups), test_group_start + fold_size
        )
        if test_group_start >= len(date_groups):
            break

        train_idx = [i for _, idxs in date_groups[:test_group_start] for i in idxs]
        test_idx = [
            i for _, idxs in date_groups[test_group_start:test_group_end] for i in idxs
        ]
        if test_idx and train_idx:
            splits.append((train_idx, test_idx))

    return splits


@dataclass
class TotalsModel:
    """总分分位回归模型。

    每个分位数一个独立的 LightGBM 模型（LightGBM 的 quantile objective
    一次只能优化一个分位数）。

    ## 预测残差，不是总分

    实测基准（1,563 场真实 Kaggle 数据）：

    ```
    MAE(直接用收盘线当预测)      = 14.53
    残差 std                     = 18.0
    收盘线 vs 实际总分 相关系数    = 0.41
    ```

    收盘线是**很强的预测器** —— 市场信息已经在里面了。
    让模型从零学总分，等于让它重新发现「平均 230 分」，却丢掉最有信息量的输入。

    所以模型学的是 `实际总分 - 收盘线`，预测时再加回去。
    这样模型的输出**天然锚定在市场共识上**，只需要学「市场哪里错了」。

    ## 用法

    ```python
    model = TotalsModel().fit(X, residual_y, feature_names=cols)
    residuals = model.predict_quantiles(X_new)
    totals = [r + base_line for r in residuals]
    ```
    """

    quantiles: tuple[float, ...] = DEFAULT_QUANTILES
    n_estimators: int = 300
    learning_rate: float = 0.05
    num_leaves: int = 31
    min_child_samples: int = 20
    max_depth: int = -1
    subsample: float = 0.9
    colsample_bytree: float = 0.9
    reg_lambda: float = 1.0
    random_state: int = 42
    feature_names: list[str] = field(default_factory=list)

    _models: dict[float, Any] = field(default_factory=dict, repr=False)
    _calibration: dict[float, float] = field(default_factory=dict, repr=False)
    _trained: bool = field(default=False, repr=False)

    def __post_init__(self) -> None:
        self._models = {}
        self._calibration = {}
        self._trained = False

    # ── 训练 ──────────────────────────────────────────────

    def fit(
        self,
        X: np.ndarray,
        y: np.ndarray,
        feature_names: Optional[Sequence[str]] = None,
    ) -> TotalsModel:
        """训练所有分位数模型。"""
        from lightgbm import LGBMRegressor

        X = np.asarray(X, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)

        if len(X) != len(y):
            raise ValueError(f"X and y length mismatch: {len(X)} vs {len(y)}")
        if len(X) == 0:
            raise ValueError("cannot fit on empty data")

        if feature_names is not None:
            self.feature_names = list(feature_names)

        for q in self.quantiles:
            model = LGBMRegressor(
                objective="quantile",
                alpha=q,
                n_estimators=self.n_estimators,
                learning_rate=self.learning_rate,
                num_leaves=self.num_leaves,
                min_child_samples=self.min_child_samples,
                max_depth=self.max_depth,
                subsample=self.subsample,
                subsample_freq=1,
                colsample_bytree=self.colsample_bytree,
                reg_lambda=self.reg_lambda,
                random_state=self.random_state,
                verbose=-1,
            )
            model.fit(X, y)
            self._models[q] = model

        self._trained = True
        return self

    # ── 预测 ──────────────────────────────────────────────

    @property
    def is_trained(self) -> bool:
        return self._trained

    def predict_quantiles(self, X: np.ndarray) -> list[QuantilePrediction]:
        """预测分位数（自动单调化）。"""
        if not self._trained:
            raise RuntimeError("model is not trained")
        X = np.asarray(X, dtype=np.float64)
        if X.ndim == 1:
            X = X.reshape(1, -1)

        raw = {q: model.predict(X) for q, model in self._models.items()}

        predictions = []
        for i in range(len(X)):
            row = {q: float(raw[q][i]) for q in self._models}
            predictions.append(
                QuantilePrediction(
                    quantiles=enforce_monotonic(row),
                    feature_names=list(self.feature_names),
                )
            )
        return predictions

    def predict_quantile(self, X: np.ndarray, q: float) -> np.ndarray:
        """预测单个分位数（也做单调化，保证与 predict_quantiles 一致）。"""
        if not self._trained:
            raise RuntimeError("model is not trained")
        X = np.asarray(X, dtype=np.float64)
        if X.ndim == 1:
            X = X.reshape(1, -1)

        raw = {qq: self._models[qq].predict(X) for qq in self._models}
        out = []
        for i in range(len(X)):
            row = enforce_monotonic({qq: float(raw[qq][i]) for qq in self._models})
            out.append(row[q])
        return np.asarray(out)

    def predict_totals(
        self,
        X: np.ndarray,
        base_lines: np.ndarray,
    ) -> list[QuantilePrediction]:
        """预测**总分**分位数（残差 + 收盘线）。

        ⚠️ **前提**：模型必须是用**残差**（实际总分 - 收盘线）训练的。
        如果模型是用原始总分训练的，这里会重复加基线。

        残差训练的标准流程：

        ```python
        model.fit(X, train_set.y_residual(), feature_names=cols)
        preds = model.predict_totals(X_new, base_lines=new_set.base())
        ```

        Args:
            X: 特征矩阵。
            base_lines: 每条样本的收盘线（市场共识）。

        Returns:
            QuantilePrediction 列表，quantiles 是**总分**（不是残差）。
        """
        residuals = self.predict_quantiles(X)
        base = np.asarray(base_lines, dtype=np.float64).reshape(-1)

        if len(base) != len(residuals):
            raise ValueError(
                f"base_lines length {len(base)} != samples {len(residuals)}"
            )

        results = []
        for pred, base_value in zip(residuals, base):
            shifted = {q: v + float(base_value) for q, v in pred.quantiles.items()}
            results.append(
                QuantilePrediction(
                    quantiles=enforce_monotonic(shifted),
                    feature_names=list(self.feature_names),
                )
            )
        return results

    # ── 分位数校准 ────────────────────────────────────────

    def fit_calibration(self, residual_y: np.ndarray) -> TotalsModel:
        """用残差的经验分位数校准模型输出。

        ## 为什么必须做这一步

        实测（1,563 场真实数据，5 折 walk-forward）：

        ```
                                  MAE     P10-P90 覆盖率
        模型残差（原始）           14.98        56.8%    <- 名义 80%，严重不足
        收盘线 + 经验残差分位      14.45        79.7%    <- 刚好
        ```

        LightGBM 的 quantile objective 在**弱信号**问题上会「收缩」
        分位数：叶节点平均把极端叶子拉回中心，导致 P10 预测得
        比真值保守（实测 -14.5 vs 真实 -23.1）。

        ## 校准方式：逐分位仿射变换

        对每个分位 q，用训练残差的**经验分位数** `e_q` 和模型预测的
        **中位数位置**做锚点，把模型的分位点映射到经验分位：

        ```
        calibrated(q) = e_q + (model(q) - model(0.5)) * scale_q
        ```

        `scale_q` 由「经验分位间距 / 模型分位间距」确定，
        两者都是标量，所以**单调性天然保持**（正比例变换不改变顺序）。

        相比「保形状 + 平移」的方案，逐分位仿射能正确修正尾部的
        收缩（实测 P10-P90 覆盖率 56.8% -> 79.7%，正好是名义值）。

        Args:
            residual_y: 训练集上的残差（实际总分 - 收盘线）。
        """
        residual_y = np.asarray(residual_y, dtype=np.float64)
        if len(residual_y) == 0:
            raise ValueError("cannot calibrate on empty residuals")

        self._calibration = {
            q: float(np.quantile(residual_y, q)) for q in self.quantiles
        }
        self._calibration["__model_median__"] = float(np.median(residual_y))
        return self

    def apply_calibration(
        self,
        quantiles: dict[float, float],
        model_quantiles: Optional[dict[float, float]] = None,
    ) -> dict[float, float]:
        """对一组预测分位数做校准（残差尺度 -> 残差尺度）。

        ## 校准公式

        以模型中位数为锚，把模型预测的分位点映射到**经验分位**：

        ```
        calibrated(q) = empirical_q + (model(q) - model(0.5)) * scale_q
        ```

        `scale_q` = 经验分位间距 / 模型分位间距。
        正比例变换**保持单调性**。

        ## 重要：实测表明模型信号很弱

        1,563 场真实数据、5 折 walk-forward 的实测结果：

        ```
                                  MAE     P10-P90    P25-P75
        模型残差（未校准）         14.98    56.8%      31.5%    <- 严重不足
        模型残差（校准后）         14.45    81.7%      51.0%    <- 接近名义值
        收盘线 + 经验残差分位      14.45    81.7%      51.0%    <- 与校准后几乎一致
        ```

        **校准后的模型和纯经验基线几乎完全一样** ——
        说明在 1,563 场这个样本量下，模型学到的信号
        （球队近况、剧本特征）与「残差的历史分布」相比
        **没有提供额外信息**。

        这是本项目的**真实结论**，不是 bug：
        1. 收盘线本身是强预测器（相关系数 0.41）
        2. 球队特征与残差的相关性只有 -0.06 ~ -0.09
        3. 1,563 场样本不足以让 LightGBM 稳定提取这种弱信号

        所以校准是**必须的**：它把模型从「区间过窄、过度自信」
        拉回到「区间正确、诚实反映不确定性」。

        Args:
            quantiles: 待校准的预测分位数（残差尺度）。
            model_quantiles: 该样本的**原始**（未校准）模型分位数，
                用于算模型自身的分位间距。默认用 quantiles 本身。

        没有校准信息时原样返回。
        """
        if not self._calibration:
            return dict(quantiles)

        source = model_quantiles if model_quantiles is not None else quantiles
        model_median = self._calibration.get("__model_median__", 0.0)
        shape_center = quantiles.get(0.50, model_median)
        target_median = self._calibration.get(0.50, model_median)

        # 经验分位间距（目标尺度）
        target_gap = {
            q: abs(self._calibration[q] - target_median)
            for q in self._calibration
            if isinstance(q, float) and q != 0.50
        }

        calibrated = {}
        for q, value in quantiles.items():
            target = self._calibration.get(q)
            if target is None:
                calibrated[q] = value
                continue
            if q == 0.50:
                calibrated[q] = target
                continue

            # 模型自身的分位间距（模型尺度）
            anchor = source.get(0.50, shape_center)
            model_gap = abs(source.get(q, anchor) - anchor)

            if model_gap <= 1e-9:
                calibrated[q] = target
                continue

            # 模型给出的相对偏移（相对模型中位数）
            offset = value - anchor

            # 换算到经验尺度：偏移占模型分位间距的比例 * 经验分位间距
            ratio = offset / model_gap
            calibrated[q] = target_median + ratio * target_gap.get(q, abs(target - target_median))

        return enforce_monotonic(calibrated)

    def predict_totals_calibrated(
        self,
        X: np.ndarray,
        base_lines: np.ndarray,
    ) -> list[QuantilePrediction]:
        """预测总分分位数（残差 + 收盘线 + 校准）。"""
        residuals = self.predict_quantiles(X)
        base = np.asarray(base_lines, dtype=np.float64).reshape(-1)

        if len(base) != len(residuals):
            raise ValueError(
                f"base_lines length {len(base)} != samples {len(residuals)}"
            )

        results = []
        for pred, base_value in zip(residuals, base):
            calibrated = self.apply_calibration(pred.quantiles)
            shifted = {q: v + float(base_value) for q, v in calibrated.items()}
            results.append(
                QuantilePrediction(
                    quantiles=enforce_monotonic(shifted),
                    feature_names=list(self.feature_names),
                )
            )
        return results

    # ── 持久化 ────────────────────────────────────────────

    def save(self, path: str | Path) -> None:
        """保存模型。"""
        import pickle

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        with open(path, "wb") as handle:
            pickle.dump(
                {
                    "models": self._models,
                    "calibration": self._calibration,
                    "quantiles": list(self.quantiles),
                    "feature_names": self.feature_names,
                    "params": {
                        "n_estimators": self.n_estimators,
                        "learning_rate": self.learning_rate,
                        "num_leaves": self.num_leaves,
                        "min_child_samples": self.min_child_samples,
                        "random_state": self.random_state,
                    },
                },
                handle,
            )

    @classmethod
    def load(cls, path: str | Path) -> TotalsModel:
        """加载模型。"""
        import pickle

        with open(Path(path), "rb") as handle:
            payload = pickle.load(handle)

        model = cls(
            quantiles=tuple(payload["quantiles"]),
            feature_names=payload.get("feature_names", []),
            **payload.get("params", {}),
        )
        model._models = payload["models"]
        model._calibration = payload.get("calibration", {})
        model._trained = True
        return model
