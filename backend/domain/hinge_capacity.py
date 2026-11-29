"""纸铰折数容量估算。

同一纸族（construction）的参考力谱固定拟合同一组 NMF 基谱；同一物理纸铰
在各折弯循环上的试条经该基谱重建后取峰力，按循环做线性退化拟合，求峰力
跌破停折线的循环，即该铰可承受的总折数。估算不成立时返回 estimable=False，
借展单只能缓借。
"""
import numpy as np

from domain import bend_model

MIN_POINTS = 2


def latest_study(conn, edition_id):
    """该版次最近一组成功的左右配对重建，作为两侧共用的估算依据。"""
    return conn.execute(
        """SELECT bend_studies.id AS study_id, jobs.payload AS payload
           FROM bend_studies
           JOIN jobs ON jobs.id = bend_studies.job_id
           WHERE bend_studies.edition_id = %s AND jobs.status = 'succeeded'
           ORDER BY bend_studies.id DESC LIMIT 1""",
        (edition_id,),
    ).fetchone()


def _stop_force(conn, construction):
    row = conn.execute(
        "SELECT stop_force FROM fold_stop_lines WHERE construction=%s", (construction,)
    ).fetchone()
    return None if row is None else float(row["stop_force"])


def _peak_series(conn, edition_id, side, model):
    coupons = conn.execute(
        """SELECT code, cycle, resistance FROM bend_coupons
           WHERE edition_id=%s AND side=%s ORDER BY cycle""",
        (edition_id, side),
    ).fetchall()
    if len(coupons) < MIN_POINTS:
        return None, "同一纸铰至少需要两个循环的试条才能外推峰力退化"
    signals = np.asarray([c["resistance"] for c in coupons], dtype=float)
    rebuilt = model.inverse_transform(model.transform(signals))
    series = [
        {"coupon_code": c["code"], "cycle": c["cycle"],
         "peak_force": round(float(np.max(rebuilt[i])), 6)}
        for i, c in enumerate(coupons)
    ]
    return series, ""


def estimate_hinge(conn, edition_id, side, *, study=None, model=None,
                   construction=None, stop_force=None):
    edition = conn.execute("SELECT construction FROM screen_editions WHERE id=%s", (edition_id,)).fetchone()
    if edition is None:
        return {"estimable": False, "reason": "版次不存在"}
    construction = construction or edition["construction"]
    if stop_force is None:
        stop_force = _stop_force(conn, construction)
    if stop_force is None:
        return {"estimable": False, "reason": "纸族停折线尚未配置"}

    if study is None:
        study = latest_study(conn, edition_id)
    if study is None:
        # 换侧后的新铰尚无实测重建：沿用旧铰携带过来的同基谱估算口径
        carried = conn.execute(
            "SELECT * FROM hinge_capacity_snapshots WHERE edition_id=%s AND side=%s",
            (edition_id, side),
        ).fetchone()
        if carried is not None:
            return {
                "estimable": True,
                "carried_from_edition_id": carried["source_edition_id"],
                "stop_force": stop_force,
                "total_allowed_folds": carried["total_allowed_folds"],
                "measured_folds": carried["measured_folds"],
                "peak_series": [],
            }
        return {"estimable": False, "reason": "该版次没有成功的左右配对重建可作估算依据"}
    refs = study["payload"]["references"]
    reference = [
        row["resistance"] for row in conn.execute(
            "SELECT resistance FROM reference_bend_profiles WHERE code=ANY(%s) ORDER BY code", (refs,)
        ).fetchall()
    ]
    if len(reference) < 10:
        return {"estimable": False, "reason": "锁定的参考谱已不足十条，无法重建同一基谱"}
    # 同一纸铰两侧共用同一基谱：模型由调用方拟合一次后传入
    if model is None:
        model = bend_model.fit_model(reference)

    series, problem = _peak_series(conn, edition_id, side, model)
    if series is None:
        return {"estimable": False, "reason": problem,
                "study_id": study["study_id"], "reference_size": len(reference)}

    cycles = np.asarray([p["cycle"] for p in series], dtype=float)
    peaks = np.asarray([p["peak_force"] for p in series], dtype=float)
    slope, intercept = np.polyfit(cycles, peaks, 1)
    if slope >= 0:
        return {"estimable": False, "reason": "峰力未随循环退化，无法外推停折点",
                "study_id": study["study_id"], "reference_size": len(reference),
                "reference_codes": refs, "peak_series": series,
                "slope": round(float(slope), 6), "intercept": round(float(intercept), 6)}
    crossing = (stop_force - intercept) / slope
    measured_folds = int(cycles.max())
    total_allowed = int(np.floor(crossing))
    if crossing <= measured_folds:
        return {"estimable": False, "reason": "停折点不晚于最新实测循环，该铰折数容量已耗尽",
                "study_id": study["study_id"], "reference_size": len(reference),
                "reference_codes": refs, "peak_series": series,
                "slope": round(float(slope), 6), "intercept": round(float(intercept), 6),
                "stop_force": stop_force, "crossing_cycle": round(float(crossing), 6),
                "measured_folds": measured_folds}
    return {
        "estimable": True,
        "study_id": study["study_id"],
        "reference_size": len(reference),
        "reference_codes": refs,
        "peak_series": series,
        "slope": round(float(slope), 6),
        "intercept": round(float(intercept), 6),
        "stop_force": stop_force,
        "crossing_cycle": round(float(crossing), 6),
        "measured_folds": measured_folds,
        "total_allowed_folds": total_allowed,
    }


def ledger_totals(conn, edition_id, side):
    row = conn.execute(
        """SELECT
                 COALESCE(SUM(folds) FILTER (WHERE entry_type='settle'), 0) AS settled,
                 COALESCE(SUM(folds) FILTER (WHERE entry_type='reserve'), 0) AS reserved
           FROM hinge_fold_ledger WHERE edition_id=%s AND side=%s""",
        (edition_id, side),
    ).fetchone()
    return {"settled_folds": int(row["settled"]), "reserved_folds": int(row["reserved"])}


def hinge_snapshot(conn, edition_id, side, *, study=None, model=None):
    """估算 + 台账，组成单侧容量快照。"""
    estimate = estimate_hinge(conn, edition_id, side, study=study, model=model)
    totals = ledger_totals(conn, edition_id, side)
    snapshot = {"side": side, **totals, **estimate}
    if estimate["estimable"]:
        used = max(estimate["measured_folds"], totals["settled_folds"])
        snapshot["used_folds"] = used
        snapshot["available_folds"] = estimate["total_allowed_folds"] - used - totals["reserved_folds"]
    else:
        snapshot["used_folds"] = max(totals["settled_folds"], 0)
        snapshot["available_folds"] = None
    return snapshot


def edition_snapshots(conn, edition_id):
    """同一版次左右两侧：共用一次研究依据与同一组拟合基谱。"""
    study = latest_study(conn, edition_id)
    model = None
    if study is not None:
        refs = study["payload"]["references"]
        reference = [
            row["resistance"] for row in conn.execute(
                "SELECT resistance FROM reference_bend_profiles WHERE code=ANY(%s) ORDER BY code",
                (refs,),
            ).fetchall()
        ]
        if len(reference) >= 10:
            model = bend_model.fit_model(reference)
    return [hinge_snapshot(conn, edition_id, side, study=study, model=model)
            for side in ("left", "right")]