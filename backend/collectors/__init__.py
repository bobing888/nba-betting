"""数据采集层。

职责划分（只做大小分）：
- 盘口    -> OddsGapCollector（theoddsgap，主源）
- 比分/统计 -> NbaCdnCollector（NBA 官方 CDN）
- 赛程/校验 -> EspnCollector
"""
