from __future__ import annotations
from fastapi import APIRouter
from app.db import db, snapshot
from app.services.decommission import decommission

router = APIRouter(tags=["板卡"])


@router.get("/板卡")
def list_boards():
    with db() as conn:
        rows = conn.execute(
            """
            SELECT id, name, active_slot, watchdog_sec, registry_state, decommissioned_at
              FROM boards
             ORDER BY id
            """
        ).fetchall()
        return [dict(r) for r in rows]


@router.post("/板卡/{board_id}/撤册")
def decommission_board(board_id: int):
    """撤册：与在途写闪收口同事务（口径见 app/db.py 顶注）。"""
    return decommission(board_id)


@router.get("/撤册缺口桶")
def list_gaps():
    with snapshot() as conn:
        rows = conn.execute(
            """
            SELECT id, board_id, board_name, forced_order_ids, receipt, at
              FROM decommission_gaps
             ORDER BY id
            """
        ).fetchall()
        return [dict(r) for r in rows]
