from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from core.access import allow
from core.db import transaction
from domain import loans
from domain.schemas import HingeSwitchInput, LoanRequest, LoanReturnInput, StopLineInput

router = APIRouter(tags=["借展单与折数额度"])


def _replayed(detail):
    return JSONResponse(status_code=200, content=jsonable_encoder(detail))


@router.get("/accessions/{accession}/loan-capacity")
def capacity(accession: str, _=Depends(allow())):
    """按借展标的查两侧纸铰的估算与扣还依据（台账）。"""
    with transaction() as conn:
        return loans.preview(conn, accession)


@router.post("/loan-orders", status_code=201)
def submit(body: LoanRequest, actor=Depends(allow("operator", "admin"))):
    """两单同时提交也各自串行加锁，两侧余量都够才接单，估不出就缓借。"""
    with transaction() as conn:
        created, detail = loans.submit(conn, body, actor["id"])
    return detail if created else _replayed(detail)


@router.get("/loan-orders")
def list_orders(accession: str | None = None, _=Depends(allow())):
    with transaction() as conn:
        return loans.list_orders(conn, accession)


@router.get("/loan-orders/{order_id}")
def order_detail(order_id: int, _=Depends(allow())):
    with transaction() as conn:
        return loans.describe(conn, order_id)


@router.post("/loan-orders/{order_id}/dispatch", status_code=200)
def dispatch(order_id: int, _=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return loans.dispatch(conn, order_id)


@router.post("/loan-orders/{order_id}/returns", status_code=201)
def settle(order_id: int, body: LoanReturnInput, actor=Depends(allow("operator", "admin"))):
    """归还按实折数结算，超计划也照记；幂等键重试不重复扣。"""
    with transaction() as conn:
        applied, detail = loans.settle_return(conn, order_id, body, actor["id"])
    return detail if applied else _replayed(detail)


@router.post("/loan-orders/{order_id}/retry", status_code=200)
def retry_deferred(order_id: int, _=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return loans.retry_order(conn, order_id)


@router.post("/accessions/{accession}/hinges/{side}/switch", status_code=201)
def switch(accession: str, side: str, body: HingeSwitchInput, actor=Depends(allow("admin"))):
    """返库换一侧：已折留给旧铰，待借单预留转给新铰，余量不够就缓借。"""
    with transaction() as conn:
        return loans.switch_hinge(conn, accession, side, body, actor["id"])


@router.get("/fold-stop-lines")
def stop_lines(_=Depends(allow())):
    with transaction() as conn:
        return {"stop_lines": conn.execute(
            "SELECT * FROM fold_stop_lines ORDER BY construction").fetchall()}


@router.put("/fold-stop-lines", status_code=200)
def set_stop_line(body: StopLineInput, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return conn.execute(
            """INSERT INTO fold_stop_lines(construction,stop_force,updated_by)
               VALUES (%s,%s,%s)
               ON CONFLICT (construction) DO UPDATE
                 SET stop_force=EXCLUDED.stop_force, updated_by=EXCLUDED.updated_by,
                     updated_at=now()
               RETURNING *""",
            (body.construction, body.stop_force, actor["id"]),
        ).fetchone()
