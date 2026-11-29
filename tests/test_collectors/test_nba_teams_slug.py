"""theoddsgap game_id slug -> tricode。

## 背景

theoddsgap 的 `game_id` 是紧凑连写的 slug：

    `nba-2026-10-20-bostonceltics-detroitpistons`

而 `home` / `away` 字段是**正常全名**（`Boston Celtics`），
`tricode_from_full_name` 直接就能处理。

那为什么还需要 slug 解析？因为 `source_ref` 是唯一稳定的主键 ——
队名写法会变（`LA Clippers` vs `Los Angeles Clippers`），
但 slug 里的队名片段是固定的。

## 难点

紧凑连写丢了词边界（`bostonceltics` 里 `Boston`/`Celtics` 的边界无法直接读出），
所以做法是**反查**：把已知队名也压成紧凑小写，建索引。

实测坑：
- 官方 `Oklahoma City` -> theoddsgap `oklacity`（缩写不同）
- 官方 `LA` -> theoddsgap `losangeles`（缩写不同）

所以索引必须同时收录多套写法。
"""

from __future__ import annotations

import pytest

from backend.collectors.nba_teams import (
    SLUG_OVERRIDES,
    tricode_from_full_name,
    tricode_from_slug,
)


class TestTricodeFromSlug:
    @pytest.mark.parametrize(
        ("slug", "expected"),
        [
            ("bostonceltics", "BOS"),
            ("detroitpistons", "DET"),
            ("goldenstatewarriors", "GSW"),
            ("losangeleslakers", "LAL"),
            ("philadelphia76ers", "PHI"),
        ],
    )
    def test_maps_compact_slug(self, slug: str, expected: str) -> None:
        assert tricode_from_slug(slug) == expected

    def test_theoddsgap_abbreviation_differs_from_official(self) -> None:
        """theoddsgap 用 `oklacity`，官方是 `oklahoma city`。"""
        assert tricode_from_slug("oklacitythunder") == "OKC"

    def test_los_angeles_slug_maps_to_correct_team(self) -> None:
        """theoddsgap 用 `losangeles`，官方是 `LA`。"""
        assert tricode_from_slug("losangeleslakers") == "LAL"
        assert tricode_from_slug("losangelesclippers") == "LAC"

    def test_keeps_existing_full_name_behavior(self) -> None:
        assert tricode_from_slug("Boston Celtics") == "BOS"
        assert tricode_from_slug("BostonCeltics") == "BOS"

    def test_handles_separator_variants(self) -> None:
        assert tricode_from_slug("boston-celtics") == "BOS"
        assert tricode_from_slug("boston_celtics") == "BOS"
        assert tricode_from_slug("  Boston   Celtics  ") == "BOS"

    def test_unknown_returns_uppercase_original(self) -> None:
        """匹配不上 -> 保留原样（大写去空格），不瞎猜。"""
        assert tricode_from_slug("SomeUnknownTeam") == "SOMEUNKNOWNTEAM"

    def test_empty_returns_empty(self) -> None:
        assert tricode_from_slug("") == ""

    def test_multicapital_run_stays_one_token(self) -> None:
        assert tricode_from_slug("NewOrleansPelicans") == "NOP"
        assert tricode_from_slug("OklahomaCityThunder") == "OKC"

    def test_agrees_with_full_name_mapping(self) -> None:
        """slug 映射必须和全名映射结果一致（防两套逻辑漂移）。"""
        for full in ("Boston Celtics", "Detroit Pistons", "Golden State Warriors"):
            camel = "".join(w.capitalize() for w in full.split())
            assert tricode_from_slug(camel) == tricode_from_full_name(full)

    def test_slug_overrides_cover_real_data(self) -> None:
        """overrides 必须覆盖官方写法与 theoddsgap 写法的差异。"""
        # theoddsgap 实测：oklacity / losangeles
        assert SLUG_OVERRIDES["oklacity"] == "OKC"
        assert SLUG_OVERRIDES["losangeles"] == "LAL"


class TestGameIdSlugParsing:
    def test_parses_game_id_with_teams(self) -> None:
        """从 game_id slug 里取出主客队。

        slug 顺序是 **[客队, 主队]** ——
        实测交叉验证（2026-10-20 揭幕战）：
        slug `...-bostonceltics-detroitpistons`，
        NBA 官方赛程 HOME=DET / AWAY=BOS。
        """
        from backend.collectors.nba_teams import parse_game_id_slug

        home, away = parse_game_id_slug("nba-2026-10-20-bostonceltics-detroitpistons")
        assert home == "DET"
        assert away == "BOS"

    def test_parses_slug_with_abbreviation_override(self) -> None:
        """`oklacitythunder` 走 override 解析。"""
        from backend.collectors.nba_teams import parse_game_id_slug

        home, away = parse_game_id_slug("nba-2026-10-20-sanantoniospurs-oklacitythunder")
        assert home == "OKC"
        assert away == "SAS"
