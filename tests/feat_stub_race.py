"""voteseal-12 红测丙（后件）：「空桩写回执互斥」双会话争用。

对打规则：只能一人落正式回执，另一人记争用；败方禁成功句，两段叙述不混。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

dbmod.DB_PATH = ROOT / "data" / "test_voteseal12_race.db"
if dbmod.DB_PATH.exists():
    dbmod.DB_PATH.unlink()

from app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _auth(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _ready_queue(code: str) -> int:
    with dbmod.connect() as conn:
        now = time.time()
        cur = conn.execute(
            "INSERT INTO proposals(code,council_id,title,body,calldata_digest,status,author,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (f"PROP-V12R-{code}", 1, "争用提案", "voteseal-12", f"cd_r_{code}", "queued", "admin", now),
        )
        pid = cur.lastrowid
        q = conn.execute(
            "INSERT INTO timelock_queue(code,proposal_id,council_id,status,eta_at,queued_at) "
            "VALUES(?,?,?,?,?,?)",
            (f"TL-V12R-{code}", pid, 1, "ready", now - 1, now),
        )
        conn.commit()
        return q.lastrowid


def _bridge_ready(h):
    with TestClient(app) as c:
        r = c.post("/api/stubs/l1_rpc/ready", headers=h, json={"note": "争用前置桥通"})
        assert r.status_code == 200, r.text


def test_two_sessions_cannot_both_write_official(client):
    """双会话抢同一队列的正式回执：无锁双成必须红。"""
    h_admin = _auth(client, "admin", "admin123")
    h_delegate = _auth(client, "delegate", "delegate123")
    _bridge_ready(h_admin)
    qid = _ready_queue("F")
    with dbmod.connect() as conn:
        pid = conn.execute(
            "SELECT proposal_id FROM timelock_queue WHERE id=?", (qid,)
        ).fetchone()["proposal_id"]

    barrier = threading.Barrier(2)
    results: dict[str, tuple] = {}

    def fighter(name: str, headers: dict):
        c = TestClient(app)
        barrier.wait()
        r = c.post(f"/api/execute/{qid}/promote", headers=headers)
        results[name] = (r.status_code, r.text)

    t1 = threading.Thread(target=fighter, args=("admin", h_admin))
    t2 = threading.Thread(target=fighter, args=("delegate", h_delegate))
    t1.start(); t2.start()
    t1.join(timeout=30); t2.join(timeout=30)

    codes = [results[n][0] for n in results]
    assert len(results) == 2
    # 一成一争：唯一 200，败方必须是非成功码（409 争用）
    assert codes.count(200) == 1, f"双成或无人落正式：{results}"
    assert codes.count(409) == 1, f"败方应为争用 409，实际：{results}"

    with dbmod.connect() as conn:
        n_official = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE proposal_id=? AND status='official'",
            (pid,),
        ).fetchone()["c"]
        assert n_official == 1, f"正式回执必须唯一，实际 {n_official}"
        # 争用结束锁须释放，不残留双 holder
        left = conn.execute(
            "SELECT COUNT(*) c FROM resource_locks WHERE resource_key=?",
            (f"execute:{qid}",),
        ).fetchone()["c"]
        assert left == 0
        # 败方留争用痕
        contention = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='execute.contention'"
        ).fetchone()["c"]
        assert contention >= 1


def test_loser_never_receives_success_sentence(client):
    """败方响应体禁出现成功句，只给争用叙述。"""
    h_admin = _auth(client, "admin", "admin123")
    h_delegate = _auth(client, "delegate", "delegate123")
    qid = _ready_queue("G")
    barrier = threading.Barrier(2)
    results: dict[str, tuple] = {}

    def fighter(name: str, headers: dict):
        c = TestClient(app)
        barrier.wait()
        r = c.post(f"/api/execute/{qid}/promote", headers=headers)
        results[name] = (r.status_code, r.text)

    t1 = threading.Thread(target=fighter, args=("admin", h_admin))
    t2 = threading.Thread(target=fighter, args=("delegate", h_delegate))
    t1.start(); t2.start()
    t1.join(timeout=30); t2.join(timeout=30)

    for name, (code, text) in results.items():
        if code != 200:
            assert "成功" not in text and "official" not in text, f"败方出现成功句：{name} {text}"
            assert "争用" in text or "409" in text
