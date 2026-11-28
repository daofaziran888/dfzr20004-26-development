"""过闸防风批次单 / 侧风闸次校验接口。

- GET /api/wind/batches                       出具全部过闸防风批次单
- GET /api/wind/lock/{booking_id}/batch       出具某申请所在闸次的批次单
- GET /api/wind/lock/{booking_id}/check       单条侧风闸次校验
- GET /api/wind/alert/{alert_id}/scope        预警航段与有效时间
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from app.services import crosswind
from app.services.lock_booking import LockBookingService

router = APIRouter(prefix="/api/wind", tags=["过闸防风"])
lock_service = LockBookingService()


@router.get("/batches")
def wind_batches(
    lock_name: str | None = Query(default=None),
    lockage: str | None = Query(default=None),
    segment: str | None = Query(default=None),
    date: str | None = Query(default=None),
) -> dict[str, Any]:
    """过闸防风批次单：按船闸+闸次出单，列明同批船型、上限、实际通过与剩余位置。"""
    return lock_service.wind_batches(
        lock_name=lock_name, lockage=lockage, segment=segment, date=date)


@router.get("/lock/{booking_id}/batch")
def wind_batch(booking_id: int) -> dict[str, Any]:
    """某条过闸申请所在闸次的过闸防风批次单。"""
    return lock_service.wind_batch(booking_id)


@router.get("/lock/{booking_id}/check")
def crosswind_check(booking_id: int) -> dict[str, Any]:
    """对单条过闸申请做侧风闸次校验，返回是否放行、同批占用与剩余位置。"""
    return crosswind.check_booking(booking_id)


@router.get("/alert/{alert_id}/scope")
def weather_alert_scope(alert_id: int) -> dict[str, Any]:
    """查明预警的影响航段、有效时间与各船型上限。"""
    return crosswind.alert_scope(alert_id)
