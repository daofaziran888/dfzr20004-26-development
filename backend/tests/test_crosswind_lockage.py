"""侧风闸次校验与过闸防风批次单测试。

覆盖：
1. 同一闸次只统计本闸次，不把下一时段/其他闸次算进来；
2. 预警航段 + 有效时间才能生效，其他航段预警不影响本批；
3. 新限额下既有批次（2 空载 + 1 重载）出现船型冲突，批次单给出实际通过与剩余位置；
4. 撤回一艘只释放它在原闸次的位置，随后再申报按释放后的名额判断；
5. 单船不得同时持有两个已确认闸次；
6. 预警航段与有效时间可查明。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import crosswind

client = TestClient(app)

LOCK_NAME = "侧风校验船闸"
SEGMENT = "西陵-荆州段"


def _create(module: str, fields: dict) -> int:
    resp = client.post(f"/api/{module}", json={"values": fields})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"], data.get("message")
    return data["entry"]["id"]


def _action(module: str, entry_id: int, action: str) -> dict:
    resp = client.post(f"/api/{module}/{entry_id}/actions", json={"action": action})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _check(booking_id: int) -> dict:
    resp = client.get(f"/api/wind/lock/{booking_id}/check")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _sheet(booking_id: int) -> dict:
    resp = client.get(f"/api/wind/lock/{booking_id}/batch")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _booking(*, state: str, slot: str, lockage: str, segment: str = SEGMENT,
             lock_name: str = LOCK_NAME, vessel_name: str, vessel_id: int | None = None,
             voyage_id: int | None = None) -> int:
    if vessel_id is None:
        vessel_id = _create("vessel", {
            "船名": vessel_name, "船舶类型": "散货船", "载重吨位": "3000吨"})
    if voyage_id is None:
        voyage_id = _create("voyage", {
            "航次编号": f"V-{vessel_name}", "计划开航": slot, "预计到达": slot,
            "vessel_id": vessel_id, "route_id": 1})
    return _create("lock_booking", {
        "船闸名称": lock_name,
        "申请通过时间": slot,
        "航段": segment,
        "闸次": lockage,
        "载重状态": state,
        "voyage_id": voyage_id,
        "vessel_id": vessel_id,
    })


def _publish_crosswind(*, segment: str, level: str, period: str,
                       note: str = "", empty_limit: int | None = None) -> int:
    values = {
        "预警类型": "侧风", "影响航段": segment, "预警等级": level,
        "有效时段": period, "route_id": 1,
    }
    if note:
        values["备注说明"] = note
    if empty_limit is not None:
        values["空载上限"] = empty_limit
    alert_id = _create("weather_alert", values)
    result = _action("weather_alert", alert_id, "发布预警")
    assert result["ok"], result
    return alert_id


def test_batch_counts_only_same_lockage_not_next_slot():
    """同一闸次只统计本闸次船舶；下一时段/其他闸次不进入本批核定。"""
    # 本闸次：1 空载 + 1 重载（无预警）
    b1 = _booking(state="空载", slot="2026-12-05 08:00", lockage="LC-A", vessel_name="闸次船A")
    b2 = _booking(state="重载", slot="2026-12-05 08:00", lockage="LC-A", vessel_name="闸次船B")
    assert _action("lock_booking", b1, "申报过闸")["ok"]
    assert _action("lock_booking", b2, "申报过闸")["ok"]

    # 同一船闸的下一个闸次/时段：再加 2 艘空载
    b3 = _booking(state="空载", slot="2026-12-05 12:00", lockage="LC-B", vessel_name="闸次船C")
    b4 = _booking(state="空载", slot="2026-12-05 12:00", lockage="LC-B", vessel_name="闸次船D")
    assert _action("lock_booking", b3, "申报过闸")["ok"]
    assert _action("lock_booking", b4, "申报过闸")["ok"]

    wait_id = _publish_crosswind(
        segment=SEGMENT, level="橙色", period="2026-12-05至2026-12-06",
        note="每批至多 1 艘空载船")

    sheet_a = _sheet(b1)
    sheet_b = _sheet(b3)
    assert sheet_a["闸次"] == "LC-A"
    assert sheet_a["实际通过"]["空载"] == 1
    assert sheet_a["实际通过"]["重载"] == 1
    assert sheet_a["合规"] is True
    # LC-A 没有多算 LC-B 的船舶
    assert sheet_a["实际通过艘数"] == 2

    assert sheet_b["闸次"] == "LC-B"
    assert sheet_b["实际通过"]["空载"] == 2
    assert sheet_b["冲突"], "新预警下 LC-B 的两艘空载船应构成冲突"
    assert any(item["type"] == "船型超限" and item["载重状态"] == "空载"
               for item in sheet_b["冲突"])

    # 新申报空载船进入 LC-A 时，只与 LC-A 的 1 艘空载比较
    new_empty_a = _booking(state="空载", slot="2026-12-05 16:00", lockage="LC-A",
                           vessel_name="闸次船E")
    check = _check(new_empty_a)
    assert check["allowed"] is False, "LC-A 已有 1 艘空载，上限 1，再申报应被拦截"
    assert check["occupancy"]["空载"] == 1, "只应统计 LC-A 本闸次，不应把 LC-B 的算进来"
    assert check["limits"] == {"空载": 1, "重载": 2}
    # 同一船闸另一个闸次 LC-B 的空载数确实更多，但未被计入
    # b3 自身不计入已确认占用；同闸次另一艘空载船 b4 才计入
    assert _check(b3)["occupancy"]["空载"] == 1

    # 新申报重载船进入 LC-A：重载 1/2，第二艘可过、第三艘拦截
    loaded_a = _booking(state="重载", slot="2026-12-05 16:00", lockage="LC-A",
                        vessel_name="闸次船F")
    assert _check(loaded_a)["allowed"] is True
    assert _action("lock_booking", loaded_a, "申报过闸")["ok"]
    loaded_b = _booking(state="重载", slot="2026-12-05 16:00", lockage="LC-A",
                        vessel_name="闸次船G")
    assert _check(loaded_b)["allowed"] is False
    assert "重载船已达上限" in _check(loaded_b)["message"]

    # 清理，避免影响后续用例


def test_alert_segment_and_period_scope():
    """预警必须航段一致且时段覆盖；其他航段的预警不影响本批。"""
    other_segment_alert = _publish_crosswind(
        segment="其他航段-乙", level="红色", period="2026-12-08至2026-12-09",
        empty_limit=0)
    late_alert = _publish_crosswind(
        segment=SEGMENT, level="红色", period="2027-01-10至2027-01-11",
        empty_limit=0)

    booking = _booking(state="空载", slot="2026-12-08 09:00", lockage="LC-C",
                       vessel_name="航段船甲")
    check = _check(booking)
    assert check["alert"] is None, "其他航段/其他时段的预警不应作用于本批"
    assert check["allowed"] is True

    in_scope = _publish_crosswind(
        segment=SEGMENT, level="橙色", period="2026-12-08 06:00至2026-12-08 18:00",
        empty_limit=1)
    check = _check(booking)
    assert check["alert"] is not None
    assert check["alert"]["预警编号"] == in_scope
    assert check["alert"]["影响航段"] == SEGMENT
    assert check["alert"]["有效时段"] == "2026-12-08 06:00至2026-12-08 18:00"

    # 时段外（晚于 18:00）的申请不命中
    outside = _booking(state="空载", slot="2026-12-08 20:00", lockage="LC-C",
                       vessel_name="航段船乙")
    assert _check(outside)["alert"] is None

    # 预警航段与有效时间可单独查明
    scope = client.get(f"/api/wind/alert/{in_scope}/scope").json()
    assert scope["found"] is True
    assert scope["影响航段"] == SEGMENT
    assert scope["有效起"].startswith("2026-12-08 06:00")
    assert scope["有效止"].startswith("2026-12-08 18:00")
    assert scope["is_active"] is True
    assert scope["is_crosswind"] is True
    assert scope["上限"] == {"空载": 1, "重载": 2}

    # 草稿预警不生效
    draft = _create("weather_alert", {
        "预警类型": "侧风", "影响航段": SEGMENT, "预警等级": "红色",
        "有效时段": "2026-12-08 06:00至2026-12-08 18:00", "空载上限": 0, "route_id": 1,
    })
    draft_booking = _booking(state="空载", slot="2026-12-08 09:00", lockage="LC-D",
                             vessel_name="航段船丙")
    assert _check(draft_booking)["alert"] is not None
    draft_scope = client.get(f"/api/wind/alert/{draft}/scope").json()
    assert draft_scope["is_active"] is False


def test_batch_conflict_then_withdraw_reexamine():
    """2 空载 + 1 重载先行受理；新预警空载上限 1；撤一艘后核对通过与剩余位置。"""
    empty_one = _booking(state="空载", slot="2026-12-12 07:00", lockage="LC-W01",
                         vessel_name="批船1号")
    empty_two = _booking(state="空载", slot="2026-12-12 07:00", lockage="LC-W01",
                         vessel_name="批船2号")
    loaded_one = _booking(state="重载", slot="2026-12-12 07:00", lockage="LC-W01",
                          vessel_name="批船3号")
    for booking in (empty_one, empty_two, loaded_one):
        result = _action("lock_booking", booking, "申报过闸")
        assert result["ok"], result

    alert = _publish_crosswind(
        segment=SEGMENT, level="橙色", period="2026-12-12至2026-12-13",
        note="每批至多 1 艘空载船")
    assert alert

    sheet_before = _sheet(loaded_one)
    assert sheet_before["实际通过"]["空载"] == 2
    assert sheet_before["实际通过"]["重载"] == 1
    assert sheet_before["上限"] == {"空载": 1, "重载": 2}
    assert sheet_before["剩余位置"]["空载"] == -1
    assert sheet_before["剩余位置"]["重载"] == 1
    assert sheet_before["合规"] is False
    conflict = sheet_before["冲突"][0]
    assert conflict["type"] == "船型超限"
    assert conflict["载重状态"] == "空载"
    assert conflict["实际通过"] == 2
    assert conflict["上限"] == 1

    # 撤回一艘空载船：只释放它在 LC-W01 的第 2 位
    withdraw = _action("lock_booking", empty_two, "撤回记录")
    assert withdraw["entry"]["status"] == "已撤回"
    assert withdraw["entry"]["闸次位置"] is None
    assert "第 2 位" in withdraw["message"]

    sheet_after = _sheet(empty_one)
    assert sheet_after["实际通过"]["空载"] == 1
    assert sheet_after["实际通过"]["重载"] == 1
    assert sheet_after["剩余位置"]["空载"] == 0
    assert sheet_after["剩余位置"]["重载"] == 1
    assert sheet_after["合规"] is True
    assert sheet_after["实际通过艘数"] == 2
    # 其他闸次不受影响
    assert _check(empty_two)["occupancy"]["空载"] == 1
    # 被撤回的船不再占位，空出的第 2 位可被新申报占用
    assert sheet_after["船舶"] == [
        {"booking_id": empty_one, "过闸申请": empty_one, "船名": "批船1号",
         "载重状态": "空载", "载重类别": "空载", "船型": "空载",
         "留位序号": 1, "闸次位置": 1, "申请通过时间": "2026-12-12 07:00",
         "排队序号": None, "status": "已确认"},
        {"booking_id": loaded_one, "过闸申请": loaded_one, "船名": "批船3号",
         "载重状态": "重载", "载重类别": "重载", "船型": "重载",
         "留位序号": 3, "闸次位置": 3, "申请通过时间": "2026-12-12 07:00",
         "排队序号": None, "status": "已确认"},
    ]

    # 撤回后再申报一艘空载船：本批空载仍为 1/1，应拦截
    retry_empty = _booking(state="空载", slot="2026-12-12 09:00", lockage="LC-W01",
                           vessel_name="批船4号")
    retry_check = _check(retry_empty)
    assert retry_check["allowed"] is False
    assert retry_check["remaining"]["空载"] == 0
    assert retry_check["prospective_remaining"]["空载"] == -1
    assert _action("lock_booking", retry_empty, "申报过闸")["ok"] is False

    # 再申报一艘重载船：重载 1/2，通过并占用空出的第 2 位
    retry_loaded = _booking(state="重载", slot="2026-12-12 09:00", lockage="LC-W01",
                            vessel_name="批船5号")
    retry_loaded_check = _check(retry_loaded)
    assert retry_loaded_check["allowed"] is True
    assert retry_loaded_check["position"] == 2
    assert retry_loaded_check["remaining"]["重载"] == 1  # 已确认重载 1/2，余 1
    assert retry_loaded_check["prospective_remaining"]["重载"] == 0
    result = _action("lock_booking", retry_loaded, "申报过闸")
    assert result["ok"], result

    final_sheet = _sheet(loaded_one)
    assert final_sheet["实际通过"]["空载"] == 1
    assert final_sheet["实际通过"]["重载"] == 2
    assert final_sheet["剩余位置"] == {
        "空载": 0, "重载": 0, "未知": None,
        "empty": 0, "loaded": 0, "unknown": None,
    }
    assert final_sheet["合规"] is True


def test_single_vessel_cannot_hold_two_confirmed_lockages():
    """单船不得同时持有两个已确认闸次；撤回后可再申报。"""
    vessel_id = _create("vessel", {"船名": "独船申报号", "船舶类型": "散货船", "载重吨位": "4000吨"})
    first = _booking(state="重载", slot="2026-12-20 08:00", lockage="LC-M1",
                     vessel_name="独船申报号", vessel_id=vessel_id)
    second = _booking(state="重载", slot="2026-12-20 15:00", lockage="LC-M2",
                      vessel_name="独船申报号", vessel_id=vessel_id)

    assert _action("lock_booking", first, "申报过闸")["ok"]
    check = _check(second)
    assert check["allowed"] is False
    assert any(item["type"] == "单船重复确认" for item in check["conflicts"])
    denied = _action("lock_booking", second, "申报过闸")
    assert denied["ok"] is False
    assert "单船不得同时持有两个已确认闸次" in denied["message"]

    # 别的船在同一时段正常申报
    other = _booking(state="重载", slot="2026-12-20 15:00", lockage="LC-M2",
                     vessel_name="他船申报号")
    assert _action("lock_booking", other, "申报过闸")["ok"]

    # 撤回第一艘后，它可重新申报到第二个闸次
    assert _action("lock_booking", first, "撤回记录")["entry"]["status"] == "已撤回"
    assert _check(second)["allowed"] is True
    assert _action("lock_booking", second, "申报过闸")["ok"]


def test_alert_wind_batch_sheet_lists_positions_and_remaining():
    """批次单给出同批船型、留位与剩余位置；只统计本闸次。"""
    b1 = _booking(state="空载", slot="2026-12-25 07:00", lockage="LC-S1", vessel_name="批次船甲")
    b2 = _booking(state="重载", slot="2026-12-25 07:00", lockage="LC-S1", vessel_name="批次船乙")
    b3 = _booking(state="空载", slot="2026-12-25 07:00", lockage="LC-S2", vessel_name="批次船丙")
    for booking in (b1, b2, b3):
        assert _action("lock_booking", booking, "申报过闸")["ok"]
    _publish_crosswind(segment=SEGMENT, level="黄色", period="2026-12-25至2026-12-26",
                       note="空载船每批至多 1 艘")

    summary = client.get("/api/wind/batches").json()
    sheets = {sheet["闸次"]: sheet for sheet in summary["sheets"]}
    assert sheets["LC-S1"]["船舶"][0]["留位序号"] == 1
    assert sheets["LC-S1"]["船舶"][0]["载重状态"] == "空载"
    assert sheets["LC-S1"]["船舶"][1]["留位序号"] == 2
    assert sheets["LC-S1"]["船型统计"]["空载"] == {"上限": 1, "实际通过": 1, "剩余位置": 0}
    assert sheets["LC-S1"]["船型统计"]["重载"] == {"上限": 3, "实际通过": 1, "剩余位置": 2}
    assert sheets["LC-S2"]["实际通过"]["空载"] == 1
    assert "船舶" in sheets["LC-S2"]
    # 只有已确认的过闸申请进入批次单
    draft = _booking(state="空载", slot="2026-12-25 07:00", lockage="LC-S1", vessel_name="批次船丁")
    assert draft not in [v["booking_id"] for v in sheets["LC-S1"]["船舶"]]
    assert _check(draft)["allowed"] is False  # 空载 1/1 已满


def test_crosswind_helpers_parse_period_and_limits():
    """工具函数：有效时段解析（仅结束日期按当天末年）与备注限额解析。"""
    start, end = crosswind._period_bounds("2026-11-02至2026-11-03")
    assert start is not None and end is not None
    assert (start.hour, start.minute) == (0, 0)
    assert (end.hour, end.minute, end.second) == (23, 59, 59)

    start, end = crosswind._period_bounds("2026-11-02 08:00~2026-11-02 20:00")
    assert (start.hour, start.minute) == (8, 0)
    assert (end.hour, end.minute) == (20, 0)

    limits = crosswind._alert_limits({"预警等级": "橙色", "备注说明": "每批至多 1 艘空载船"})
    assert limits == {"空载": 1, "重载": 2}
    assert crosswind.segment_matches("宜昌-荆州段", "宜昌-荆州") is True
    assert crosswind.segment_matches("宜昌-荆州段", "武汉-九江段") is False
