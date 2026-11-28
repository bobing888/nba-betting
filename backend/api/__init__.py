"""API 层 —— 对外暴露的 HTTP 接口。

分层：
- `schemas.py` —— 响应模型（对外契约唯一定义处）
- `repository.py` —— 读库 + ORM -> schema 转换
- `routes/` —— 路由
- `app.py` —— 应用组装
"""
