"""collect 命令的落库逻辑测试。

## 为什么这两个用例重要

它们锁住的是**两个真实踩过的坑**（都不是臆想出来的）：

1. **外键约束**：`odds_snapshot.game_id` 指向 `game.game_id`（NBA 官方 ID），
   而 theoddsgap 给的是它自己的 slug id。直接写会
   `IntegrityError: FOREIGN KEY constraint failed`。

2. **唯一约束**：`odds_snapshot` 的唯一键是 `(game_id, book, captured_at)`，
   即每家公司每轮只存一行。而 theoddsgap 同一场同一公司有多条线，
   全写进去会 `IntegrityError: UNIQUE constraint failed`。

两个都在真实网络冒烟时炸过，所以必须有测试守着。
"""

from backend.cli.commands import _consensus_per_book

# ── 共识线聚合 ────────────────────────────────────────────


def test_consensus_picks_the_most_frequent_line():
    """同一 (game, book) 多条线时，取出现次数最多的那条（共识线）。"""
    rows = [
        {"game_id": "0022600123", "book": "pinnacle", "line": 218.5,
         "odds": 1.90, "opening_odds": None, "opening_line": None,
         "trend": None, "source": "theoddsgap"},
        {"game_id": "0022600123", "book": "pinnacle", "line": 220.5,
         "odds": 1.91, "opening_odds": None, "opening_line": None,
         "trend": None, "source": "theoddsgap"},
        {"game_id": "0022600123", "book": "pinnacle", "line": 220.5,
         "odds": 1.89, "opening_odds": None, "opening_line": None,
         "trend": None, "source": "theoddsgap"},
    ]

    result = _consensus_per_book(rows)

    assert len(result) == 1
    assert result[0]["line"] == 220.5


def test_consensus_keeps_one_row_per_game_and_book():
    """每个 (game_id, book) 只出一行 —— 否则撞 UNIQUE 约束。"""
    rows = []
    for line in (218.5, 219.5, 220.5):
        rows.append({
            "game_id": "0022600123", "book": "pinnacle", "line": line,
            "odds": 1.90, "opening_odds": None, "opening_line": None,
            "trend": None, "source": "theoddsgap",
        })
    rows.append({
        "game_id": "0022600123", "book": "draftkings", "line": 219.0,
        "odds": 1.87, "opening_odds": None, "opening_line": None,
        "trend": None, "source": "theoddsgap",
    })

    result = _consensus_per_book(rows)

    assert len(result) == 2
    keys = {(item["game_id"], item["book"]) for item in result}
    assert keys == {("0022600123", "pinnacle"), ("0022600123", "draftkings")}


def test_consensus_takes_the_lower_line_when_tied():
    """并列时取更小的线（保守）。"""
    rows = [
        {"game_id": "g1", "book": "b1", "line": 220.5, "odds": 1.90,
         "opening_odds": None, "opening_line": None, "trend": None,
         "source": "theoddsgap"},
        {"game_id": "g1", "book": "b1", "line": 218.5, "odds": 1.88,
         "opening_odds": None, "opening_line": None, "trend": None,
         "source": "theoddsgap"},
    ]

    result = _consensus_per_book(rows)

    assert len(result) == 1
    assert result[0]["line"] == 218.5


def test_consensus_preserves_a_non_null_opening_price():
    """开盘价不能因为聚合被丢掉。"""
    rows = [
        {"game_id": "g1", "book": "pinnacle", "line": 220.5, "odds": 1.90,
         "opening_odds": None, "opening_line": None, "trend": None,
         "source": "theoddsgap"},
        {"game_id": "g1", "book": "pinnacle", "line": 220.5, "odds": 1.91,
         "opening_odds": 1.87, "opening_line": 219.5, "trend": None,
         "source": "theoddsgap"},
    ]

    result = _consensus_per_book(rows)

    assert result[0]["opening_odds"] == 1.87
    assert result[0]["opening_line"] == 219.5


def test_consensus_handles_empty_input():
    """空输入返回空列表（不炸）。"""
    assert _consensus_per_book([]) == []
