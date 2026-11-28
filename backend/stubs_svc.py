"""外部空桩：一层 RPC 与 Snapshot 预言机。

桥接态以 stub_bridge_state 为唯一状态源：
- stub：空桩未实现，试调一律 501，执行服务拒写正式回执；
- ready：桥接通，影子回执草案方可升正。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import require_roles
from db import audit, connect, rows_to_list

router = APIRouter(prefix="/api/stubs", tags=["stubs"])

_STUB_META = {
    "l1_rpc": ("一层 RPC 桥", "未接通主网节点，空桩期调用一律 501"),
    "snapshot_oracle": ("链下 Snapshot 预言机", "链下空间投票源未实现，空桩期调用一律 501"),
}


class ReadyIn(BaseModel):
    note: str = ""


def bridge_state(conn, name: str) -> str:
    """空桩联查：执行服务与空桩页读同一状态源。"""
    row = conn.execute(
        "SELECT state FROM stub_bridge_state WHERE name=?", (name,)
    ).fetchone()
    return row["state"] if row else "stub"


@router.get("")
def list_stubs():
    with connect() as conn:
        states = {
            r["name"]: r["state"]
            for r in conn.execute("SELECT name, state FROM stub_bridge_state").fetchall()
        }
    out = []
    for name, (title, note) in _STUB_META.items():
        out.append(
            {
                "name": name,
                "title": title,
                "status": states.get(name, "stub"),
                "note": note,
            }
        )
    return out


@router.post("/l1_rpc/call")
def l1_rpc_call():
    raise HTTPException(501, "l1_rpc 空桩未实现")


@router.post("/snapshot_oracle/pull")
def snapshot_oracle_pull():
    raise HTTPException(501, "snapshot_oracle 空桩未实现")


@router.post("/l1_rpc/ready")
def l1_rpc_ready(body: ReadyIn, user=Depends(require_roles("admin", "delegate"))):
    """桥接通：把 l1_rpc 从 stub 升 ready，留 stub.l1_ready 审计痕。"""
    now = time.time()
    with connect() as conn:
        exists = conn.execute(
            "SELECT 1 FROM stub_bridge_state WHERE name='l1_rpc'"
        ).fetchone()
        if exists:
            conn.execute(
                "UPDATE stub_bridge_state SET state='ready', updated_at=?, note=? WHERE name='l1_rpc'",
                (now, body.note or "桥接通"),
            )
        else:
            conn.execute(
                "INSERT INTO stub_bridge_state(name,state,updated_at,note) VALUES(?,?,?,?)",
                ("l1_rpc", "ready", now, body.note or "桥接通"),
            )
        audit(conn, user["username"], "stub.l1_ready", "l1_rpc", body.note or "桥接通")
        conn.commit()
        row = conn.execute(
            "SELECT name, state, updated_at, note FROM stub_bridge_state WHERE name='l1_rpc'"
        ).fetchone()
    return dict(row)
