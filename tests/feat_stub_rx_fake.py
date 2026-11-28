"""voteseal-12 红测乙（中件）：桥接意图只落影子回执草案，禁止假绿。

口径乙：空桩期间执行请求只能生成 shadow 草案；正式回执零改，待桥就绪升正。
执行页/时间线/总览不得把影子桥接当成已上链假绿。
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

dbmod.DB_PATH = ROOT / "data" / "test_voteseal12.db"  # 与前件同库，沿用状态
from app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    if not dbmod.DB_PATH.exists():
        dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _auth(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _force_l1_stub():
    with dbmod.connect() as conn:
        conn.execute("DELETE FROM audit_logs WHERE action='stub.l1_ready'")
        conn.execute("DELETE FROM stub_bridge_state WHERE name='l1_rpc'")
        conn.execute(
            "INSERT INTO stub_bridge_state(name,state,updated_at,note) VALUES(?,?,?,?)",
            ("l1_rpc", "stub", time.time(), "测试置空桩"),
        )
        conn.commit()


def _ready_queue(code: str) -> tuple[int, int]:
    with dbmod.connect() as conn:
        now = time.time()
        cur = conn.execute(
            "INSERT INTO proposals(code,council_id,title,body,calldata_digest,status,author,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (f"PROP-V12-{code}", 1, "影子草案提案", "voteseal-12", f"cd_{code}", "queued", "admin", now),
        )
        pid = cur.lastrowid
        q = conn.execute(
            "INSERT INTO timelock_queue(code,proposal_id,council_id,status,eta_at,queued_at) "
            "VALUES(?,?,?,?,?,?)",
            (f"TL-V12-{code}", pid, 1, "ready", now - 1, now),
        )
        conn.commit()
        return q.lastrowid, pid


def test_bridge_intent_writes_shadow_draft_not_official(client):
    """空桩期执行请求 -> 影子草案落库，正式回执零改。"""
    _force_l1_stub()
    h = _auth(client)
    qid, pid = _ready_queue("D")
    with dbmod.connect() as conn:
        official_before = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE status='official'"
        ).fetchone()["c"]

    r = client.post(
        "/api/execute/shadow",
        headers=h,
        json={"code": f"RX-SH-D-{int(time.time())}", "queue_id": qid, "note": "桥接意图草案"},
    )
    assert r.status_code in (200, 202), r.text
    body = r.json()
    assert body["status"] == "shadow"
    assert body["proposal_id"] == pid

    with dbmod.connect() as conn:
        # 影子只落草案
        shadow = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE proposal_id=? AND status='shadow'",
            (pid,),
        ).fetchone()["c"]
        assert shadow == 1
        # 正式回执零改
        official_after = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE status='official'"
        ).fetchone()["c"]
        assert official_after == official_before
        # 影子不得动队列/提案正式态
        assert conn.execute(
            "SELECT status FROM timelock_queue WHERE id=?", (qid,)
        ).fetchone()["status"] == "ready"
        assert conn.execute(
            "SELECT status FROM proposals WHERE id=?", (pid,)
        ).fetchone()["status"] == "queued"


def test_execution_page_rejects_fake_green(client):
    """执行页回执清单必须带桥接态，shadow 不得渲染成已上链（假绿）。"""
    h = _auth(client)
    rows = client.get("/api/execute/receipts", headers=h).json()
    by_status = {r["status"] for r in rows}
    assert "shadow" in by_status or len(rows) >= 1
    for r in rows:
        # 每条回执必须显式带桥接态字段，前端据此区分绿/灰
        assert "bridge_state" in r, "回执缺桥接态字段，前端将无法识别假绿"
        if r["status"] == "shadow":
            assert r["bridge_state"] != "ready"


def test_timeline_and_dashboard_exclude_shadow_from_official_counts(client):
    """时间线不得把影子当链上回执；总览正式回执计数不含影子。"""
    h = _auth(client)
    with dbmod.connect() as conn:
        official_n = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE status='official'"
        ).fetchone()["c"]
        shadow_n = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE status='shadow'"
        ).fetchone()["c"]
    assert shadow_n >= 1  # 上一用例已落影子

    dash = client.get("/api/dashboard", headers=h).json()
    assert dash["receipts"] == official_n  # 影子不计入正式回执卡

    timeline = client.get("/api/history/timeline", headers=h).json()
    receipt_kinds = [x for x in timeline if x["kind"] == "receipt"]
    for item in receipt_kinds:
        # 时间线中的回执项必须可区分正式/影子，影子不允许冒充链上摘要
        assert item.get("bridge_state") in ("ready", "stub")
    # 影子若上时间线，bridge_state 必须仍是 stub
    shadows_on_timeline = [x for x in receipt_kinds if x.get("status") == "shadow"]
    for item in shadows_on_timeline:
        assert item["bridge_state"] == "stub"


def test_shadow_promotes_only_after_bridge_ready(client):
    """桥通后才可写：就绪后影子升正，正式回执仅此一次增长。"""
    h = _auth(client)
    qid, pid = _ready_queue("E")
    # 先落一份影子
    r = client.post(
        "/api/execute/shadow",
        headers=h,
        json={"code": f"RX-SH-E-{int(time.time())}", "queue_id": qid},
    )
    assert r.status_code in (200, 202)
    with dbmod.connect() as conn:
        before = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE status='official'"
        ).fetchone()["c"]

    # 桥未通直接升正 -> 拒
    r_bad = client.post(f"/api/execute/{qid}/promote", headers=h)
    assert r_bad.status_code == 501, r_bad.text

    # 桥接通
    r_ready = client.post("/api/stubs/l1_rpc/ready", headers=h, json={"note": "桥接通"})
    assert r_ready.status_code == 200, r_ready.text
    assert r_ready.json()["state"] == "ready"

    # 桥通后升正
    r_ok = client.post(f"/api/execute/{qid}/promote", headers=h)
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["status"] == "official"
    with dbmod.connect() as conn:
        after = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE status='official'"
        ).fetchone()["c"]
        assert after == before + 1
        # 同一提案正式回执唯一
        dup = conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE proposal_id=? AND status='official'",
            (pid,),
        ).fetchone()["c"]
        assert dup == 1
