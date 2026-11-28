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
