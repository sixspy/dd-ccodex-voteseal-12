"""执行回执。

voteseal-12 双路径，禁止混用、禁止第三路径：
- 甲路径（空桩未实现）：POST /api/execute 撞 501，正式回执零增拒写，只留拒写痕；
- 乙路径（桥接意图）：POST /api/execute/shadow 只落 shadow 草案，正式回执零改，
  待 /api/stubs/l1_rpc/ready 后桥接通，POST /api/execute/{qid}/promote 方可升正。
"""
from __future__ import annotations

import hashlib
import os
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list
from locks import release, try_acquire
from policies import assert_proposal_status, assert_queue_status
from stubs_svc import bridge_state

router = APIRouter(prefix="/api/execute", tags=["execute"])


class ExecuteIn(BaseModel):
    code: str
    queue_id: int
    note: str = ""


class ShadowIn(BaseModel):
    code: str
    queue_id: int
    note: str = ""


def _l1_ready(conn) -> bool:
    """空桩联查：与空桩页同一状态源 stub_bridge_state。"""
    return bridge_state(conn, "l1_rpc") == "ready"


def _load_ready_queue(conn, queue_id: int):
    q = conn.execute("SELECT * FROM timelock_queue WHERE id=?", (queue_id,)).fetchone()
    assert_queue_status(q, "ready")
    prop = conn.execute("SELECT * FROM proposals WHERE id=?", (q["proposal_id"],)).fetchone()
    assert_proposal_status(prop, "queued")
    if conn.execute(
        "SELECT 1 FROM execution_receipts WHERE proposal_id=? AND status='official'",
        (prop["id"],),
    ).fetchone():
        raise HTTPException(409, "已有正式执行回执")
    return q, prop


def _digest(prop, code: str) -> str:
    return hashlib.sha256(
        f"{prop['calldata_digest']}:{code}:{time.time()}".encode()
    ).hexdigest()[:32]


@router.get("/receipts")
def list_receipts(user=Depends(current_user)):
    with connect() as conn:
        # 回执行自带 bridge_state，前端据此区分正式绿/影子灰，杜绝假绿
        return rows_to_list(
            conn.execute("SELECT * FROM execution_receipts ORDER BY id DESC").fetchall()
        )


@router.post("")
def execute(body: ExecuteIn, user=Depends(require_roles("admin", "delegate"))):
    """甲路径：空桩期正式回执零增拒写；桥通后等同升正。"""
    key = f"execute:{body.queue_id}"
    with connect() as conn:
        if not try_acquire(conn, key, user["username"], "execute"):
            audit(conn, user["username"], "execute.contention", f"queue:{body.queue_id}", "正式写入争用落败")
            conn.commit()
            raise HTTPException(409, "执行争用中")
        try:
            q, prop = _load_ready_queue(conn, body.queue_id)
            if not _l1_ready(conn):
                # 拒写：不插回执、不动队列与提案，只留拒写痕
                audit(
                    conn, user["username"], "execute.stub_refused",
                    body.code, "l1_rpc 空桩未实现，正式回执零增拒写",
                )
                conn.commit()
                raise HTTPException(501, "l1_rpc 空桩未实现，禁止写正式回执")
            rid = _write_official(conn, q, prop, body.code, body.note, user["username"])
            conn.commit()
        finally:
            release(conn, key, user["username"])
            conn.commit()
        return row_to_dict(
            conn.execute("SELECT * FROM execution_receipts WHERE id=?", (rid,)).fetchone()
        )


@router.post("/shadow")
def shadow_execute(body: ShadowIn, user=Depends(require_roles("admin", "delegate"))):
    """乙路径：桥接意图只落影子回执草案，正式回执零改，队列/提案零改。"""
    key = f"execute:{body.queue_id}"
    with connect() as conn:
        if not try_acquire(conn, key, user["username"], "shadow"):
            audit(conn, user["username"], "execute.contention", f"queue:{body.queue_id}", "影子草案争用落败")
            conn.commit()
            raise HTTPException(409, "执行争用中")
        try:
            q, prop = _load_ready_queue(conn, body.queue_id)
            if _l1_ready(conn):
                raise HTTPException(409, "桥已接通，请直接升正，不得再落影子草案")
            if conn.execute(
                "SELECT 1 FROM execution_receipts WHERE proposal_id=? AND status='shadow'",
                (prop["id"],),
            ).fetchone():
                raise HTTPException(409, "该提案已有影子回执草案")
            draft_digest = "shadow:" + hashlib.sha256(
                f"{prop['calldata_digest']}:{body.code}:draft".encode()
            ).hexdigest()[:24]
            cur = conn.execute(
                "INSERT INTO execution_receipts(code,proposal_id,queue_id,status,bridge_state,"
                "tx_digest,executed_by,created_at,note) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    body.code, prop["id"], body.queue_id, "shadow", "stub",
                    draft_digest, user["username"], time.time(), body.note,
                ),
            )
            audit(conn, user["username"], "execute.shadow_draft", body.code, "桥接意图仅落影子草案")
            conn.commit()
            rid = cur.lastrowid
        finally:
            release(conn, key, user["username"])
            conn.commit()
        return row_to_dict(
            conn.execute("SELECT * FROM execution_receipts WHERE id=?", (rid,)).fetchone()
        )


@router.post("/{queue_id}/promote")
def promote(queue_id: int, user=Depends(require_roles("admin", "delegate"))):
    """桥通后才可写：影子草案升正；无草案时在锁内补写唯一正式回执。"""
    key = f"execute:{queue_id}"
    with connect() as conn:
        if not try_acquire(conn, key, user["username"], "promote"):
            # 败方只记争用，响应不含任何成功句
            audit(conn, user["username"], "execute.contention", f"queue:{queue_id}", "升正争用落败")
            conn.commit()
            raise HTTPException(409, "执行争用中，另一方处理中")
        try:
            # 争用收口：无论败方是撞锁还是串行化后撞上已执行，统一记争用、统一叙述
            settled = conn.execute(
                "SELECT 1 FROM execution_receipts r JOIN timelock_queue q ON q.id=r.queue_id "
                "WHERE r.queue_id=? AND r.status='official'",
                (queue_id,),
            ).fetchone()
            if settled:
                audit(conn, user["username"], "execute.contention", f"queue:{queue_id}", "升正争用落败，正式回执已存在")
                conn.commit()
                raise HTTPException(409, "执行争用中，另一方已落正式回执")
            q, prop = _load_ready_queue(conn, queue_id)
            if not _l1_ready(conn):
                audit(conn, user["username"], "execute.stub_refused", f"queue:{queue_id}", "桥未接通，升正拒写")
                conn.commit()
                raise HTTPException(501, "l1_rpc 空桩未实现，禁止升正正式回执")
            shadow = conn.execute(
                "SELECT * FROM execution_receipts WHERE proposal_id=? AND status='shadow' "
                "ORDER BY id DESC LIMIT 1",
                (prop["id"],),
            ).fetchone()
            if shadow:
                digest = _digest(prop, shadow["code"])
                conn.execute(
                    "UPDATE execution_receipts SET status='official', bridge_state='ready', "
                    "tx_digest=?, created_at=? WHERE id=?",
                    (digest, time.time(), shadow["id"]),
                )
                rid = shadow["id"]
                promo_code = shadow["code"]
            else:
                promo_code = f"RX-PROMO-{queue_id}-{os.urandom(3).hex()}"
                cur = conn.execute(
                    "INSERT INTO execution_receipts(code,proposal_id,queue_id,status,bridge_state,"
                    "tx_digest,executed_by,created_at,note) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        promo_code, prop["id"], queue_id, "official", "ready",
                        _digest(prop, promo_code), user["username"], time.time(), "桥通升正",
                    ),
                )
                rid = cur.lastrowid
            now = time.time()
            conn.execute(
                "UPDATE timelock_queue SET status='executed', executed_at=? WHERE id=?",
                (now, queue_id),
            )
            conn.execute("UPDATE proposals SET status='executed' WHERE id=?", (prop["id"],))
            audit(conn, user["username"], "execute.official", promo_code, "桥接通后正式回执升正")
            conn.commit()
        finally:
            release(conn, key, user["username"])
            conn.commit()
        return row_to_dict(
            conn.execute("SELECT * FROM execution_receipts WHERE id=?", (rid,)).fetchone()
        )


def _write_official(conn, q, prop, code: str, note: str, username: str) -> int:
    """锁内正式写入（仅桥通后可达）。"""
    digest = _digest(prop, code)
    now = time.time()
    cur = conn.execute(
        "INSERT INTO execution_receipts(code,proposal_id,queue_id,status,bridge_state,"
        "tx_digest,executed_by,created_at,note) VALUES(?,?,?,?,?,?,?,?,?)",
        (code, prop["id"], q["id"], "official", "ready", digest, username, now, note),
    )
    conn.execute(
        "UPDATE timelock_queue SET status='executed', executed_at=? WHERE id=?",
        (now, q["id"]),
    )
    conn.execute("UPDATE proposals SET status='executed' WHERE id=?", (prop["id"],))
    audit(conn, username, "execute.official", code, digest)
    return cur.lastrowid
