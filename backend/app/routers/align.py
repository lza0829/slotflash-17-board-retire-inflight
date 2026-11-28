from __future__ import annotations
from fastapi import APIRouter
from app.db import snapshot

router = APIRouter(tags=["校验屏"])


@router.get("/校验")
def align_snapshot():
    # 单事务一致性快照：板是否在册、单是否仍算、缺口桶、写闪流水同屏可对读/重放。
    with snapshot() as conn:
        slots = conn.execute(
            """
            SELECT s.board_id, b.name AS board_name, b.registry_state, s.slot_key,
                   s.role, s.write_state, s.boot_color, b.active_slot
            FROM slots s JOIN boards b ON b.id=s.board_id
            ORDER BY s.board_id, s.slot_key
            """
        ).fetchall()
        boots = conn.execute(
            "SELECT board_id, color, fail_streak, pending_slot FROM boot_chain"
        ).fetchall()
        orders = conn.execute(
            """
            SELECT id, board_id, target_slot, status, close_kind, closed_at
              FROM flash_orders ORDER BY id DESC LIMIT 20
            """
        ).fetchall()
        gaps = conn.execute(
            """
            SELECT board_id, board_name, forced_order_ids, at
              FROM decommission_gaps ORDER BY id
            """
        ).fetchall()
        policy = conn.execute("SELECT mode, hold_sec FROM rollback_policy WHERE id=1").fetchone()
        return {
            "闪槽投影": [dict(r) for r in slots],
            "启动链投影": [dict(r) for r in boots],
            "写闪近单": [dict(r) for r in orders],
            "撤册缺口桶": [dict(r) for r in gaps],
            "回退拨": dict(policy) if policy else {},
        }
