"""voteseal-12 红测甲（前件）：501 空桩后正式回执零增拒写。

夹具名：「501 空桩后仍写正式回执」
口径甲：l1_rpc 空桩未实现 -> 正式回执零增、队列零改、提案零改，只留拒写痕。
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

dbmod.DB_PATH = ROOT / "data" / "test_voteseal12.db"
if dbmod.DB_PATH.exists():
    dbmod.DB_PATH.unlink()

from app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _auth(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _force_l1_stub():
    """直接落库把一层桥打回空桩，保证测试不依赖既有审计行。"""
    with dbmod.connect() as conn:
        conn.execute("DELETE FROM audit_logs WHERE action='stub.l1_ready'")
        conn.execute("DELETE FROM stub_bridge_state WHERE name='l1_rpc'")
        conn.execute(
            "INSERT INTO stub_bridge_state(name,state,updated_at,note) VALUES(?,?,?,?)",
            ("l1_rpc", "stub", time.time(), "测试置空桩"),
        )
        conn.commit()


def _ready_queue(code: str) -> int:
    """造一条 ready 时锁条目（提案置 queued），返回 queue_id。"""
    with dbmod.connect() as conn:
        pcode = f"PROP-V12-{code}"
        now = time.time()
        cur = conn.execute(
            "INSERT INTO proposals(code,council_id,title,body,calldata_digest,status,author,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (pcode, 1, "空桩拒写提案", "voteseal-12", f"cd_{code}", "queued", "admin", now),
        )
        pid = cur.lastrowid
        q = conn.execute(
            "INSERT INTO timelock_queue(code,proposal_id,council_id,status,eta_at,queued_at) "
            "VALUES(?,?,?,?,?,?)",
            (f"TL-V12-{code}", pid, 1, "ready", now - 1, now),
        )
        conn.commit()
        return q.lastrowid


def _count_official(conn, pid: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) c FROM execution_receipts WHERE proposal_id=? AND status='official'",
        (pid,),
    ).fetchone()["c"]


def test_stub_501_blocks_official_receipt_write(client):
    """空桩失败后正式回执仍被写入 -> 必须红；正式回执零增。"""
    _force_l1_stub()
    h = _auth(client)
    qid = _ready_queue("A")
    with dbmod.connect() as conn:
        pid = conn.execute(
            "SELECT proposal_id FROM timelock_queue WHERE id=?", (qid,)
        ).fetchone()["proposal_id"]
        before = _count_official(conn, pid)

    r = client.post(
        "/api/execute",
        headers=h,
        json={"code": f"RX-V12-A-{int(time.time())}", "queue_id": qid, "note": "空桩撞闸"},
    )
    assert r.status_code == 501, r.text

    with dbmod.connect() as conn:
        assert _count_official(conn, pid) == before  # 正式回执零增
        # 队列与提案状态零改，失败路径必须干净
        q = conn.execute("SELECT status FROM timelock_queue WHERE id=?", (qid,)).fetchone()
        p = conn.execute("SELECT status FROM proposals WHERE id=?", (pid,)).fetchone()
        assert q["status"] == "ready"
        assert p["status"] == "queued"


def test_stub_refusal_leaves_refusal_trace_only(client):
    """501 拒写必须留拒写痕（审计），且拒写痕不是正式回执。"""
    _force_l1_stub()
    h = _auth(client)
    qid = _ready_queue("B")
    with dbmod.connect() as conn:
        pid = conn.execute(
            "SELECT proposal_id FROM timelock_queue WHERE id=?", (qid,)
        ).fetchone()["proposal_id"]
        official_before = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE status='official'"
        ).fetchone()["c"]
    rx_code = f"RX-V12-B-{int(time.time())}"
    r = client.post(
        "/api/execute",
        headers=h,
        json={"code": rx_code, "queue_id": qid, "note": "拒写痕"},
    )
    assert r.status_code == 501
    with dbmod.connect() as conn:
        trace = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='execute.stub_refused'"
        ).fetchone()["c"]
        assert trace >= 1  # 交班点名：拒写痕
        # 拒写号不得混进正式回执表，且本提案正式回执零增
        leaked = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE code=? AND status='official'",
            (rx_code,),
        ).fetchone()["c"]
        assert leaked == 0
        assert conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE proposal_id=? AND status='official'",
            (pid,),
        ).fetchone()["c"] == 0
        official_after = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE status='official'"
        ).fetchone()["c"]
        assert official_after == official_before  # 全库正式回执零增


def test_stub_state_and_receipt_are_joint_checked(client):
    """空桩状态与回执写入须空桩联查：桥状态表与执行服务读的是同一状态源。"""
    _force_l1_stub()
    h = _auth(client)
    # 空桩页能查到 l1_rpc=stub
    stubs = {s["name"]: s for s in client.get("/api/stubs", headers=h).json()}
    assert stubs["l1_rpc"]["status"] == "stub"
    qid = _ready_queue("C")
    r = client.post(
        "/api/execute",
        headers=h,
        json={"code": f"RX-V12-C-{int(time.time())}", "queue_id": qid},
    )
    # 同一状态源：空桩页报 stub，执行服务必拒
    assert r.status_code == 501
