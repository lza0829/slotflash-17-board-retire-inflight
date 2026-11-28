from __future__ import annotations
import json
import sqlite3
from pathlib import Path

import pytest

from app.config import DB_PATH
from app.db import connect


def _row(sql: str, params=()):
    conn = connect()
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


def _all(sql: str, params=()):
    conn = connect()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _board(board_id=1):
    return _row("SELECT * FROM boards WHERE id=?", (board_id,))


def _orders(board_id=1):
    return _all("SELECT * FROM flash_orders WHERE board_id=? ORDER BY id", (board_id,))


def _slot(board_id, key):
    return _row("SELECT * FROM slots WHERE board_id=? AND slot_key=?", (board_id, key))


def _gaps(board_id=1):
    return _all("SELECT * FROM decommission_gaps WHERE board_id=?", (board_id,))


# --------------------------------------------------------------------------- 1
def test_inflight_flash_does_not_block_but_is_force_closed(client):
    """选定臂：有在途写闪不拒撤；撤册强制收口，可核且不装成自然完好。"""
    o = client.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 1}).json()
    assert o["status"] == "写闪中"

    r = client.post("/api/板卡/1/撤册")
    assert r.status_code == 200, r.text
    receipt = r.json()

    assert receipt["board_id"] == 1
    assert receipt["forced_closed_order_ids"] == [o["id"]]
    assert receipt["registry_state"] == "已撤册"

    assert _board(1)["registry_state"] == "已撤册"
    od = _order(o["id"])
    assert od["status"] == "强制收口"
    assert od["close_kind"] == "强制"
    assert od["closed_at"]
    assert od["status"] != "已完成"  # 不得装成自然完好
    # 槽写态是「已中止」，不是「完好」
    assert _slot(1, "B")["write_state"] == "已中止"
    # 缺口桶恰一行，回执内嵌单号
    gaps = _gaps(1)
    assert len(gaps) == 1
    assert json.loads(gaps[0]["forced_order_ids"]) == [o["id"]]
    assert json.loads(gaps[0]["receipt"])["forced_closed_order_ids"] == [o["id"]]


def _order(oid: int):
    return _row("SELECT * FROM flash_orders WHERE id=?", (oid,))


# --------------------------------------------------------------------------- 2
def test_receipt_honest_no_natural_completion(client):
    """写闪流水不得装成自然完好：强制收口事件存在，且无「已完成」伪装。"""
    o = client.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 1}).json()
    client.post("/api/板卡/1/撤册")
    forced_events = _all("SELECT * FROM events WHERE kind='强制收口'")
    assert any(f"order-{o['id']}" == e["ref"] for e in forced_events)
    done_events = _all("SELECT * FROM events WHERE kind='写闪收口'")
    assert all(f"order-{o['id']}" != e["ref"] for e in done_events)


# --------------------------------------------------------------------------- 3
def test_decommission_without_inflight(client):
    receipt = client.post("/api/板卡/2/撤册").json()
    assert receipt["forced_closed_order_ids"] == []
    assert _board(2)["registry_state"] == "已撤册"
    assert len(_gaps(2)) == 1


# --------------------------------------------------------------------------- 4
def test_idempotent_no_double_account(client):
    """重复撤册返回已存回执，缺口桶不双账。"""
    o = client.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 1}).json()
    first = client.post("/api/板卡/1/撤册").json()
    second = client.post("/api/板卡/1/撤册").json()
    assert first == second
    assert len(_gaps(1)) == 1


# --------------------------------------------------------------------------- 5
def test_ghost_board_rollback_on_forced_close_failure(client, monkeypatch):
    """半截幽灵板回滚：强制收口中途失败，整笔回滚——板仍在册、无缺口、单仍在途。"""
    o = client.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 1}).json()

    from app.services import decommission as svc

    real = svc._force_close_order

    def boom(conn, order, ts):
        # 先真写一刀，再炸，验证整笔能回滚干净。
        real(conn, order, ts)
        raise svc.DecommissionError("模拟强制收口中途失败")

    monkeypatch.setattr(svc, "_force_close_order", boom)

    r = client.post("/api/板卡/1/撤册")
    assert r.status_code == 409, r.text

    assert _board(1)["registry_state"] == "在册"
    assert _gaps(1) == []
    od = _order(o["id"])
    assert od["status"] == "写闪中"
    assert od["close_kind"] is None
    assert _slot(1, "B")["write_state"] == "写闪中"


# --------------------------------------------------------------------------- 6
def test_concurrent_decommission_and_open_flash(client):
    """并发撤与开写闪：撤册后开写闪必须被拒（串行化在 BEGIN IMMEDIATE）。"""
    client.post("/api/板卡/1/撤册")
    r = client.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 1})
    assert r.status_code == 409
    # 未撤的板照常可开
    ok = client.post("/api/写闪单", json={"board_id": 2, "target_slot": "A", "firmware_id": 1})
    assert ok.status_code == 200


def test_concurrent_open_flash_refused_after_decommission(client):
    """并发撤与开写闪：撤册后开写闪必须被拒。"""
    client.post("/api/板卡/1/撤册")
    r = client.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 1})
    assert r.status_code == 409
    # 未撤的板照常可开
    ok = client.post("/api/写闪单", json={"board_id": 2, "target_slot": "A", "firmware_id": 1})
    assert ok.status_code == 200


def test_decommission_holds_write_lock(client, monkeypatch):
    """撤册事务全程持写锁：另一连接此间开写闪取不到写锁，无法插队。

    证明「撤册与开写闪」串行化在 BEGIN IMMEDIATE 上，杜绝撤完又开写的幽灵在途。
    """
    client.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 1})

    from app.services import decommission as svc

    captured = {}

    def probe(conn, order, ts):
        # 此刻撤册事务已持写锁。用一条全新连接试取写锁，应报 database is locked。
        other = sqlite3.connect(str(DB_PATH), isolation_level=None, timeout=0.2)
        try:
            other.execute("BEGIN IMMEDIATE")
            captured["locked"] = False
            other.execute("ROLLBACK")
        except sqlite3.OperationalError as e:
            captured["locked"] = "locked" in str(e).lower()
        finally:
            other.close()

    original = svc._force_close_order

    def wrapper(conn, order, ts):
        probe(conn, order, ts)
        return original(conn, order, ts)

    monkeypatch.setattr(svc, "_force_close_order", wrapper)
    r = client.post("/api/板卡/1/撤册")
    assert r.status_code == 200, r.text
    assert captured.get("locked") is True


# --------------------------------------------------------------------------- 7
def test_forced_closure_failure_keeps_board_registered_then_retry(client, monkeypatch):
    """强制收口失败后板回册；修复后重试撤册可成。"""
    o = client.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 1}).json()
    from app.services import decommission as svc

    real = svc._force_close_order

    def boom(conn, order, ts):
        raise svc.DecommissionError("模拟失败")

    monkeypatch.setattr(svc, "_force_close_order", boom)
    assert client.post("/api/板卡/1/撤册").status_code == 409
    assert _board(1)["registry_state"] == "在册"

    monkeypatch.setattr(svc, "_force_close_order", real)
    r = client.post("/api/板卡/1/撤册")
    assert r.status_code == 200
    assert _board(1)["registry_state"] == "已撤册"
    assert _order(o["id"])["status"] == "强制收口"


# --------------------------------------------------------------------------- 8
def test_decommissioned_board_reads_reflect_state(client):
    """读侧：板是否在册、单是否仍算，可重放对读。"""
    o = client.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 1}).json()
    client.post("/api/板卡/1/撤册")

    boards = {b["id"]: b for b in client.get("/api/板卡").json()}
    assert boards[1]["registry_state"] == "已撤册"
    assert boards[1]["decommissioned_at"]

    slots = [s for s in client.get("/api/闪槽").json() if s["board_id"] == 1]
    assert all(s["registry_state"] == "已撤册" for s in slots)

    align = client.get("/api/校验").json()
    assert "撤册缺口桶" in align
    gap = [g for g in align["撤册缺口桶"] if g["board_id"] == 1][0]
    assert json.loads(gap["forced_order_ids"]) == [o["id"]]
    od = [x for x in align["写闪近单"] if x["id"] == o["id"]][0]
    assert od["status"] == "强制收口"
    assert od["close_kind"] == "强制"


# --------------------------------------------------------------------------- 9
def test_gap_bucket_and_board_list_single_account(client):
    """板卡列表与撤册缺口桶对照流水后不得双账。"""
    o = client.post("/api/写闪单", json={"board_id": 1, "target_slot": "B", "firmware_id": 1}).json()
    client.post("/api/板卡/1/撤册")
    client.post("/api/板卡/1/撤册")  # 重复

    gaps = client.get("/api/撤册缺口桶").json()
    assert sum(1 for g in gaps if g["board_id"] == 1) == 1
    # 缺口桶声明的强制单 = 流水里该板「强制收口」的单，一一对应
    forced = _all(
        "SELECT id FROM flash_orders WHERE board_id=1 AND status='强制收口'"
    )
    assert [f["id"] for f in forced] == json.loads(gaps[0]["forced_order_ids"])


# --------------------------------------------------------------------------- 10
def test_switch_slot_refused_when_decommissioned(client):
    client.post("/api/板卡/1/撤册")
    r = client.post("/api/启动链/切槽", json={"board_id": 1, "target_slot": "B"})
    assert r.status_code == 409


def test_missing_board(client):
    r = client.post("/api/板卡/999/撤册")
    assert r.status_code == 409
    assert _gaps(999) == []


# --------------------------------------------------------------------------- 11
def test_legacy_order_without_slot_projection(client):
    """历史/异常库：在途单的槽行缺失时，只在订单层强制收口并留事件，不伪造、不死锁。"""
    conn = connect()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO flash_orders(board_id, target_slot, firmware_id, status, created_at) "
        "VALUES (2,'A',1,'写闪中','t0')"
    )
    oid = conn.execute("SELECT MAX(id) AS m FROM flash_orders").fetchone()["m"]
    # 人为删掉该板的 A 槽投影，制造「有单无槽」
    conn.execute("DELETE FROM slots WHERE board_id=2 AND slot_key='A'")
    conn.execute("COMMIT")
    conn.close()

    r = client.post("/api/板卡/2/撤册")
    assert r.status_code == 200, r.text
    od = _order(oid)
    assert od["status"] == "强制收口"
    assert od["close_kind"] == "强制"
    # 事件明确记「无行可投影」，不装自然完好
    evs = [e for e in _all("SELECT * FROM events WHERE kind='强制收口'") if e["ref"] == f"order-{oid}"]
    assert any("无行可投影" in e["detail"] for e in evs)
    assert _board(2)["registry_state"] == "已撤册"
    assert len(_gaps(2)) == 1

