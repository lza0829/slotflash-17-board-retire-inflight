import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function Slots() {
  const [rows, setRows] = useState([]);
  const [msg, setMsg] = useState(null);
  const load = () => api.slots().then(setRows);
  useEffect(() => {
    load();
  }, []);

  const lamp = (role, color) => {
    const cls = role === "现运行" ? "run" : color === "绿" ? "ok" : color === "红" ? "bad" : "";
    return (
      <span className={`slot-lamp ${cls}`}>
        <i />
        {role}/{color}
      </span>
    );
  };

  const boardIds = [...new Set(rows.map((r) => r.board_id))];

  const 撤册 = (boardId) => {
    if (!window.confirm(`撤册板卡 #${boardId}？在途写闪将被强制收口（记为「强制收口」），不可自然放行。`)) return;
    api.decommissionBoard(boardId).then((res) => {
      if (res && res.detail) {
        setMsg({ ok: false, text: `撤册未成，板仍在册：${res.detail}` });
      } else {
        const n = (res.forced_closed_order_ids || []).length;
        setMsg({
          ok: true,
          text: `已撤册 ${res.board_name}；强制收口在途写闪 ${n} 单${
            n ? `（单号 ${res.forced_closed_order_ids.join(",")}）` : ""
          }`,
        });
      }
      load();
    });
  };

  return (
    <section className="panel">
      <h1>闪槽</h1>
      <p className="muted">每块板 A/B 双槽。现运行槽与空闲槽角色要能一眼分清。撤册后板不在册，槽写态为「已中止」而非「完好」。</p>

      <div className="row">
        {boardIds.map((id) => {
          const b = rows.find((r) => r.board_id === id);
          const out = b.registry_state === "已撤册";
          return (
            <button key={id} className={`btn ${out ? "" : "danger"}`} disabled={out} onClick={() => 撤册(id)}>
              {out ? `#${id} 已撤册` : `撤册 #${id}`}
            </button>
          );
        })}
      </div>
      {msg && <p className={msg.ok ? "cyan" : "coral"}>{msg.text}</p>}

      <table className="table">
        <thead>
          <tr>
            <th>板卡</th>
            <th>在册</th>
            <th>槽</th>
            <th>角色灯</th>
            <th>固件</th>
            <th>写态</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} className={r.registry_state === "已撤册" ? "muted" : ""}>
              <td>{r.board_name}</td>
              <td className={r.registry_state === "已撤册" ? "coral" : "cyan"}>
                {r.registry_state || "在册"}
              </td>
              <td>{r.slot_key}</td>
              <td>{lamp(r.role, r.boot_color)}</td>
              <td>{r.firmware_version || "—"}</td>
              <td>{r.write_state}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
