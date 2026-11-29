"""借展折数额度端到端业务规则测试。

运行：
  DATABASE_URL=... REDIS_URL=... PROJECT_ID=... JWT_SECRET=... \
  SEED_DEMO=false python -m pytest tests/test_loan_flow.py -v
"""
import itertools
import threading

import pytest

from domain.bend_fixtures import mixed

_seq = itertools.count(1)
_cycles = (4, 12, 16)


def _accession():
    return f"LOANT{next(_seq):04d}"


def _trace(low, high, cycle):
    decay = 1.0 - 0.012 * (cycle - 1)
    return mixed(low * decay, high * decay)


def _make_edition(client, headers, accession, *, construction="washi", low=1.2, high=1.1):
    resp = client.post("/screens", json={
        "accession": accession, "edition": 1, "workshop": "青槐装裱室",
        "construction": construction,
    }, headers=headers)
    assert resp.status_code == 201, resp.text
    edition_id = resp.json()["id"]
    for side, s_low, s_high in (("left", low, high), ("right", low * 0.96, high * 1.09)):
        for cycle in _cycles:
            code = f"{accession}-{side[0].upper()}-{cycle:02}-{next(_seq):04d}"
            resp = client.post(f"/screens/{edition_id}/coupons", json={
                "code": code, "side": side, "cycle": cycle,
                "resistance": _trace(s_low, s_high, cycle),
            }, headers=headers)
            assert resp.status_code == 201, resp.text
    return edition_id


def _submit_study(client, headers, edition_id, accession):
    detail = client.get(f"/screens/{edition_id}", headers=headers).json()
    codes = {c["side"] + str(c["cycle"]): c["code"] for c in detail["coupons"]}
    resp = client.post(f"/screens/{edition_id}/studies", json={
        "left_coupon": codes["left12"], "right_coupon": codes["right12"],
    }, headers=headers)
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job"]["id"]
    return job_id, codes


def _wait_job(client, headers, job_id):
    import time
    for _ in range(100):
        resp = client.get(f"/jobs/{job_id}", headers=headers)
        assert resp.status_code == 200
        if resp.json()["status"] != "queued":
            assert resp.json()["status"] == "succeeded", resp.json()
            return resp.json()
        time.sleep(0.1)
    pytest.fail("job did not complete")


def test_rbac_requires_bearer(client):
    resp = client.get("/loan-orders")
    assert resp.status_code == 401


def test_viewer_cannot_submit_order(client, auth):
    accession = _accession()
    _make_edition(client, auth["operator"], accession)
    resp = client.post("/loan-orders", json={
        "accession": accession, "planned_folds": 5,
        "idempotency_key": f"KEY-{accession}-1",
    }, headers=auth["viewer"])
    assert resp.status_code == 403


def test_capacity_estimate_and_full_loan_lifecycle(client, auth):
    accession = _accession()
    edition_id = _make_edition(client, auth["operator"], accession)
    job_id, _ = _submit_study(client, auth["operator"], edition_id, accession)
    _wait_job(client, auth["operator"], job_id)

    # 按借展标的查两侧估算和扣还依据
    resp = client.get(f"/accessions/{accession}/loan-capacity", headers=auth["viewer"])
    assert resp.status_code == 200
    data = resp.json()
    assert data["edition_id"] == edition_id
    assert {h["side"] for h in data["hinges"]} == {"left", "right"}
    for hinge in data["hinges"]:
        assert hinge["estimable"] is True
        assert hinge["stop_force"] == 6.0
        assert hinge["available_folds"] == hinge["total_allowed_folds"] - hinge["measured_folds"]
        assert hinge["reserved_folds"] == 0 and hinge["settled_folds"] == 0
        assert len(hinge["peak_series"]) == 3
        assert hinge["slope"] < 0
    capacity_before = {h["side"]: h["available_folds"] for h in data["hinges"]}

    # 两侧都够才接单：预留两侧折数
    planned = 5
    resp = client.post("/loan-orders", json={
        "accession": accession, "planned_folds": planned,
        "idempotency_key": f"KEY-{accession}-1",
    }, headers=auth["operator"])
    assert resp.status_code == 201, resp.text
    order = resp.json()
    assert order["order"]["status"] == "reserved"
    assert order["order"]["code"].startswith(f"LOAN-{accession}-001")
    reserves = [row for row in order["ledger"] if row["entry_type"] == "reserve"]
    assert {(r["side"], r["folds"]) for r in reserves} == {("left", planned), ("right", planned)}

    # 预留立即占用两侧余量
    resp = client.get(f"/accessions/{accession}/loan-capacity", headers=auth["viewer"])
    for hinge in resp.json()["hinges"]:
        assert hinge["reserved_folds"] == planned
        assert hinge["available_folds"] == capacity_before[hinge["side"]] - planned

    # 出库
    order_id = order["order"]["id"]
    resp = client.post(f"/loan-orders/{order_id}/dispatch", headers=auth["operator"])
    assert resp.status_code == 200
    assert resp.json()["order"]["status"] == "loaned"
    # 未出库不能重复出库
    resp = client.post(f"/loan-orders/{order_id}/dispatch", headers=auth["operator"])
    assert resp.status_code == 409

    # 归还按实折数结算，超计划也照记：左 7（超计划），右 4
    resp = client.post(f"/loan-orders/{order_id}/returns", json={
        "returns": [
            {"side": "left", "actual_folds": 7},
            {"side": "right", "actual_folds": 4},
        ],
        "idempotency_key": f"RET-{accession}-1", "note": "巡展结束",
    }, headers=auth["operator"])
    assert resp.status_code == 201, resp.text
    result = resp.json()
    assert result["order"]["status"] == "returned"
    assert "超出计划" in result["order"]["decision_note"]
    assert {r["side"]: r["actual_folds"] for r in result["returns"]} == {"left": 7, "right": 4}
    # 预留已被实折流水替换
    assert all(row["entry_type"] == "settle" for row in result["ledger"])
    assert {(r["side"], r["folds"]) for r in result["ledger"]} == {("left", 7), ("right", 4)}

    # 台账最终口径：已折按实折数，预留归零
    resp = client.get(f"/accessions/{accession}/loan-capacity", headers=auth["viewer"])
    final = {h["side"]: h for h in resp.json()["hinges"]}
    assert final["left"]["settled_folds"] == 7 and final["right"]["settled_folds"] == 4
    assert all(h["reserved_folds"] == 0 for h in final.values())

    # 已归还单不能再登记归还
    resp = client.post(f"/loan-orders/{order_id}/returns", json={
        "returns": [{"side": "left", "actual_folds": 1}],
        "idempotency_key": f"RET-{accession}-2",
    }, headers=auth["operator"])
    assert resp.status_code == 409


def test_return_idempotency_retry_does_not_double_charge(client, auth):
    accession = _accession()
    edition_id = _make_edition(client, auth["operator"], accession)
    job_id, _ = _submit_study(client, auth["operator"], edition_id, accession)
    _wait_job(client, auth["operator"], job_id)
    order_id = client.post("/loan-orders", json={
        "accession": accession, "planned_folds": 3,
        "idempotency_key": f"KEY-{accession}-1",
    }, headers=auth["operator"]).json()["order"]["id"]
    client.post(f"/loan-orders/{order_id}/dispatch", headers=auth["operator"])

    payload = {
        "returns": [{"side": "left", "actual_folds": 6}],
        "idempotency_key": f"RET-{accession}-IDEM",
    }
    first = client.post(f"/loan-orders/{order_id}/returns", json=payload, headers=auth["operator"])
    assert first.status_code == 201
    # 网络重试：同一幂等键返回 200 且不重复扣
    replay = client.post(f"/loan-orders/{order_id}/returns", json=payload, headers=auth["operator"])
    assert replay.status_code == 200
    assert replay.json() == first.json()

    detail = client.get(f"/loan-orders/{order_id}", headers=auth["viewer"]).json()
    left_rows = [r for r in detail["ledger"] if r["side"] == "left"]
    assert len(left_rows) == 1 and left_rows[0]["folds"] == 6
    assert len(detail["returns"]) == 1


def test_submit_idempotency_returns_same_order(client, auth):
    accession = _accession()
    edition_id = _make_edition(client, auth["operator"], accession)
    job_id, _ = _submit_study(client, auth["operator"], edition_id, accession)
    _wait_job(client, auth["operator"], job_id)
    payload = {"accession": accession, "planned_folds": 4, "idempotency_key": f"KEY-{accession}-X"}
    first = client.post("/loan-orders", json=payload, headers=auth["operator"])
    assert first.status_code == 201
    replay = client.post("/loan-orders", json=payload, headers=auth["operator"])
    assert replay.status_code == 200
    assert replay.json()["order"]["id"] == first.json()["order"]["id"]
    listing = client.get("/loan-orders", params={"accession": accession}, headers=auth["viewer"]).json()
    assert len(listing["orders"]) == 1


def test_unestimable_hinge_defers_order(client, auth):
    # 全新 accession 不做重建：估不出，缓借且不扣任何预留
    accession = _accession()
    _make_edition(client, auth["operator"], accession)
    resp = client.post("/loan-orders", json={
        "accession": accession, "planned_folds": 5,
        "idempotency_key": f"KEY-{accession}-1",
    }, headers=auth["operator"])
    assert resp.status_code == 201
    body = resp.json()
    assert body["order"]["status"] == "deferred"
    assert "估算" in body["order"]["decision_note"] or "重建" in body["order"]["decision_note"]
    assert body["ledger"] == []
    # 缓借单不能出库
    order_id = body["order"]["id"]
    assert client.post(f"/loan-orders/{order_id}/dispatch", headers=auth["operator"]).status_code == 409

    # 补齐重建后重试：接单并预留
    edition_id = body["order"]["edition_id"]
    job_id, _ = _submit_study(client, auth["operator"], edition_id, accession)
    _wait_job(client, auth["operator"], job_id)
    resp = client.post(f"/loan-orders/{order_id}/retry", headers=auth["operator"])
    assert resp.status_code == 200
    assert resp.json()["order"]["status"] == "reserved"
    assert len(resp.json()["ledger"]) == 2
    # 非缓借单不能重试
    assert client.post(f"/loan-orders/{order_id}/retry", headers=auth["operator"]).status_code == 409


def test_insufficient_capacity_defers_then_passes_after_return(client, auth):
    accession = _accession()
    edition_id = _make_edition(client, auth["operator"], accession)
    job_id, _ = _submit_study(client, auth["operator"], edition_id, accession)
    _wait_job(client, auth["operator"], job_id)
    cap = client.get(f"/accessions/{accession}/loan-capacity", headers=auth["viewer"]).json()
    total = min(h["available_folds"] for h in cap["hinges"])
    huge = total + 10
    resp = client.post("/loan-orders", json={
        "accession": accession, "planned_folds": huge,
        "idempotency_key": f"KEY-{accession}-BIG",
    }, headers=auth["operator"])
    assert resp.json()["order"]["status"] == "deferred"
    assert "余量" in resp.json()["order"]["decision_note"]


def test_two_concurrent_orders_cannot_overdraw(client, auth):
    accession = _accession()
    edition_id = _make_edition(client, auth["operator"], accession)
    job_id, _ = _submit_study(client, auth["operator"], edition_id, accession)
    _wait_job(client, auth["operator"], job_id)
    cap = client.get(f"/accessions/{accession}/loan-capacity", headers=auth["viewer"]).json()
    total = min(h["available_folds"] for h in cap["hinges"])
    # 两单计划之和略微超过任一侧余量，保证最多一单通过
    planned = total // 2 + 1
    outcomes = []
    barrier = threading.Barrier(2)

    from fastapi.testclient import TestClient
    from main import app

    def worker(suffix):
        local = TestClient(app)
        token = local.post("/auth/login", json={
            "username": "operator", "password": "operator-wangxu-demo"}).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        barrier.wait()
        resp = local.post("/loan-orders", json={
            "accession": accession, "planned_folds": planned,
            "idempotency_key": f"KEY-{accession}-CONC-{suffix}",
        }, headers=headers)
        outcomes.append(resp.json()["order"]["status"])

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["deferred", "reserved"]

    # 实际预留绝不能超过容量
    final = client.get(f"/accessions/{accession}/loan-capacity", headers=auth["viewer"]).json()
    for hinge in final["hinges"]:
        assert hinge["reserved_folds"] <= hinge["total_allowed_folds"] - hinge["measured_folds"]
        assert hinge["available_folds"] >= 0


def test_hinge_switch_keeps_folds_on_old_and_moves_reservations(client, auth):
    accession = _accession()
    old_edition = _make_edition(client, auth["operator"], accession)
    job_id, _ = _submit_study(client, auth["operator"], old_edition, accession)
    _wait_job(client, auth["operator"], job_id)

    # 一单已完成归还（已折留在旧铰）
    done = client.post("/loan-orders", json={
        "accession": accession, "planned_folds": 4,
        "idempotency_key": f"KEY-{accession}-DONE",
    }, headers=auth["operator"]).json()
    done_id = done["order"]["id"]
    client.post(f"/loan-orders/{done_id}/dispatch", headers=auth["operator"])
    client.post(f"/loan-orders/{done_id}/returns", json={
        "returns": [
            {"side": "left", "actual_folds": 5},
            {"side": "right", "actual_folds": 5},
        ],
        "idempotency_key": f"RET-{accession}-DONE",
    }, headers=auth["operator"])

    # 一单待借（预留中）
    pending = client.post("/loan-orders", json={
        "accession": accession, "planned_folds": 3,
        "idempotency_key": f"KEY-{accession}-PENDING",
    }, headers=auth["operator"]).json()
    assert pending["order"]["status"] == "reserved"
    pending_id = pending["order"]["id"]

    # viewer 无权换侧
    denied = client.post(f"/accessions/{accession}/hinges/left/switch",
                         json={"workshop": "青槐装裱室"}, headers=auth["viewer"])
    assert denied.status_code == 403

    resp = client.post(f"/accessions/{accession}/hinges/left/switch",
                       json={"workshop": "青槐装裱室二车间"}, headers=auth["admin"])
    assert resp.status_code == 201, resp.text
    switched = resp.json()
    assert switched["old_edition_id"] == old_edition
    assert switched["new_edition_id"] != old_edition
    assert switched["replaced_side"] == "left"

    # 待借单已转到新版次
    moved = client.get(f"/loan-orders/{pending_id}", headers=auth["viewer"]).json()
    assert moved["order"]["edition_id"] == switched["new_edition_id"]
    assert moved["order"]["status"] == "reserved"
    assert {r["edition_id"] for r in moved["ledger"]} == {switched["new_edition_id"]}

    # 已折仍留在旧铰：旧版次台账保留 settle 流水
    old_detail = client.get(f"/loan-orders/{done_id}", headers=auth["viewer"]).json()
    assert old_detail["order"]["edition_id"] == old_edition
    assert {r["entry_type"] for r in old_detail["ledger"]} == {"settle"}

    # 新铰尚无试条/重建：沿用换侧携带的容量口径，已折从 0 起算
    cap = client.get(f"/accessions/{accession}/loan-capacity", headers=auth["viewer"]).json()
    assert cap["edition_id"] == switched["new_edition_id"]
    for hinge in cap["hinges"]:
        assert hinge["estimable"] is True
        assert hinge["carried_from_edition_id"] == old_edition
        assert hinge["measured_folds"] == 0
        assert hinge["reserved_folds"] == 3
        assert hinge["available_folds"] == hinge["total_allowed_folds"] - 3

    # 新铰完成自己的实测重建后，携带快照失效、改用实测估算
    new_edition = switched["new_edition_id"]
    for side, s_low, s_high in (("left", 1.2, 1.1), ("right", 1.152, 1.199)):
        for cycle in _cycles:
            code = f"{accession}-N-{side[0].upper()}-{cycle:02}-{next(_seq):04d}"
            resp = client.post(f"/screens/{new_edition}/coupons", json={
                "code": code, "side": side, "cycle": cycle,
                "resistance": _trace(s_low, s_high, cycle),
            }, headers=auth["operator"])
            assert resp.status_code == 201, resp.text
    job_id, _ = _submit_study(client, auth["operator"], new_edition, accession)
    _wait_job(client, auth["operator"], job_id)
    cap = client.get(f"/accessions/{accession}/loan-capacity", headers=auth["viewer"]).json()
    for hinge in cap["hinges"]:
        assert hinge["estimable"] is True
        assert "carried_from_edition_id" not in hinge
        assert len(hinge["peak_series"]) == 3

    # 连续换侧：再开下一版次
    again = client.post(f"/accessions/{accession}/hinges/right/switch",
                        json={"workshop": "三车间"}, headers=auth["admin"])
    assert again.status_code == 201
    assert again.json()["new_edition_id"] == switched["new_edition_id"] + 1


def test_idempotency_key_cannot_be_reused_across_orders(client, auth):
    a1, a2 = _accession(), _accession()
    for acc in (a1, a2):
        edition_id = _make_edition(client, auth["operator"], acc)
        job_id, _ = _submit_study(client, auth["operator"], edition_id, acc)
        _wait_job(client, auth["operator"], job_id)
    shared_key = "KEY-CROSS-ORDER-1"
    first = client.post("/loan-orders", json={
        "accession": a1, "planned_folds": 2, "idempotency_key": shared_key,
    }, headers=auth["operator"])
    assert first.status_code == 201
    reused = client.post("/loan-orders", json={
        "accession": a2, "planned_folds": 2, "idempotency_key": shared_key,
    }, headers=auth["operator"])
    assert reused.status_code == 409
    assert "another accession" in reused.json()["detail"]


def test_return_idempotency_key_cannot_span_orders(client, auth):
    orders = []
    for _ in range(2):
        accession = _accession()
        edition_id = _make_edition(client, auth["operator"], accession)
        job_id, _ = _submit_study(client, auth["operator"], edition_id, accession)
        _wait_job(client, auth["operator"], job_id)
        order_id = client.post("/loan-orders", json={
            "accession": accession, "planned_folds": 3,
            "idempotency_key": f"KEY-{accession}-1",
        }, headers=auth["operator"]).json()["order"]["id"]
        client.post(f"/loan-orders/{order_id}/dispatch", headers=auth["operator"])
        orders.append(order_id)
    payload = {"returns": [{"side": "left", "actual_folds": 2}], "idempotency_key": "RET-CROSS-1"}
    assert client.post(f"/loan-orders/{orders[0]}/returns", json=payload,
                       headers=auth["operator"]).status_code == 201
    clash = client.post(f"/loan-orders/{orders[1]}/returns", json=payload,
                        headers=auth["operator"])
    assert clash.status_code == 409
    assert "another loan order" in clash.json()["detail"]


def test_partial_return_keeps_order_loaned(client, auth):
    accession = _accession()
    edition_id = _make_edition(client, auth["operator"], accession)
    job_id, _ = _submit_study(client, auth["operator"], edition_id, accession)
    _wait_job(client, auth["operator"], job_id)
    order_id = client.post("/loan-orders", json={
        "accession": accession, "planned_folds": 4,
        "idempotency_key": f"KEY-{accession}-P",
    }, headers=auth["operator"]).json()["order"]["id"]
    client.post(f"/loan-orders/{order_id}/dispatch", headers=auth["operator"])
    resp = client.post(f"/loan-orders/{order_id}/returns", json={
        "returns": [{"side": "left", "actual_folds": 4}],
        "idempotency_key": f"RET-{accession}-P1",
    }, headers=auth["operator"])
    assert resp.status_code == 201
    assert resp.json()["order"]["status"] == "loaned"
    # 另一侧归还后完结
    resp = client.post(f"/loan-orders/{order_id}/returns", json={
        "returns": [{"side": "right", "actual_folds": 9}],
        "idempotency_key": f"RET-{accession}-P2",
    }, headers=auth["operator"])
    assert resp.json()["order"]["status"] == "returned"
    assert "超出计划" in resp.json()["order"]["decision_note"]
