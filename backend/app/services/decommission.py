from __future__ import annotations
import json
import sqlite3
from app.db import (
    ORDER_FLASHING,
    ORDER_FORCED,
    REGISTRY_IN,
    REGISTRY_OUT,
    SLOT_FLASHING,
    SLOT_ABORTED,
    tx,
)
from app.services.common import now_iso


class DecommissionError(Exception):
    """撤册整笔失败：调用方据此把整笔事务回滚，板仍在册。"""


def _force_close_order(conn: sqlite3.Connection, order: sqlite3.Row, ts: str) -> None:
    """强制收口一张在途写闪单。

    可核、且不得装成自然完好：
      - 单据状态走「强制收口」而非「已完成」，close_kind 标记「强制」；
      - 槽行若在，目标槽写态落「已中止」，绝不落「完好」；
      - 落「强制收口」事件；槽行缺失时事件显式记「无行可投影」。
    订单状态 UPDATE 未命中即抛错，交由外层整笔回滚。
    """
    cur = conn.execute(
        """
        UPDATE flash_orders
           SET status = ?, close_kind = '强制', closed_at = ?, note = ?
         WHERE id = ? AND status = ?
        """,
        (
            ORDER_FORCED,
            ts,
            f"撤册强制收口（原在途写闪，未装成自然完好）",
            order["id"],
            ORDER_FLASHING,
        ),
    )
    if cur.rowcount != 1:
        raise DecommissionError(
            f"写闪单 {order['id']} 强制收口未命中在途行（可能已被并发收口）"
        )

    # 槽写态是指针投影。订单层的强制收口留痕已是审计账本；
    # 槽行存在则须同步中止（且必须仍是在途态，否则视为并发改动而整笔失败）；
    # 槽行缺失（仅见于历史/异常库）则跳过投影并留事件，不伪造也不死锁。
    slot_row = conn.execute(
        "SELECT write_state FROM slots WHERE board_id = ? AND slot_key = ?",
        (order["board_id"], order["target_slot"]),
    ).fetchone()
    if slot_row is None:
        conn.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            (
                "强制收口",
                f"order-{order['id']}",
                f"槽 {order['target_slot']} 无行可投影，仅在订单层强制收口",
                ts,
            ),
        )
    else:
        cur = conn.execute(
            """
            UPDATE slots
               SET write_state = ?
             WHERE board_id = ? AND slot_key = ?
               AND write_state = ?
            """,
            (SLOT_ABORTED, order["board_id"], order["target_slot"], SLOT_FLASHING),
        )
        if cur.rowcount != 1:
            raise DecommissionError(
                f"槽 {order['target_slot']} 强制收口未命中在途写态（可能已被并发改动）"
            )
    conn.execute(
        "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
        (
            "强制收口",
            f"order-{order['id']}",
            f"撤册强制收口 {order['target_slot']}，写闪流水记为强制收口",
            ts,
        ),
    )


def decommission(board_id: int) -> dict:
    """撤册一块板。

    在单一 BEGIN IMMEDIATE 事务内完成：
      1. 校验板在册（不在册→重复撤册→返回已存回执，不双账）；
      2. 找出该板全部「写闪中」在途单；
      3. 逐单强制收口（可核、不装自然完好）；
      4. 板置「已撤册」；
      5. 恰落一条撤册缺口桶记录，回执内嵌强制收口单号。

    任一步失败（含强制收口未命中）→ 抛错 → 整笔回滚：
    板仍在册、缺口桶无行、在途单仍「写闪中」。
    """
    with tx() as conn:
        board = conn.execute(
            "SELECT * FROM boards WHERE id = ?", (board_id,)
        ).fetchone()
        if not board:
            raise DecommissionError(f"板卡 {board_id} 不存在")
        if board["registry_state"] == REGISTRY_OUT:
            gap = conn.execute(
                "SELECT receipt FROM decommission_gaps WHERE board_id = ?",
                (board_id,),
            ).fetchone()
            if gap:
                # 重复撤册：原样返回已存回执，不重复落缺口桶。
                return json.loads(gap["receipt"])
            raise DecommissionError(
                f"板卡 {board_id} 已撤册但缺口桶缺失，拒绝静默补写"
            )

        ts = now_iso()
        inflight = conn.execute(
            """
            SELECT id, board_id, target_slot, firmware_id
              FROM flash_orders
             WHERE board_id = ? AND status = ?
             ORDER BY id
            """,
            (board_id, ORDER_FLASHING),
        ).fetchall()

        for order in inflight:
            _force_close_order(conn, order, ts)

        cur = conn.execute(
            "UPDATE boards SET registry_state = ?, decommissioned_at = ? WHERE id = ? AND registry_state = ?",
            (REGISTRY_OUT, ts, board_id, REGISTRY_IN),
        )
        if cur.rowcount != 1:
            raise DecommissionError(f"板卡 {board_id} 在册状态更新未命中")

        forced_ids = [o["id"] for o in inflight]
        receipt = {
            "board_id": board_id,
            "board_name": board["name"],
            "registry_state": REGISTRY_OUT,
            "decommissioned_at": ts,
            "forced_closed_order_ids": forced_ids,
            "forced_closed_count": len(forced_ids),
        }
        conn.execute(
            """
            INSERT INTO decommission_gaps(board_id, board_name, forced_order_ids, receipt, at)
            VALUES (?,?,?,?,?)
            """,
            (board_id, board["name"], json.dumps(forced_ids), json.dumps(receipt), ts),
        )
        conn.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            (
                "撤册",
                f"board-{board_id}",
                f"撤册 {board['name']}，强制收口在途写闪 {len(forced_ids)} 单",
                ts,
            ),
        )
        return receipt
