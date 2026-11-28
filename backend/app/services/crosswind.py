"""侧风闸次校验：按船型（空载/重载）与同一闸次、同一批次核定通过上限。

约定口径：
- 只统计同一船闸、同一闸次、同一批次的“已确认”过闸申请。其他闸次（包括
  下一个时段）和其他批次不计入本次校验。
- 侧风预警必须“已确认”，且其影响航段与过闸航段一致、申请通过时间落在预警
  有效时段内。其他航段的预警不影响本批。
- 上限按载重类别（空载/重载）分别计算。预警记录可直接给出“空载上限/重载上限”，
  也可以在备注里写明“每批至多 1 艘空载船”；未写时按预警等级取默认值。
- 一艘船撤回后只释放它在原闸次、原批次占用的名额，其他闸次/批次不受影响。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Iterable

from app.store import store

CONFIRMED = "已确认"
WITHDRAWN = "已撤回"
EMPTY = "空载"
LOADED = "重载"
UNKNOWN = "未知"
LOAD_STATES = (EMPTY, LOADED)

CROSSWIND_TYPES = ("侧风", "横风")

# 预警未显式给出上限时按等级收紧；数值含义是“同一闸次同一批次内该船型上限”。
DEFAULT_LIMITS: dict[str, dict[str, int]] = {
    "蓝色": {EMPTY: 2, LOADED: 3},
    "黄色": {EMPTY: 1, LOADED: 3},
    "橙色": {EMPTY: 1, LOADED: 2},
    "红色": {EMPTY: 0, LOADED: 1},
}

_LEVEL_RANK = {"红色": 0, "橙色": 1, "黄色": 2, "蓝色": 3}

_DATETIME_RE = re.compile(
    r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?"
)

_ALERT_SEGMENT_KEYS = ("影响航段", "预警航段", "航段")
_BOOKING_SEGMENT_KEYS = ("航段", "过闸航段", "所在航段", "预警航段")
_PERIOD_KEYS = ("有效时段", "生效时段", "有效时间", "预警时段", "生效时间", "有效期", "有效期限")
_LOCKAGE_KEYS = ("闸次", "闸次号", "闸次编号")
_LOCK_NAME_KEYS = ("船闸名称", "船闸")
_BATCH_KEYS = ("防风批次", "防风批次号", "批次号", "批次单号")
_SLOT_KEYS = ("申请通过时间", "过闸时间", "通过时间", "计划通过时间")
_VESSEL_NAME_KEYS = ("船名", "船舶名称")

_STATE_KEYS = ("载重状态", "载重类别", "装载状态", "载态", "船型", "载重")
_EMPTY_WORDS = ("空载", "空船", "空航", "空载航行", "空载船", "空载状态")
_LOADED_WORDS = ("重载", "满载", "重船", "满载航行", "重载船", "满载状态")

_EMPTY_LIMIT_KEYS = (
    "空载上限", "空载限额", "空载通过上限", "空载船上限", "空载船限额",
    "空载船每批上限", "空载船舶上限",
)
_LOADED_LIMIT_KEYS = (
    "重载上限", "重载限额", "重载通过上限", "重载船上限", "重载船限额",
    "重载船每批上限", "重载船舶上限",
)
_GENERIC_LIMIT_KEYS = (
    "通过上限", "每批上限", "批次上限", "限额", "船型上限", "限制规则",
    "限制条件", "上限规则", "防风限额", "通行规则", "限载规则", "限制",
)
_LOOSE_LIMIT_KEYS = (
    "备注说明", "备注", "说明", "描述", "预警内容", "内容", "规则",
)


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _first_text(row: dict[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = _text(row.get(key))
        if value:
            return value
    return ""


def as_int(value: Any) -> int | None:
    """宽松取整：接受整数、浮点和形如“1 艘”的文本。"""
    if value is None:
        return None
    text = _text(value)
    if not text:
        return None
    match = re.search(r"-?\d+", text)
    if not match:
        return None
    return int(match.group(0))


def _to_datetime(raw: str) -> datetime | None:
    """把日期或日期时间文本解析成 datetime；只有日期时按 00:00 处理。"""
    match = _DATETIME_RE.search(raw or "")
    if not match:
        return None
    year, month, day = (int(match.group(i)) for i in (1, 2, 3))
    hour = int(match.group(4) or 0)
    minute = int(match.group(5) or 0)
    second = int(match.group(6) or 0)
    try:
        return datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def _period_bounds(raw: str) -> tuple[datetime | None, datetime | None]:
    """解析有效时段，支持“A至B”“A~B”“A到B”以及单个日期。

    只有日期、没有具体时刻的结束日按当天 23:59:59 处理，避免漏掉当天晚班船舶。
    """
    matches = list(_DATETIME_RE.finditer(raw or ""))
    if not matches:
        return None, None
    start = _to_datetime(matches[0].group(0))
    if start is None:
        return None, None
    if len(matches) == 1:
        return start, start.replace(hour=23, minute=59, second=59)
    end = _to_datetime(matches[-1].group(0))
    if end is None:
        return start, start.replace(hour=23, minute=59, second=59)
    if matches[-1].group(4) is None:
        end = end.replace(hour=23, minute=59, second=59)
    return start, end


def _norm_segment(raw: str) -> str:
    value = _text(raw)
    value = re.sub(r"[\s　]+", "", value)
    value = re.sub(r"[-–—~～至到/]", "-", value)
    value = value.replace("航段", "")
    value = value.strip("段-")
    return value.casefold()


def _segment_tokens(raw: str) -> list[str]:
    tokens = []
    for piece in _norm_segment(raw).split("-"):
        piece = piece.strip()
        for suffix in ("港", "段", "码头", "水域", "航道", "河段", "区"):
            if piece.endswith(suffix) and len(piece) > len(suffix):
                piece = piece[: -len(suffix)]
        if piece:
            tokens.append(piece)
    return tokens


def segment_matches(left: str, right: str) -> bool:
    """航段比较：忽略空白、连接符与“段/港”等后缀，支持包含关系。"""
    a_text, b_text = _norm_segment(left), _norm_segment(right)
    if not a_text or not b_text:
        return False
    if a_text == b_text or a_text in b_text or b_text in a_text:
        return True
    a_tokens, b_tokens = _segment_tokens(left), _segment_tokens(right)
    if not a_tokens or not b_tokens:
        return False
    if len(a_tokens) > len(b_tokens):
        a_tokens, b_tokens = b_tokens, a_tokens
    for token in a_tokens:
        if not any(token in other or other in token for other in b_tokens):
            return False
    return True


# ── 单条过闸申请字段解析 ──────────────────────────────────────────

def load_state_of(booking: dict[str, Any]) -> str:
    """取载重类别。优先取过闸申请，其次船舶/航次；仍无法判断时归为未知。"""
    for source in (booking, vessel_of(booking) or {}, voyage_of(booking) or {}):
        for key in _STATE_KEYS:
            value = _text(source.get(key))
            if value in _EMPTY_WORDS:
                return EMPTY
            if value in _LOADED_WORDS:
                return LOADED
    return _infer_load_state_from_cargo(booking)


def _infer_load_state_from_cargo(booking: dict[str, Any]) -> str:
    voyage = voyage_of(booking)
    if not voyage:
        return UNKNOWN
    voyage_id = voyage.get("id")
    plans = [
        plan for plan in store.rows("load_plan")
        if plan.get("voyage_id") == voyage_id and _text(plan.get("舱位分配"))
    ]
    manifests = [m for m in store.rows("cargo_manifest") if m.get("voyage_id") == voyage_id]
    if plans:
        return LOADED
    if manifests:
        weights = [as_int(m.get("托运重量")) for m in manifests]
        if any((weight or 0) > 0 for weight in weights):
            return LOADED
        return EMPTY
    return UNKNOWN


def voyage_of(booking: dict[str, Any]) -> dict[str, Any] | None:
    voyage_id = booking.get("voyage_id")
    if voyage_id in (None, ""):
        return None
    return store.find("voyage", voyage_id)


def vessel_of(booking: dict[str, Any]) -> dict[str, Any] | None:
    direct_id = booking.get("vessel_id")
    if direct_id not in (None, ""):
        return store.find("vessel", direct_id)
    voyage = voyage_of(booking)
    if not voyage or voyage.get("vessel_id") in (None, ""):
        return None
    return store.find("vessel", voyage["vessel_id"])


def vessel_identity(booking: dict[str, Any]) -> tuple[str, Any] | None:
    """“单船不得同时持有两个已确认闸次”所用的船舶身份。"""
    vessel = vessel_of(booking)
    if vessel and vessel.get("id") is not None:
        return ("id", int(vessel["id"]))
    direct = booking.get("vessel_id")
    if direct not in (None, ""):
        return ("id", as_int(direct) or direct)
    name = _first_text(booking, _VESSEL_NAME_KEYS)
    if name:
        return ("name", name)
    voyage = voyage_of(booking)
    if voyage:
        name = _first_text(voyage, _VESSEL_NAME_KEYS)
        if name:
            return ("name", name)
    return None


def vessel_name_of(booking: dict[str, Any]) -> str:
    vessel = vessel_of(booking)
    if vessel:
        return _text(vessel.get("船名")) or "—"
    name = _first_text(booking, _VESSEL_NAME_KEYS)
    if name:
        return name
    voyage = voyage_of(booking)
    if voyage:
        return _first_text(voyage, _VESSEL_NAME_KEYS) or "—"
    return "—"


def lock_name_of(booking: dict[str, Any]) -> str:
    return _first_text(booking, _LOCK_NAME_KEYS)


def slot_text_of(booking: dict[str, Any]) -> str:
    return _first_text(booking, _SLOT_KEYS)


def slot_time_of(booking: dict[str, Any]) -> datetime | None:
    return _to_datetime(slot_text_of(booking))


def lockage_no_of(booking: dict[str, Any]) -> str:
    """闸次号：显式字段优先；否则用防风批次；再否则按申请通过时间归并。"""
    explicit = _first_text(booking, _LOCKAGE_KEYS)
    if explicit:
        return explicit
    batch = _first_text(booking, _BATCH_KEYS)
    if batch:
        return batch
    slot = slot_text_of(booking)
    if slot:
        return "@" + re.sub(r"[\\s　]+", "", slot)
    return ""


def lockage_key_of(booking: dict[str, Any]) -> tuple[str, str]:
    """同一闸次的判定键：船闸 + 闸次号。闸次号缺失时按申请通过时间归并，
    不会把不同时段的船舶合并到同一批。"""
    return lock_name_of(booking), lockage_no_of(booking)


def batch_label_of(booking: dict[str, Any]) -> str:
    explicit = _first_text(booking, _BATCH_KEYS)
    if explicit:
        return explicit
    lock_name, lockage = lockage_key_of(booking)
    label = lockage.lstrip("@") if lockage else ""
    if lock_name and label:
        return f"{lock_name}-{label}"
    return lock_name or label


def booking_segment_of(booking: dict[str, Any]) -> str:
    segment = _first_text(booking, _BOOKING_SEGMENT_KEYS)
    if segment:
        return segment
    voyage = voyage_of(booking)
    if voyage:
        segment = _first_text(voyage, ("航段", "过闸航段", "所在航段"))
        if segment:
            return segment
        route_id = voyage.get("route_id")
        if route_id not in (None, ""):
            route = store.find("route", route_id)
            if route:
                start = _text(route.get("起点港"))
                end = _text(route.get("终点港"))
                if start and end:
                    return f"{start}-{end}"
    route_id = booking.get("route_id")
    if route_id not in (None, ""):
        route = store.find("route", route_id)
        if route:
            start = _text(route.get("起点港"))
            end = _text(route.get("终点港"))
            if start and end:
                return f"{start}-{end}"
    return ""


def booking_route_id(booking: dict[str, Any]) -> Any:
    voyage = voyage_of(booking)
    if voyage and voyage.get("route_id") not in (None, ""):
        return voyage.get("route_id")
    return booking.get("route_id")


# ── 侧风预警筛选 ──────────────────────────────────────────────────

def _is_crosswind(alert: dict[str, Any]) -> bool:
    alert_type = _text(alert.get("预警类型"))
    if any(token in alert_type for token in CROSSWIND_TYPES):
        return True
    for key in _LOOSE_LIMIT_KEYS:
        note = _text(alert.get(key))
        if any(token in note for token in CROSSWIND_TYPES):
            return True
    return False


def _parse_labeled_limit(raw: str, labels: tuple[str, ...]) -> int | None:
    """从“空载不超过 1 艘”“每批至多 1 艘空载船”等文本里取上限。"""
    for label in labels:
        patterns = (
            rf"{label}[^0-9]{{0,10}}(\d+)",
            rf"(\d+)\s*[艘只]\s*[以內内]?[下的]?[^\d]{0,8}{label}",
            rf"(\d+)\s*[艘只]\s*{label}",
            rf"{label}\s*[^\d\d]{0,6}(\d+)\s*[艘只]",
        )
        for pattern in patterns:
            match = re.search(pattern, raw)
            if match:
                return int(match.group(1))
    return None


def _alert_limits(alert: dict[str, Any]) -> dict[str, int]:
    explicit_empty = next(
        (as_int(alert[key]) for key in _EMPTY_LIMIT_KEYS if alert.get(key) not in (None, "")),
        None,
    )
    explicit_loaded = next(
        (as_int(alert[key]) for key in _LOADED_LIMIT_KEYS if alert.get(key) not in (None, "")),
        None,
    )

    texts = [_text(alert.get(key)) for key in _GENERIC_LIMIT_KEYS + _LOOSE_LIMIT_KEYS]
    for raw in texts:
        if not raw:
            continue
        if explicit_empty is None:
            explicit_empty = _parse_labeled_limit(raw, (EMPTY, "空船"))
        if explicit_loaded is None:
            explicit_loaded = _parse_labeled_limit(raw, (LOADED, "满载"))

    level_defaults = DEFAULT_LIMITS.get(_text(alert.get("预警等级")), {EMPTY: 1, LOADED: 3})
    return {
        EMPTY: level_defaults[EMPTY] if explicit_empty is None else explicit_empty,
        LOADED: level_defaults[LOADED] if explicit_loaded is None else explicit_loaded,
    }


def _alert_summary(alert: dict[str, Any]) -> dict[str, Any]:
    limits = _alert_limits(alert)
    return {
        "预警编号": alert.get("id"),
        "预警类型": _text(alert.get("预警类型")),
        "预警等级": _text(alert.get("预警等级")),
        "影响航段": _first_text(alert, _ALERT_SEGMENT_KEYS),
        "有效时段": _first_text(alert, _PERIOD_KEYS),
        "上限": dict(limits),
        "status": alert.get("status"),
        "route_id": alert.get("route_id"),
    }


def _alert_affects(alert: dict[str, Any], booking: dict[str, Any]) -> bool:
    if alert.get("status") != CONFIRMED or not _is_crosswind(alert):
        return False

    alert_segment = _first_text(alert, _ALERT_SEGMENT_KEYS)
    booking_segment = booking_segment_of(booking)
    alert_route = alert.get("route_id")
    booking_route = booking_route_id(booking)

    segment_ok = bool(alert_segment and booking_segment and segment_matches(alert_segment, booking_segment))
    route_ok = (
        alert_route not in (None, "") and booking_route not in (None, "")
        and alert_route == booking_route
    )
    # 航段文本与航线编号都必须是同一对象，避免仅凭“同一航段名”覆盖到别的航线。
    if alert_segment and booking_segment:
        if not segment_ok:
            return False
        if alert_route not in (None, "") and booking_route not in (None, "") and not route_ok:
            return False
    elif not route_ok:
        return False

    start, end = _period_bounds(_first_text(alert, _PERIOD_KEYS))
    if start and end:
        slot = slot_time_of(booking)
        if slot is None or not (start <= slot <= end):
            return False
    return True


def applicable_alerts(booking: dict[str, Any]) -> list[dict[str, Any]]:
    """返回对该过闸申请生效的全部侧风预警（已确认 + 航段一致 + 时段覆盖）。"""
    matches: list[dict[str, Any]] = []
    for alert in store.rows("weather_alert"):
        if _alert_affects(alert, booking):
            matches.append({
                "alert": _alert_summary(alert),
                "rank": _LEVEL_RANK.get(_text(alert.get("预警等级")), 9),
                "limits": _alert_limits(alert),
            })
    matches.sort(key=lambda item: (item["rank"], item["alert"]["预警编号"] or 0))
    return matches


def applicable_alert(booking: dict[str, Any]) -> dict[str, Any] | None:
    """本次过闸适用的侧风预警；多条生效时合并成最严格的上限。"""
    matches = applicable_alerts(booking)
    if not matches:
        return None
    merged_limits = {
        state: min(item["limits"][state] for item in matches) for state in LOAD_STATES
    }
    summary = dict(matches[0]["alert"])
    summary["上限"] = merged_limits
    summary["来源预警"] = [item["alert"] for item in matches]
    return summary


def alert_scope(alert_id: int) -> dict[str, Any]:
    """查明某条预警的影响航段、有效时段与各船型上限。"""
    alert = store.find("weather_alert", alert_id)
    if alert is None:
        return {"found": False, "alert_id": alert_id, "message": f"预警 {alert_id} 不存在或已归档"}
    start, end = _period_bounds(_first_text(alert, _PERIOD_KEYS))
    return {
        "found": True,
        "alert_id": alert_id,
        "预警": _alert_summary(alert),
        "影响航段": _first_text(alert, _ALERT_SEGMENT_KEYS),
        "有效时段": _first_text(alert, _PERIOD_KEYS),
        "有效起": start.isoformat(sep=" ") if start else None,
        "有效止": end.isoformat(sep=" ") if end else None,
        "is_crosswind": _is_crosswind(alert),
        "is_active": alert.get("status") == CONFIRMED,
        "上限": _alert_limits(alert),
    }


# ── 同闸次统计 ────────────────────────────────────────────────────

def _active_rows() -> list[dict[str, Any]]:
    return [row for row in store.rows("lock_booking") if row.get("status") == CONFIRMED]


def same_lockage_rows(booking: dict[str, Any], *, exclude_id: Any = None) -> list[dict[str, Any]]:
    """只取同一船闸、同一闸次的已确认过闸申请，不跨到下一个时段。"""
    key = lockage_key_of(booking)
    return [
        row for row in _active_rows()
        if row.get("id") != exclude_id and lockage_key_of(row) == key
    ]


def lockage_snapshot(booking: dict[str, Any]) -> dict[str, Any]:
    """整个闸次（含本船）的同批占用与剩余位置，用于列表/详情展示。"""
    key = lockage_key_of(booking)
    rows = [row for row in _active_rows() if lockage_key_of(row) == key]
    alert = applicable_alert(booking)
    limits = alert["上限"] if alert else None
    counts = _counts(rows)
    remaining = _remaining(limits, counts)
    return {
        "船闸名称": key[0],
        "闸次": key[1],
        "批次号": batch_label_of(booking),
        "航段": booking_segment_of(booking),
        "上限": limits,
        "已确认": counts,
        "剩余位置": remaining,
        "预警": alert,
        "实际通过艘数": len(rows),
    }


def _counts(rows: Iterable[dict[str, Any]]) -> dict[str, int]:
    counts = {EMPTY: 0, LOADED: 0, UNKNOWN: 0}
    for row in rows:
        counts[load_state_of(row)] += 1
    return counts


def _remaining(limits: dict[str, int] | None, counts: dict[str, int]) -> dict[str, int | None]:
    if not limits:
        return {state: None for state in (EMPTY, LOADED, UNKNOWN)}
    return {
        EMPTY: limits[EMPTY] - counts[EMPTY],
        LOADED: limits[LOADED] - counts[LOADED],
        UNKNOWN: None,
    }


def _other_confirmed_same_vessel(booking: dict[str, Any]) -> dict[str, Any] | None:
    identity = vessel_identity(booking)
    if not identity:
        return None
    for row in _active_rows():
        if row.get("id") == booking.get("id"):
            continue
        if vessel_identity(row) == identity:
            return row
    return None


def _next_free_position(booking: dict[str, Any]) -> int:
    used = {
        position
        for row in same_lockage_rows(booking, exclude_id=booking.get("id"))
        for position in [as_int(row.get("闸次位置"))]
        if position is not None and position > 0
    }
    candidate = 1
    while candidate in used:
        candidate += 1
    return candidate


def _lockage_label(booking: dict[str, Any]) -> str:
    lock_name, lockage = lockage_key_of(booking)
    return f"{lock_name or '—'} 闸次 {lockage.lstrip('@') or '—'}"


# ── 单条校验 ──────────────────────────────────────────────────────

def check_booking(booking_id: int) -> dict[str, Any]:
    """对一条过闸申请执行侧风闸次校验，返回放行结论、同批占用与剩余位置。"""
    entry = store.find("lock_booking", booking_id)
    if entry is None:
        return {
            "found": False,
            "booking_id": booking_id,
            "allowed": False,
            "ok": False,
            "message": f"过闸申请 {booking_id} 不存在或已归档",
            "reasons": [f"过闸申请 {booking_id} 不存在"],
        }

    key = lockage_key_of(entry)
    segment = booking_segment_of(entry)
    slot = slot_text_of(entry)
    state = load_state_of(entry)
    alert = applicable_alert(entry)

    residents = same_lockage_rows(entry, exclude_id=entry.get("id"))
    counts = _counts(residents)
    prospective = dict(counts)
    prospective[state] = prospective.get(state, 0) + 1

    limits = alert["上限"] if alert else None
    # 剩余位置反映“本闸次已确认”的名额占用；本船申报后的名额单独放在 prospective。
    remaining = _remaining(limits, counts)
    prospective_remaining = _remaining(limits, prospective)
    reasons: list[str] = []
    conflicts: list[dict[str, Any]] = []

    if alert and limits and state in LOAD_STATES and prospective[state] > limits[state]:
        reasons.append(
            f"{_lockage_label(entry)} 的{state}船已达上限：本批已确认 {counts[state]} 艘，"
            f"本船申报后为 {prospective[state]} 艘，侧风预警上限 {limits[state]} 艘"
        )
        conflicts.append({
            "type": "船型超限",
            "载重状态": state,
            "已确认": counts[state],
            "申报后": prospective[state],
            "上限": limits[state],
            "超出": prospective[state] - limits[state],
        })

    other = _other_confirmed_same_vessel(entry)
    if other is not None:
        other_key = lockage_key_of(other)
        reasons.append(
            f"单船不得同时持有两个已确认闸次：本船已在{other_key[0] or '—'} "
            f"闸次 {other_key[1].lstrip('@') or '—'}（过闸申请 {other.get('id')}，"
            f"申请通过时间 {slot_text_of(other) or '—'}）确认"
        )
        conflicts.append({
            "type": "单船重复确认",
            "其他过闸申请": other.get("id"),
            "船闸名称": other_key[0],
            "闸次": other_key[1],
            "申请通过时间": slot_text_of(other),
        })

    position = _next_free_position(entry)
    allowed = not reasons

    if alert:
        head = (
            f"侧风闸次校验通过（{alert.get('影响航段') or segment or '—'}，"
            f"有效时段 {alert.get('有效时段') or '—'}；"
            f"空载上限 {limits[EMPTY]}、重载上限 {limits[LOADED]}）"
        )
    else:
        head = "侧风闸次校验通过（本航段/本时段无生效侧风预警）"
    message = f"{head}；{_lockage_label(entry)} 留位第 {position} 位" if allowed else (
        "侧风闸次校验未通过：" + "；".join(reasons)
    )

    return {
        "found": True,
        "booking_id": entry.get("id"),
        "allowed": allowed,
        "ok": allowed,
        "通过": allowed,
        "message": message,
        "reasons": reasons,
        "conflicts": conflicts,
        "alert": alert,
        "warning": alert,
        "预警": alert,
        "lockage": {
            "船闸名称": key[0],
            "闸次": key[1],
            "航段": segment,
            "申请通过时间": slot,
            "批次号": batch_label_of(entry),
        },
        "load_state": state,
        "载重状态": state,
        "limits": limits,
        "上限": limits,
        "occupancy": counts,
        "current": counts,
        "已确认": {EMPTY: counts[EMPTY], LOADED: counts[LOADED], UNKNOWN: counts[UNKNOWN],
                   "empty": counts[EMPTY], "loaded": counts[LOADED], "unknown": counts[UNKNOWN]},
        "prospective": prospective,
        "remaining": remaining,
        "剩余位置": remaining,
        "prospective_remaining": prospective_remaining,
        "申报后剩余位置": prospective_remaining,
        "position": position,
        "留位序号": position,
        "vessel_name": vessel_name_of(entry),
        "船名": vessel_name_of(entry),
        "batch_no": batch_label_of(entry),
    }


def validate_confirmation(entry: dict[str, Any]) -> dict[str, Any]:
    return check_booking(int(entry.get("id")))


# ── 过闸防风批次单 ──────────────────────────────────────────────

def _booking_sort_key(booking: dict[str, Any]) -> tuple[datetime, int]:
    return (slot_time_of(booking) or datetime.max, int(booking.get("id") or 0))


def _assign_positions(rows: list[dict[str, Any]]) -> dict[Any, int]:
    """已留位置优先保留；未留位的取最小可用空位，避免重复占位。"""
    positions: dict[Any, int] = {}
    used: set[int] = set()
    pending: list[dict[str, Any]] = []
    for row in rows:
        stored = as_int(row.get("闸次位置"))
        if stored is not None and stored > 0:
            positions[row.get("id")] = stored
            used.add(stored)
        else:
            pending.append(row)
    candidate = 1
    for row in pending:
        while candidate in used:
            candidate += 1
        positions[row.get("id")] = candidate
        used.add(candidate)
        candidate += 1
    return positions


def _sheet_alert(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    merged: dict[str, int] | None = None
    sources: list[dict[str, Any]] = []
    for row in rows:
        for item in applicable_alerts(row):
            limits = item["limits"]
            merged = dict(limits) if merged is None else {
                state: min(merged[state], limits[state]) for state in LOAD_STATES
            }
            sources.append(item["alert"])
    if not sources or merged is None:
        return None
    strictest = min(
        sources,
        key=lambda item: (
            _LEVEL_RANK.get(item.get("预警等级"), 9),
            item["上限"][EMPTY],
            item["上限"][LOADED],
        ),
    )
    summary = dict(strictest)
    summary["上限"] = merged
    summary["来源预警"] = sources
    return summary


def _sheet_vessels(rows: list[dict[str, Any]], positions: dict[Any, int]) -> list[dict[str, Any]]:
    vessels = []
    for row in sorted(rows, key=_booking_sort_key):
        state = load_state_of(row)
        vessels.append({
            "booking_id": row.get("id"),
            "过闸申请": row.get("id"),
            "船名": vessel_name_of(row),
            "载重状态": state,
            "载重类别": state,
            "船型": state,
            "留位序号": positions.get(row.get("id")),
            "闸次位置": positions.get(row.get("id")),
            "申请通过时间": slot_text_of(row),
            "排队序号": row.get("排队序号"),
            "status": row.get("status"),
        })
    return vessels


def build_sheet_for_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """把同一闸次的已确认过闸申请整理成一张“过闸防风批次单”。"""
    ordered = sorted(rows, key=_booking_sort_key)
    representative = ordered[0]
    key = lockage_key_of(representative)
    alert = _sheet_alert(ordered)
    limits = alert["上限"] if alert else None
    counts = _counts(ordered)
    remaining = _remaining(limits, counts)
    positions = _assign_positions(ordered)
    vessels = _sheet_vessels(ordered, positions)

    conflicts: list[dict[str, Any]] = []
    for state in LOAD_STATES:
        if limits and counts[state] > limits[state]:
            conflicts.append({
                "type": "船型超限",
                "载重状态": state,
                "实际通过": counts[state],
                "上限": limits[state],
                "超出": counts[state] - limits[state],
                "说明": f"{state}实际通过 {counts[state]} 艘，超过本批上限 {limits[state]} 艘",
            })
    seen: dict[tuple[str, Any], int] = {}
    for row in ordered:
        identity = vessel_identity(row)
        if not identity:
            continue
        if identity in seen:
            conflicts.append({
                "type": "单船重复确认",
                "船名": vessel_name_of(row),
                "相关过闸申请": [seen[identity], row.get("id")],
                "说明": f"船舶 {vessel_name_of(row)} 在同一批次持有多个已确认闸次",
            })
        else:
            seen[identity] = int(row.get("id") or 0)

    compliant = not conflicts
    type_stats = {
        state: {
            "上限": limits[state] if limits else None,
            "实际通过": counts[state],
            "剩余位置": remaining[state],
        }
        for state in (EMPTY, LOADED)
    }
    type_stats[UNKNOWN] = {"上限": None, "实际通过": counts[UNKNOWN], "剩余位置": None}

    return {
        "单据类型": "过闸防风批次单",
        "批次号": batch_label_of(representative),
        "船闸名称": key[0],
        "闸次": key[1],
        "航段": booking_segment_of(representative),
        "申请通过时间": slot_text_of(representative),
        "时间范围": {
            "起": slot_text_of(ordered[0]),
            "止": slot_text_of(ordered[-1]),
        },
        "预警": alert,
        "预警航段": alert.get("影响航段") if alert else "",
        "有效时段": alert.get("有效时段") if alert else "",
        "限额": limits,
        "上限": limits,
        "船型统计": type_stats,
        "实际通过": {
            EMPTY: counts[EMPTY],
            LOADED: counts[LOADED],
            UNKNOWN: counts[UNKNOWN],
            "empty": counts[EMPTY],
            "loaded": counts[LOADED],
            "unknown": counts[UNKNOWN],
        },
        "剩余位置": {
            EMPTY: remaining[EMPTY],
            LOADED: remaining[LOADED],
            UNKNOWN: remaining[UNKNOWN],
            "empty": remaining[EMPTY],
            "loaded": remaining[LOADED],
            "unknown": remaining[UNKNOWN],
        },
        "合规": compliant,
        "冲突": conflicts,
        "船舶": vessels,
        "实际通过艘数": len(ordered),
        # 英文别名，便于外部系统/前端读取
        "batch_no": batch_label_of(representative),
        "lock_name": key[0],
        "lockage": key[1],
        "segment": booking_segment_of(representative),
        "limits": limits,
        "occupied": {
            EMPTY: counts[EMPTY], LOADED: counts[LOADED], UNKNOWN: counts[UNKNOWN],
            "empty": counts[EMPTY], "loaded": counts[LOADED], "unknown": counts[UNKNOWN],
        },
        "remaining": {
            EMPTY: remaining[EMPTY], LOADED: remaining[LOADED], UNKNOWN: remaining[UNKNOWN],
            "empty": remaining[EMPTY], "loaded": remaining[LOADED], "unknown": remaining[UNKNOWN],
        },
        "compliant": compliant,
        "conflicts": conflicts,
        "vessels": vessels,
        "vessel_count": len(ordered),
    }


def build_wind_batches(
    *,
    lock_name: str | None = None,
    lockage: str | None = None,
    segment: str | None = None,
    booking_id: int | None = None,
    date: str | None = None,
) -> dict[str, Any]:
    """出具过闸防风批次单：按船闸 + 闸次分组，只统计已确认船舶。"""
    active = _active_rows()
    if booking_id is not None:
        target = store.find("lock_booking", booking_id)
        if target is None:
            return {
                "sheets": [], "batches": [], "items": [], "total": 0,
                "message": f"过闸申请 {booking_id} 不存在或已归档",
            }
        active = [row for row in active if lockage_key_of(row) == lockage_key_of(target)]

    target_date = _to_datetime(date).date() if date and _to_datetime(date) else None

    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in active:
        key = lockage_key_of(row)
        if lock_name and not (segment_matches(lock_name, key[0]) or lock_name == key[0]):
            continue
        if lockage and key[1] != lockage:
            continue
        if segment and not segment_matches(segment, booking_segment_of(row)):
            continue
        if target_date is not None:
            slot = slot_time_of(row)
            if slot is None or slot.date() != target_date:
                continue
        groups.setdefault(key, []).append(row)

    sheets = [build_sheet_for_rows(rows) for rows in groups.values()]
    sheets.sort(key=lambda item: (str(item.get("船闸名称")), str(item.get("闸次"))))
    conflicting = [sheet for sheet in sheets if not sheet["合规"]]
    return {
        "单据类型": "过闸防风批次单汇总",
        "sheets": sheets,
        "batches": sheets,
        "items": sheets,
        "total": len(sheets),
        "summary": {
            "批次数": len(sheets),
            "冲突批次数": len(conflicting),
            "船舶艘数": sum(int(sheet["实际通过艘数"]) for sheet in sheets),
            "合规": not conflicting,
        },
        "conflicts": conflicting,
        "rule": "侧风期间按船型（空载/重载）与同一闸次核定通过上限",
    }
