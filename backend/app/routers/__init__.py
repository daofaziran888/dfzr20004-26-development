"""业务路由汇总：固定路径的编排路由先注册，避免被 /api/{module} 动态路径抢占。"""
from __future__ import annotations

from app.routers import resource, pipeline_routes, wind_routes

ROUTERS = [wind_routes, pipeline_routes, resource]
