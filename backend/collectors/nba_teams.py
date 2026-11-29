"""NBA 30 队参考数据。

**数据来源**：NBA 官方 `scheduleLeagueV2_1.json`（提取 00226* 常规赛场次里出现的队），
team_id / tricode / city / name 全部来自官方，不是手抄。

conference 是唯一的非官方字段（NBA 官方赛程 JSON 里没有），按当前赛季手动维护。

## 为什么需要这张表

theoddsgap 给的是**队全名**（`Oklahoma City Thunder`、`Philadelphia 76ers`），
要映射到 NBA 官方 game_id 必须先转成 tricode。
规则转换不可靠（`New Orleans Pelicans` 不是 `NOP`），所以用查表。

## 为什么要过滤

官方赛程 JSON 里会混入**非 NBA 球队**（如 `LON London Lions`）——
那是同一份赛程文件里的国际赛事。提取时按 `00226*` 常规赛 gameId 过滤，
正好留下 30 队。
"""

from __future__ import annotations

from typing import Optional

TEAMS: dict[str, dict[str, object]] = {
    'ATL': {
        "team_id": 1610612737,
        "tricode": 'ATL',
        "city": 'Atlanta',
        "name": 'Hawks',
        "conference": 'East',
    },
    'BKN': {
        "team_id": 1610612751,
        "tricode": 'BKN',
        "city": 'Brooklyn',
        "name": 'Nets',
        "conference": 'East',
    },
    'BOS': {
        "team_id": 1610612738,
        "tricode": 'BOS',
        "city": 'Boston',
        "name": 'Celtics',
        "conference": 'East',
    },
    'CHA': {
        "team_id": 1610612766,
        "tricode": 'CHA',
        "city": 'Charlotte',
        "name": 'Hornets',
        "conference": 'East',
    },
    'CHI': {
        "team_id": 1610612741,
        "tricode": 'CHI',
        "city": 'Chicago',
        "name": 'Bulls',
        "conference": 'East',
    },
    'CLE': {
        "team_id": 1610612739,
        "tricode": 'CLE',
        "city": 'Cleveland',
        "name": 'Cavaliers',
        "conference": 'East',
    },
    'DAL': {
        "team_id": 1610612742,
        "tricode": 'DAL',
        "city": 'Dallas',
        "name": 'Mavericks',
        "conference": 'West',
    },
    'DEN': {
        "team_id": 1610612743,
        "tricode": 'DEN',
        "city": 'Denver',
        "name": 'Nuggets',
        "conference": 'West',
    },
    'DET': {
        "team_id": 1610612765,
        "tricode": 'DET',
        "city": 'Detroit',
        "name": 'Pistons',
        "conference": 'East',
    },
    'GSW': {
        "team_id": 1610612744,
        "tricode": 'GSW',
        "city": 'Golden State',
        "name": 'Warriors',
        "conference": 'West',
    },
    'HOU': {
        "team_id": 1610612745,
        "tricode": 'HOU',
        "city": 'Houston',
        "name": 'Rockets',
        "conference": 'West',
    },
    'IND': {
        "team_id": 1610612754,
        "tricode": 'IND',
        "city": 'Indiana',
        "name": 'Pacers',
        "conference": 'East',
    },
    'LAC': {
        "team_id": 1610612746,
        "tricode": 'LAC',
        "city": 'LA',
        "name": 'Clippers',
        "conference": 'West',
    },
    'LAL': {
        "team_id": 1610612747,
        "tricode": 'LAL',
        "city": 'Los Angeles',
        "name": 'Lakers',
        "conference": 'West',
    },
    'MEM': {
        "team_id": 1610612763,
        "tricode": 'MEM',
        "city": 'Memphis',
        "name": 'Grizzlies',
        "conference": 'West',
    },
    'MIA': {
        "team_id": 1610612748,
        "tricode": 'MIA',
        "city": 'Miami',
        "name": 'Heat',
        "conference": 'East',
    },
    'MIL': {
        "team_id": 1610612749,
        "tricode": 'MIL',
        "city": 'Milwaukee',
        "name": 'Bucks',
        "conference": 'East',
    },
    'MIN': {
        "team_id": 1610612750,
        "tricode": 'MIN',
        "city": 'Minnesota',
        "name": 'Timberwolves',
        "conference": 'West',
    },
    'NOP': {
        "team_id": 1610612740,
        "tricode": 'NOP',
        "city": 'New Orleans',
        "name": 'Pelicans',
        "conference": 'West',
    },
    'NYK': {
        "team_id": 1610612752,
        "tricode": 'NYK',
        "city": 'New York',
        "name": 'Knicks',
        "conference": 'East',
    },
    'OKC': {
        "team_id": 1610612760,
        "tricode": 'OKC',
        "city": 'Oklahoma City',
        "name": 'Thunder',
        "conference": 'West',
    },
    'ORL': {
        "team_id": 1610612753,
        "tricode": 'ORL',
        "city": 'Orlando',
        "name": 'Magic',
        "conference": 'East',
    },
    'PHI': {
        "team_id": 1610612755,
        "tricode": 'PHI',
        "city": 'Philadelphia',
        "name": '76ers',
        "conference": 'East',
    },
    'PHX': {
        "team_id": 1610612756,
        "tricode": 'PHX',
        "city": 'Phoenix',
        "name": 'Suns',
        "conference": 'West',
    },
    'POR': {
        "team_id": 1610612757,
        "tricode": 'POR',
        "city": 'Portland',
        "name": 'Trail Blazers',
        "conference": 'West',
    },
    'SAC': {
        "team_id": 1610612758,
        "tricode": 'SAC',
        "city": 'Sacramento',
        "name": 'Kings',
        "conference": 'West',
    },
    'SAS': {
        "team_id": 1610612759,
        "tricode": 'SAS',
        "city": 'San Antonio',
        "name": 'Spurs',
        "conference": 'West',
    },
    'TOR': {
        "team_id": 1610612761,
        "tricode": 'TOR',
        "city": 'Toronto',
        "name": 'Raptors',
        "conference": 'East',
    },
    'UTA': {
        "team_id": 1610612762,
        "tricode": 'UTA',
        "city": 'Utah',
        "name": 'Jazz',
        "conference": 'West',
    },
    'WAS': {
        "team_id": 1610612764,
        "tricode": 'WAS',
        "city": 'Washington',
        "name": 'Wizards',
        "conference": 'East',
    },
}


def team_info(tricode: str) -> Optional[dict[str, object]]:
    """按 tricode 取球队信息。找不到返回 None。"""
    return TEAMS.get(tricode.upper())


# 队名别名 —— 官方叫法与数据源叫法不一致的地方。
#
# 实测差异：
#   官方       LA Clippers / LA Lakers
#   theoddsgap Los Angeles Clippers / Los Angeles Lakers
#
# 不用别名表就会漏掉 1/43 场（Clippers 那场）—— 命中率 42/43。
ALIASES: dict[str, str] = {
    "los angeles clippers": "LAC",
    "los angeles lakers": "LAL",
    "la clippers": "LAC",
    "la lakers": "LAL",
    "golden state warriors": "GSW",
    "new orleans pelicans": "NOP",
    "oklahoma city thunder": "OKC",
    "philadelphia 76ers": "PHI",
    "portland trail blazers": "POR",
    "san antonio spurs": "SAS",
    "utah jazz": "UTA",
    "washington wizards": "WAS",
}


def _compact(name: str) -> str:
    """把队名压成紧凑小写（`Boston Celtics` -> `bostonceltics`）。"""
    return "".join(name.lower().split())


# theoddsgap 的 slug 写法与官方写法不一致的地方。
#
# 实测（2026-11-29 拉取 43 场让分 CSV，读 game_id slug）：
#   官方 `Oklahoma City Thunder` -> theoddsgap `oklacitythunder`
#   官方 `LA Lakers`             -> theoddsgap `losangeleslakers`
#
# 索引按**片段**建（城市片段 / 队名片段分开），所以 override 只需登记
# 城市片段（`oklacity`）—— 队名片段 `thunder` 官方已有。
SLUG_OVERRIDES: dict[str, str] = {
    "oklacity": "OKC",
    "losangeles": "LAL",
}

# 紧凑队名反查表 —— 处理 theoddsgap 的无空格 slug。
#
# 建两类索引：
# 1. **整名**：`bostonceltics` -> BOS（直接命中）
# 2. **片段**：`thunder` -> OKC、`oklacity` -> OKC（用于拼不出整名时回退）
_COMPACT_INDEX: dict[str, str] = {}
_COMPACT_TOKENS: dict[str, str] = {}
for _tri, _info in TEAMS.items():
    _full = f"{_info['city']} {_info['name']}"
    _COMPACT_INDEX[_compact(_full)] = _tri
    _COMPACT_INDEX[_compact(str(_info["name"]))] = _tri
    _COMPACT_INDEX[_compact(str(_info["city"]))] = _tri
    _COMPACT_TOKENS[_compact(str(_info["name"]))] = _tri
for _alias_name, _alias_tri in ALIASES.items():
    _COMPACT_INDEX[_compact(_alias_name)] = _alias_tri
for _override_name, _override_tri in SLUG_OVERRIDES.items():
    _COMPACT_INDEX[_compact(_override_name)] = _override_tri
    _COMPACT_TOKENS[_compact(_override_name)] = _override_tri


def tricode_from_full_name(full_name: str) -> str:
    """队全名 -> tricode。`Boston Celtics` -> `BOS`。

    匹配顺序：
    1. 别名表（处理 `Los Angeles Clippers` vs `LA Clippers`）
    2. 官方全名精确匹配
    3. 只匹配城市 / 只匹配队名
    4. 找不到 -> 返回大写去空格的原串（宁可保留原样，也不要猜错）
    """
    if not full_name:
        return ""

    normalized = " ".join(full_name.split()).lower()

    alias = ALIASES.get(normalized)
    if alias:
        return alias

    for tri, info in TEAMS.items():
        if normalized == f"{info['city']} {info['name']}".lower():
            return tri

    # 退化：只匹配城市（处理 `LA Clippers` 这类）
    for tri, info in TEAMS.items():
        if normalized == str(info["city"]).lower():
            return tri

    # 退化：只匹配队名
    for tri, info in TEAMS.items():
        if normalized == str(info["name"]).lower():
            return tri

    return " ".join(full_name.split()).upper()


def _split_camel(slug: str) -> str:
    """驼峰连写拆词：`BostonCeltics` -> `Boston Celtics`。

    ## 边界规则

    - `NewOrleansPelicans` -> `New Orleans Pelicans`（普通驼峰）
    - 连续大写串（缩写）保持为一个 token：
      `Philadelphia76ers` -> `Philadelphia 76ers`（数字也算边界）
    - 已经是空格分隔 -> 原样返回（避免二次拆词）
    """
    if not slug:
        return ""

    # 已有空格 -> 不拆
    if " " in slug.strip():
        return slug.strip()

    out: list[str] = []
    current: list[str] = []
    for index, char in enumerate(slug):
        if char.isupper() and current and index > 0:
            prev = slug[index - 1]
            nxt = slug[index + 1] if index + 1 < len(slug) else ""
            # 边界：前一个是小写/数字 且（下一个是小写 或 前一个是数字）
            is_boundary = (
                (prev.islower() or prev.isdigit())
                and (nxt.islower() or nxt.isdigit() or prev.isdigit())
            )
            if is_boundary:
                out.append("".join(current))
                current = [char]
                continue
        current.append(char)
    if current:
        out.append("".join(current))
    return " ".join(out)


def tricode_from_slug(slug: str) -> str:
    """theoddsgap 的队名 slug -> tricode。

    ## 两种输入形态

    1. **紧凑全小写**（`bostonceltics` / `oklacitythunder`）
       —— 词边界已丢失，只能靠 `_COMPACT_INDEX` 反查。
       查不到就原样退回，不瞎猜。

    2. **驼峰连写**（`BostonCeltics`）或**正常全名**（`Boston Celtics`）
       —— 拆词后交给 `tricode_from_full_name` 的别名表 / 精确匹配。

    Args:
        slug: 队名 slug（也接受正常全名）。

    Returns:
        tricode；匹配不上时保留原样（大写去空格），不瞎猜。
    """
    if not slug:
        return ""

    # 先把 `-` / `_` 当分隔符
    cleaned = slug.replace("-", " ").replace("_", " ").strip()
    if not cleaned:
        return ""

    # 紧凑全小写 -> 反查
    if cleaned.islower() and " " not in cleaned:
        hit = _tricode_by_compact(cleaned)
        if hit:
            return hit
        # 整名查不到 -> 片段回退（`oklacitythunder` -> 城市片段 `oklacity`）
        hit = _tricode_by_token(cleaned)
        if hit:
            return hit
        return cleaned.upper()

    # 驼峰 -> 拆词 -> 全名映射
    spaced = _split_camel(cleaned)
    tricode = tricode_from_full_name(spaced)

    # 全名映射失败时，尝试紧凑反查（`BostonCeltics` 拆词失败的情况）
    if tricode == spaced.upper():
        hit = _tricode_by_compact(cleaned)
        if hit:
            return hit
        hit = _tricode_by_token(cleaned)
        if hit:
            return hit
        # 拆词后仍匹配不上 -> 保留原样连写（不瞎猜，也不擅自加空格）
        return cleaned.upper()

    return tricode


def _tricode_by_compact(compact: str) -> Optional[str]:
    """紧凑小写队名（`bostonceltics`）-> tricode。

    做法：把每个已知队名也压成紧凑小写，建反查表。
    这样不需要猜驼峰边界（`bostonceltics` 的边界信息已经丢了）。
    """
    key = "".join(compact.split())
    return _COMPACT_INDEX.get(key)


def _tricode_by_token(compact: str) -> Optional[str]:
    """紧凑 slug 里含已知片段 -> tricode。

    用于整名查不到的情况：`oklacitythunder` 里含片段 `oklacity`（override）
    或 `thunder`（官方队名片段），两者都指向 OKC。

    ## 为什么需要

    theoddsgap 的 slug 把城市+队名压在一起，
    而城市写法可能与官方不同（`oklacity` vs `oklahoma city`），
    所以整名匹配会失败，必须能靠**片段**命中。

    ## 判定

    要求命中片段**唯一** —— 多个片段指向不同队时判定失败
    （宁可失败，也不要猜错队）。
    """
    key = "".join(compact.split())
    if not key:
        return None

    hits = {tri for token, tri in _COMPACT_TOKENS.items() if token and token in key}
    if len(hits) == 1:
        return hits.pop()
    return None


def parse_game_id_slug(game_id: str) -> tuple[Optional[str], Optional[str]]:
    """从 theoddsgap 的 game_id slug 里解析出（主队, 客队）tricode。

    格式：`nba-2026-10-20-bostonceltics-detroitpistons`

    ## 顺序：slug 是 [客队, 主队]

    实测交叉验证（2026-10-20 揭幕战）：
    - slug `...-bostonceltics-detroitpistons`
    - NBA 官方赛程：HOME=DET, AWAY=BOS
    - theoddsgap 的 `home`/`away` 字段：`home='Detroit Pistons'`, `away='Boston Celtics'`

    三方一致 —— slug 第一段是**客队**，第二段是**主队**。

    ## 难点

    队名片段是紧凑连写，两段之间没有分隔符。
    做法：靠紧凑反查表（整名）+ 片段回退（`oklacity`）解析。

    Args:
        game_id: theoddsgap 的 game_id。

    Returns:
        (主队 tricode, 客队 tricode)；解析不出返回 (None, None)。
    """
    if not game_id:
        return None, None

    parts = game_id.split("-")
    if len(parts) < 6:
        return None, None

    # `nba` 前缀 + 日期 3 段（年 / 月 / 日）-> 剩下两段是队名
    # 注：theoddsgap 的日期是 `2026-10-20` 形式，但 slug 里可能带前导零
    # 或缺日（`2026-10`），所以这里**从后往前取最后两段**更稳。
    away_slug, home_slug = parts[-2], parts[-1]
    away = _tricode_by_compact(away_slug) or _tricode_by_token(away_slug)
    home = _tricode_by_compact(home_slug) or _tricode_by_token(home_slug)
    if away is None or home is None:
        return None, None
    return home, away
