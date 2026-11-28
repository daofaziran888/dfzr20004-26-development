"""过闸排班领域服务：关联航次，某航次在某船闸排班。

侧风期间申报过闸要先做“侧风闸次校验”：按船型（空载/重载）统计同一船闸、
同一闸次、同一批次的已确认船舶是否已到上限，并核对单船不得同时持有两个
已确认闸次；校验通过才留位并确认。撤回只释放该船在原闸次占用的名额。
"""
from __future__ import annotations

from typing import Any

from app.services import crosswind
from app.services.base import BaseModuleService
from app.store import store


class LockBookingService(BaseModuleService):
    MODULE = "lock_booking"
    ENTITY = "过闸申请"
    OPERATION_TERM = "申报过闸"
    LIST_FIELDS = [
        "船闸名称", "申请通过时间", "排队序号", "预计等候",
        "航段", "闸次", "载重状态", "防风批次", "闸次位置",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["船闸名称", "申请通过时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "申报过闸": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = []

    REF_FIELDS = ["voyage_id", "vessel_id", "route_id"]
    ALLOW_EXTRA_VALUES = True

    # ── 查询 ──────────────────────────────────────────────────────────

    def get_voyage(self, booking_id: int) -> dict[str, Any] | None:
        """获取过闸申请关联的航次。"""
        entry = store.find("lock_booking", booking_id)
        if entry and entry.get("voyage_id"):
            return store.find("voyage", entry["voyage_id"])
        return None

    def crosswind_check(self, booking_id: int) -> dict[str, Any]:
        """对单条过闸申请执行侧风闸次校验。"""
        return crosswind.check_booking(booking_id)

    def wind_batch(self, booking_id: int) -> dict[str, Any]:
        """出具该过闸申请所在闸次的过闸防风批次单。"""
        result = crosswind.build_wind_batches(booking_id=booking_id)
        sheets = result.get("sheets") or []
        return sheets[0] if sheets else {
            "单据类型": "过闸防风批次单",
            "批次号": "",
            "船舶": [],
            "message": result.get("message") or "该闸次暂无已确认过闸申请",
        }

    def wind_batches(self, **filters: Any) -> dict[str, Any]:
        """出具全部过闸防风批次单，可按船闸/闸次/航段/日期筛选。"""
        return crosswind.build_wind_batches(**filters)

    def decorate(self, row: dict[str, Any]) -> dict[str, Any]:
        """给列表行补上本闸次的实时占用、剩余位置与侧风校验结果。"""
        view = dict(row)
        try:
            check = crosswind.check_booking(int(row.get("id")))
            snapshot = crosswind.lockage_snapshot(row)
        except (TypeError, ValueError):
            return view
        if not check.get("found"):
            return view
        alert = check.get("alert")
        occupancy = snapshot.get("已确认") or {}
        remaining = snapshot.get("剩余位置") or {}
        view.update({
            "本闸次空载": occupancy.get(crosswind.EMPTY, 0),
            "本闸次重载": occupancy.get(crosswind.LOADED, 0),
            "剩余空载位置": remaining.get(crosswind.EMPTY),
            "剩余重载位置": remaining.get(crosswind.LOADED),
            "同批艘数": snapshot.get("实际通过艘数"),
            "侧风校验": "通过" if check.get("allowed") else "未通过",
            "侧风校验说明": check.get("message"),
            "侧风预警等级": (alert or {}).get("预警等级", ""),
            "侧风预警航段": (alert or {}).get("影响航段", ""),
            "侧风预警时段": (alert or {}).get("有效时段", ""),
            "侧风空载上限": ((alert or {}).get("上限") or {}).get(crosswind.EMPTY),
            "侧风重载上限": ((alert or {}).get("上限") or {}).get(crosswind.LOADED),
        })
        return view

    def list_entries(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        items, total = super().list_entries(**kwargs)
        return [self.decorate(item) for item in items], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        return self.decorate(entry)

    # ── 登记 ──────────────────────────────────────────────────────────

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super().create_entry(values)
        if entry is None:
            return entry, missing
        entry.setdefault("status", self.STATUS_ORDER[0])
        return entry, []

    # ── 动作 ──────────────────────────────────────────────────────────

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        if action in ("侧风校验", "侧风闸次校验"):
            check = crosswind.check_booking(entry_id)
            label = "通过" if check.get("allowed") else "未通过"
            return (
                self.decorate(entry) if check.get("allowed") else None,
                f"侧风闸次校验{label}：{check.get('message')}",
            )

        if action == "出具防风批次单":
            return self.decorate(entry), "已出具过闸防风批次单"

        if action == "申报过闸":
            return self._confirm(entry)

        if action == "撤回记录":
            return self._withdraw(entry)

        return super().run_action(entry_id, action)

    def _confirm(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """申报过闸：先做侧风闸次校验，通过后确认并留位。"""
        check = crosswind.check_booking(int(entry.get("id")))
        if not check.get("allowed"):
            return None, check.get("message") or "侧风闸次校验未通过"

        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False

        # 已留位的申请重复申报时保留原位置；首次确认使用最小可用空位。
        position = crosswind.as_int(entry.get("闸次位置")) or check.get("position") or 1
        entry["闸次位置"] = position

        if not entry.get("航段"):
            entry["航段"] = crosswind.booking_segment_of(entry)
        if not entry.get("闸次"):
            entry["闸次"] = crosswind.lockage_no_of(entry)
        if not entry.get("防风批次"):
            entry["防风批次"] = crosswind.batch_label_of(entry)
        if not entry.get("船名"):
            entry["船名"] = crosswind.vessel_name_of(entry)
        if not entry.get("载重状态"):
            entry["载重状态"] = crosswind.load_state_of(entry)

        alert = check.get("alert") or {}
        entry["侧风校验"] = "通过"
        entry["侧风校验说明"] = check.get("message")
        entry["校验预警"] = alert.get("预警编号")
        entry["校验预警等级"] = alert.get("预警等级")
        entry["校验空载上限"] = (alert.get("上限") or {}).get(crosswind.EMPTY)
        entry["校验重载上限"] = (alert.get("上限") or {}).get(crosswind.LOADED)
        entry["剩余空载位置"] = (check.get("remaining") or {}).get(crosswind.EMPTY)
        entry["剩余重载位置"] = (check.get("remaining") or {}).get(crosswind.LOADED)
        return entry, (
            f"{self.ENTITY}已申报过闸；{check.get('message')}"
        )

    def _withdraw(self, entry: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """撤回：只释放本船在该闸次占用的名额，不影响其他闸次/批次。"""
        key = crosswind.lockage_key_of(entry)
        released_position = crosswind.as_int(entry.get("闸次位置"))
        was_confirmed = entry.get("status") == "已确认"
        entry["status"] = "已撤回"
        entry["pending"] = True
        entry["abnormal"] = False
        entry["闸次位置"] = None
        entry["原闸次位置"] = released_position
        entry["释放闸次"] = key[1]
        entry["释放船闸"] = key[0]
        if was_confirmed and released_position:
            message = (
                f"{self.ENTITY}已撤回，仅释放 {key[0] or '—'} 闸次 "
                f"{key[1].lstrip('@') or '—'} 的第 {released_position} 位"
            )
        else:
            message = f"{self.ENTITY}已撤回（原未占用该闸次位置）"
        return entry, message
