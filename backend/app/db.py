from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH

# ---------------------------------------------------------------------------
# 撤册口径（全局唯一，动工前已定臂，动作中不再询问）
#
#   选定：允许撤册并强制收口在途写闪。
#
#   - 有在途写闪不构成拒撤理由；撤册与在途写闪收口落在同一事务里。
#   - 强制收口必须可核，且不得装成自然完好：
#       写闪单 status = 「强制收口」、close_kind = 「强制」、closed_at 落时；
#       目标槽 write_state = 「已中止」（绝不写「完好」）；
#       另落一条「强制收口」事件。
#   - 任一收口步骤失败 → 整笔回滚：板仍在册、缺口桶不落行、在途单仍「写闪中」，
#     不留半截幽灵板。
#   - 每次撤册成功恰落一条撤册缺口桶记录；重复撤册返回已存回执，不双账。
#
#   拒撤不在此口径内——两者不得混站。
# ---------------------------------------------------------------------------
REGISTRY_IN = "在册"
REGISTRY_OUT = "已撤册"

ORDER_FLASHING = "写闪中"
ORDER_DONE = "已完成"
ORDER_FORCED = "强制收口"

SLOT_FLASHING = "写闪中"
SLOT_ABORTED = "已中止"


def connect() -> sqlite3.Connection:
    # isolation_level=None: 事务边界完全由 tx()/snapshot() 显式掌控，
    # 避免默认的隐式 defer 事务把「读-判-写」拆成两个提交点。
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def db():
    """只读连接：每条 SELECT 读最新已提交快照。"""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def snapshot():
    """只读一致性快照：多条 SELECT 落在同一个事务视图里，供对读/对账重放。"""
    conn = connect()
    try:
        conn.execute("BEGIN DEFERRED")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        _safe_rollback(conn)
        raise
    finally:
        conn.close()


@contextmanager
def tx():
    """写事务：BEGIN IMMEDIATE 在开事务时即取写锁，撤册与开写闪在此串行化。"""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        _safe_rollback(conn)
        raise
    finally:
        conn.close()


def _safe_rollback(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate(conn: sqlite3.Connection) -> None:
    """幂等迁移：旧库里补上撤册所需字段。"""
    board_cols = _columns(conn, "boards")
    if "registry_state" not in board_cols:
        conn.execute(f"ALTER TABLE boards ADD COLUMN registry_state TEXT NOT NULL DEFAULT '{REGISTRY_IN}'")
    if "decommissioned_at" not in board_cols:
        conn.execute("ALTER TABLE boards ADD COLUMN decommissioned_at TEXT")
    order_cols = _columns(conn, "flash_orders")
    if "close_kind" not in order_cols:
        conn.execute("ALTER TABLE flash_orders ADD COLUMN close_kind TEXT")
    if "closed_at" not in order_cols:
        conn.execute("ALTER TABLE flash_orders ADD COLUMN closed_at TEXT")


def init_schema(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS firmwares (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          version TEXT NOT NULL,
          digest TEXT NOT NULL,
          verify_state TEXT NOT NULL,
          size_kb INTEGER NOT NULL DEFAULT 0,
          ready_at TEXT
        );
        CREATE TABLE IF NOT EXISTS boards (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          active_slot TEXT NOT NULL,
          watchdog_sec INTEGER NOT NULL DEFAULT 30,
          registry_state TEXT NOT NULL DEFAULT '在册',
          decommissioned_at TEXT
        );
        CREATE TABLE IF NOT EXISTS slots (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          slot_key TEXT NOT NULL,
          role TEXT NOT NULL,
          firmware_id INTEGER,
          write_state TEXT NOT NULL,
          boot_color TEXT NOT NULL DEFAULT '灰',
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(firmware_id) REFERENCES firmwares(id),
          UNIQUE(board_id, slot_key)
        );
        CREATE TABLE IF NOT EXISTS flash_orders (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          target_slot TEXT NOT NULL,
          firmware_id INTEGER NOT NULL,
          status TEXT NOT NULL,
          note TEXT,
          created_at TEXT NOT NULL,
          close_kind TEXT,
          closed_at TEXT,
          FOREIGN KEY(board_id) REFERENCES boards(id),
          FOREIGN KEY(firmware_id) REFERENCES firmwares(id)
        );
        CREATE TABLE IF NOT EXISTS boot_chain (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL UNIQUE,
          pending_slot TEXT,
          color TEXT NOT NULL,
          fail_streak INTEGER NOT NULL DEFAULT 0,
          updated_at TEXT,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE TABLE IF NOT EXISTS rollback_policy (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          mode TEXT NOT NULL,
          hold_sec INTEGER NOT NULL DEFAULT 20
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY,
          kind TEXT NOT NULL,
          ref TEXT,
          detail TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS decommission_gaps (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL UNIQUE,
          board_name TEXT NOT NULL,
          forced_order_ids TEXT NOT NULL DEFAULT '[]',
          receipt TEXT NOT NULL,
          at TEXT NOT NULL,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE INDEX IF NOT EXISTS idx_orders_board_status ON flash_orders(board_id, status);
        """
    )
    _migrate(conn)
