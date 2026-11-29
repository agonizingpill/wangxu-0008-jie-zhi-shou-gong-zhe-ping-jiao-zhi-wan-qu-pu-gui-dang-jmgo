"""借展单：两侧纸铰折数额度的估算、预留、扣还与换侧。"""
from core.errors import DomainError
from domain import hinge_capacity


def _current_edition(conn, accession, *, lock=False):
    sql = """SELECT * FROM screen_editions WHERE accession=%s
             ORDER BY edition DESC LIMIT 1"""
    if lock:
        sql += " FOR UPDATE"
    row = conn.execute(sql, (accession,)).fetchone()
    if row is None:
        raise DomainError(404, "Accession has no registered screen edition")
    return row


def _get_order(conn, order_id, *, lock=False):
    sql = "SELECT * FROM loan_orders WHERE id=%s"
    if lock:
        sql += " FOR UPDATE"
    row = conn.execute(sql, (order_id,)).fetchone()
    if row is None:
        raise DomainError(404, "Loan order not found")
    return row


def _snapshots(conn, edition_id):
    return hinge_capacity.edition_snapshots(conn, edition_id)


def _evaluate(snapshots, planned_folds):
    """两侧都估得出且余量够才接单，否则给出缓借原因。"""
    reasons = []
    for snap in snapshots:
        if not snap["estimable"]:
            reasons.append(f"{snap['side']}: {snap['reason']}")
        elif snap["available_folds"] < planned_folds:
            reasons.append(
                f"{snap['side']}: 余量 {snap['available_folds']} 折不足计划 {planned_folds} 折")
    return reasons


def _issue_code(conn, edition, actor_id):
    next_serial = edition["loan_serial"] + 1
    conn.execute(
        "UPDATE screen_editions SET loan_serial=%s WHERE id=%s",
        (next_serial, edition["id"]),
    )
    return f"LOAN-{edition['accession']}-{next_serial:03d}"


def _create(conn, accession, planned_folds, idem_key, actor_id):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"loan:{accession}",))
    edition = _current_edition(conn, accession, lock=True)
    snapshots = _snapshots(conn, edition["id"])
    reasons = _evaluate(snapshots, planned_folds)
    code = _issue_code(conn, edition, actor_id)
    status = "deferred" if reasons else "reserved"
    note = "；".join(reasons)
    order = conn.execute(
        """INSERT INTO loan_orders(code,accession,edition_id,planned_folds,status,
                                   idempotency_key,decision_note,created_by)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (code, accession, edition["id"], planned_folds, status, idem_key, note, actor_id),
    ).fetchone()
    if status == "reserved":
        for side in ("left", "right"):
            conn.execute(
                """INSERT INTO hinge_fold_ledger(edition_id,side,loan_order_id,entry_type,folds)
                   VALUES (%s,%s,%s,'reserve',%s)""",
                (edition["id"], side, order["id"], planned_folds),
            )
    return order, snapshots


def submit(conn, body, actor_id):
    existing = conn.execute(
        "SELECT * FROM loan_orders WHERE idempotency_key=%s", (body.idempotency_key,)
    ).fetchone()
    if existing is not None:
        if existing["accession"] != body.accession:
            raise DomainError(409, "Idempotency key already used by another accession")
        return False, describe(conn, existing["id"])
    order, snapshots = _create(conn, body.accession, body.planned_folds,
                               body.idempotency_key, actor_id)
    return True, describe(conn, order["id"])


def preview(conn, accession):
    edition = _current_edition(conn, accession)
    return {"accession": accession, "edition_id": edition["id"],
            "hinges": _snapshots(conn, edition["id"])}


def list_orders(conn, accession=None):
    if accession:
        rows = conn.execute(
            "SELECT * FROM loan_orders WHERE accession=%s ORDER BY id DESC LIMIT 100", (accession,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM loan_orders ORDER BY id DESC LIMIT 100").fetchall()
    return {"orders": rows}


def describe(conn, order_id):
    order = _get_order(conn, order_id)
    ledger = conn.execute(
        "SELECT id, edition_id, side, entry_type, folds, created_at "
        "FROM hinge_fold_ledger WHERE loan_order_id=%s ORDER BY id",
        (order_id,),
    ).fetchall()
    returns = conn.execute(
        "SELECT side, actual_folds, note, idempotency_key, settled_by, settled_at FROM loan_returns WHERE loan_order_id=%s ORDER BY side",
        (order_id,),
    ).fetchall()
    return {"order": order, "hinges": _snapshots(conn, order["edition_id"]),
            "ledger": ledger, "returns": returns}


def dispatch(conn, order_id):
    order = _get_order(conn, order_id, lock=True)
    if order["status"] != "reserved":
        raise DomainError(409, "Only a reserved loan order can be dispatched")
    conn.execute("UPDATE loan_orders SET status='loaned', updated_at=now() WHERE id=%s", (order_id,))
    return describe(conn, order_id)


def settle_return(conn, order_id, body, actor_id):
    order = _get_order(conn, order_id, lock=True)
    replay = conn.execute(
        "SELECT loan_order_id FROM loan_returns WHERE idempotency_key=%s LIMIT 1",
        (body.idempotency_key,),
    ).fetchone()
    if replay is not None:
        if replay["loan_order_id"] != order_id:
            raise DomainError(409, "Idempotency key already used by another loan order")
        # 同一借展单整次请求重试：原样回放，不重复扣
        return False, describe(conn, order_id)
    if order["status"] != "loaned":
        raise DomainError(409, "Only a loaned order can record returns")
    items = body.returns
    sides = [item.side for item in items]
    if len(set(sides)) != len(sides):
        raise DomainError(409, "Each hinge side can be settled at most once in one request")
    if any(s not in ("left", "right") for s in sides):
        raise DomainError(409, "Side must be left or right")
    already = {r["side"] for r in conn.execute(
        "SELECT side FROM loan_returns WHERE loan_order_id=%s", (order_id,)
    ).fetchall()}
    conflict = sorted(set(sides) & already)
    if conflict:
        raise DomainError(409, f"Side already settled for this order: {','.join(conflict)}")
    by_side = {item.side: item.actual_folds for item in items}

    for side, actual in by_side.items():
        conn.execute(
            """INSERT INTO loan_returns(loan_order_id,side,actual_folds,idempotency_key,note,settled_by)
               VALUES (%s,%s,%s,%s,%s,%s)""",
            (order_id, side, actual, body.idempotency_key, body.note, actor_id),
        )
        # 归还按实折数结算：释放原预留，改记实际折数；超计划也照记。
        conn.execute(
            "DELETE FROM hinge_fold_ledger WHERE loan_order_id=%s AND side=%s AND entry_type='reserve'",
            (order_id, side),
        )
        conn.execute(
            """INSERT INTO hinge_fold_ledger(edition_id,side,loan_order_id,entry_type,folds)
               VALUES (%s,%s,%s,'settle',%s)""",
            (order["edition_id"], side, order_id, actual),
        )

    settled_sides = already | set(sides)
    new_status = "returned" if settled_sides == {"left", "right"} else "loaned"
    # 超计划备注基于全部已归还记录累计，避免分侧归还时互相覆盖
    over_plan = []
    for r in conn.execute(
        "SELECT side, actual_folds FROM loan_returns WHERE loan_order_id=%s ORDER BY side", (order_id,)
    ).fetchall():
        if r["actual_folds"] > order["planned_folds"]:
            over_plan.append(f"{r['side']} 实折 {r['actual_folds']} 超出计划 {order['planned_folds']}")
    conn.execute(
        "UPDATE loan_orders SET status=%s, decision_note=%s, updated_at=now() WHERE id=%s",
        (new_status, "；".join(over_plan), order_id),
    )
    return True, describe(conn, order_id)


def retry_order(conn, order_id):
    """缓借单重新试借：按当前两侧余量重新评估，不重复扣预留。"""
    order = _get_order(conn, order_id, lock=True)
    if order["status"] != "deferred":
        raise DomainError(409, "Only a deferred loan order can be retried")
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                 (f"loan:{order['accession']}",))
    edition = _current_edition(conn, order["accession"], lock=True)
    snapshots = _snapshots(conn, edition["id"])
    reasons = _evaluate(snapshots, order["planned_folds"])
    if reasons:
        conn.execute(
            "UPDATE loan_orders SET decision_note=%s, updated_at=now() WHERE id=%s",
            ("；".join(reasons), order_id),
        )
        return describe(conn, order_id)
    conn.execute(
        "UPDATE loan_orders SET edition_id=%s, status='reserved', decision_note='', updated_at=now() WHERE id=%s",
        (edition["id"], order_id),
    )
    for side in ("left", "right"):
        conn.execute(
            """INSERT INTO hinge_fold_ledger(edition_id,side,loan_order_id,entry_type,folds)
               VALUES (%s,%s,%s,'reserve',%s)""",
            (edition["id"], side, order_id, order["planned_folds"]),
        )
    return describe(conn, order_id)


def switch_hinge(conn, accession, replaced_side, body, actor_id):
    """返库换一侧：开新版次承接该 accession，已折留给旧铰，待借预留转给新铰。"""
    if replaced_side not in ("left", "right"):
        raise DomainError(409, "Side must be left or right")
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"loan:{accession}",))
    old = _current_edition(conn, accession, lock=True)

    loaned = conn.execute(
        "SELECT id FROM loan_orders WHERE accession=%s AND status='loaned' LIMIT 1", (accession,)
    ).fetchone()
    if loaned is not None:
        raise DomainError(409, "An order is still on loan; return it before switching the hinge")

    open_orders = conn.execute(
        "SELECT * FROM loan_orders WHERE accession=%s AND status IN ('reserved','deferred') ORDER BY id FOR UPDATE",
        (accession,),
    ).fetchall()

    new = conn.execute(
        """INSERT INTO screen_editions(accession,edition,workshop,construction,opened_by)
           VALUES (%s,%s,%s,%s,%s) RETURNING *""",
        (accession, old["edition"] + 1, body.workshop.strip(), old["construction"], actor_id),
    ).fetchone()

    # 换侧携带：把旧铰（同纸族、同基谱）的容量上限带到新铰；
    # 已折台账留在旧铰，新铰从 0 折起算
    old_snapshots = _snapshots(conn, old["id"])
    for snap in old_snapshots:
        if snap["estimable"]:
            conn.execute(
                """INSERT INTO hinge_capacity_snapshots
                   (edition_id,side,source_edition_id,total_allowed_folds,measured_folds)
                   VALUES (%s,%s,%s,%s,0)""",
                (new["id"], snap["side"], old["id"], snap["total_allowed_folds"]),
            )

    # 待借单整体转到新版次：先清掉旧铰上的预留，再按新铰余量逐单重评。
    for order in open_orders:
        conn.execute(
            "DELETE FROM hinge_fold_ledger WHERE loan_order_id=%s AND entry_type='reserve'",
            (order["id"],),
        )
        conn.execute(
            "UPDATE loan_orders SET edition_id=%s, updated_at=now() WHERE id=%s",
            (new["id"], order["id"]),
        )

    results = []
    for order in open_orders:
        snapshots = _snapshots(conn, new["id"])
        reasons = _evaluate(snapshots, order["planned_folds"])
        if reasons:
            conn.execute(
                "UPDATE loan_orders SET status='deferred', decision_note=%s, updated_at=now() WHERE id=%s",
                ("换侧后" + "；".join(reasons), order["id"]),
            )
            results.append({"order_id": order["id"], "code": order["code"],
                            "status": "deferred", "decision_note": "换侧后" + "；".join(reasons)})
        else:
            conn.execute(
                "UPDATE loan_orders SET status='reserved', decision_note='', updated_at=now() WHERE id=%s",
                (order["id"],),
            )
            for side in ("left", "right"):
                conn.execute(
                    """INSERT INTO hinge_fold_ledger(edition_id,side,loan_order_id,entry_type,folds)
                       VALUES (%s,%s,%s,'reserve',%s)""",
                    (new["id"], side, order["id"], order["planned_folds"]),
                )
            results.append({"order_id": order["id"], "code": order["code"], "status": "reserved",
                            "decision_note": ""})

    return {"accession": accession, "old_edition_id": old["id"],
            "new_edition_id": new["id"], "replaced_side": replaced_side,
            "migrated_orders": results, "hinges": _snapshots(conn, new["id"])}
