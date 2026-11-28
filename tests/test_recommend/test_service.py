"""推荐服务测试 —— 渲染、保留被否候选、按 value_score 排序。

## 为什么被否的候选也要返回

被否的候选是**评估门槛是否合理的唯一依据**。
如果只返回「买」的推荐，事后复盘时根本无从判断门槛是不是定得太严。
所以服务层返回全部候选，用 `decision` 字段区分。
"""

import pytest

from backend.recommend.service import (
    RecommendationService,
    render_recommendations,
)
from backend.recommend.value_score import ValueScore


def _score(**overrides) -> ValueScore:
    kwargs = dict(
        game_id="0022600123",
        side="over",
        line=218.5,
        odds=1.91,
        book="pinnacle",
        model_prob=0.55,
        market_prob=0.50,
        edge=0.05,
        ev=0.0505,
        value_score=1.6666666666666667,
        decision="bet",
        reason="模型概率高于市场去水概率 5.0 个百分点",
    )
    kwargs.update(overrides)
    return ValueScore(**kwargs)


@pytest.fixture
def service():
    return RecommendationService()


# ── 渲染今日推荐 ────────────────────────────────────────────


def test_service_renders_todays_recommendations(service):
    """给定固定输入 -> 输出条数正确，每条含 game_id / side / line / odds / ev / reason。"""
    scores = [
        _score(),
        _score(game_id="0022600124", line=225.5, odds=1.87, side="under"),
    ]
    rows = service.render(scores)

    assert len(rows) == 2
    for row in rows:
        assert set(row) >= {"game_id", "side", "line", "odds", "ev", "reason"}
        assert row["side"] in {"over", "under"}
        assert isinstance(row["odds"], float)
        assert isinstance(row["ev"], float)
        assert row["reason"]


def test_service_renders_empty_list_when_no_candidates(service):
    assert service.render([]) == []


def test_service_includes_rejected_candidates_with_reason(service):
    """EV 不足的候选也返回，但 decision == "pass" 且 reason 说明原因。"""
    rejected = _score(
        game_id="0022600999",
        decision="pass",
        ev=0.012,
        edge=0.008,
        value_score=0.26666666666666666,
        reason="EV 1.2% 低于门槛 3.0%",
    )
    rows = service.render([rejected])

    assert len(rows) == 1
    assert rows[0]["decision"] == "pass"
    assert rows[0]["reason"]
    assert "EV" in rows[0]["reason"]


def test_service_sorts_by_value_score_desc(service):
    """按 value_score 降序 —— 最好的机会排最前。"""
    low = _score(game_id="low", value_score=0.5)
    high = _score(game_id="high", value_score=3.2)
    mid = _score(game_id="mid", value_score=1.4)

    rows = service.render([low, high, mid])

    scores = [row["value_score"] for row in rows]
    assert scores == sorted(scores, reverse=True)
    assert rows[0]["game_id"] == "high"
    assert rows[-1]["game_id"] == "low"


def test_service_sort_is_stable_for_equal_value_scores(service):
    """value_score 相同时保持输入顺序（Python sort 是稳定的）。"""
    a = _score(game_id="a", value_score=1.0)
    b = _score(game_id="b", value_score=1.0)
    rows = service.render([a, b])
    assert [row["game_id"] for row in rows] == ["a", "b"]


def test_service_only_outputs_over_or_under(service):
    """任何情况下 side 都只能是 over / under。"""
    scores = [_score(side="over"), _score(side="under")]
    for row in service.render(scores):
        assert row["side"] in {"over", "under"}


def test_render_recommendations_produces_readable_text(service):
    """渲染函数输出纯文本，含关键字段，且不含外链（自包含）。"""
    scores = [_score(), _score(game_id="0022600124", decision="pass", ev=0.01)]
    text = render_recommendations(scores)

    assert "0022600123" in text
    assert "over" in text
    assert "218.5" in text
    assert "http://" not in text
    assert "https://" not in text


def test_render_recommendations_handles_empty(service):
    """空清单 -> 明确文案，不返回空白串。"""
    text = render_recommendations([])
    assert text.strip()
    assert "无" in text


def test_service_render_output_has_all_required_fields(service):
    """每行都要有完整的决策信息（不能缺 reason —— 无证据不推荐）。"""
    rows = service.render([_score()])
    required = {
        "game_id", "side", "line", "odds", "book",
        "model_prob", "market_prob", "edge", "ev",
        "value_score", "decision", "reason",
    }
    assert required.issubset(set(rows[0]))


def test_service_rejects_non_value_score_input(service):
    """服务只接受 ValueScore —— 防止裸 dict 混进来绕过门槛。"""
    with pytest.raises(TypeError):
        service.render([{"game_id": "x", "side": "over", "ev": 0.9}])
