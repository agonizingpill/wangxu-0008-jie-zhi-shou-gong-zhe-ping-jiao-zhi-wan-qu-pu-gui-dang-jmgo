import os

os.environ.setdefault("DATABASE_URL", "postgresql://wangxu@127.0.0.1:17927/wangxu")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-0008")
os.environ.setdefault("JWT_SECRET", "local-demo-change-this-jwt-key-at-deployment")
os.environ.setdefault("SEED_DEMO", "false")

import pytest
from fastapi.testclient import TestClient

from main import app


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _cleanup_test_accessions():
    """每个用例前后清掉 LOANT 开头的测试标的，保证可重复运行。"""
    from core.db import transaction

    def purge():
        with transaction() as conn:
            conn.execute(
                """
                DELETE FROM hinge_fold_ledger l
                USING screen_editions e
                WHERE l.edition_id = e.id AND e.accession LIKE 'LOANT%'""")
            conn.execute(
                """
                DELETE FROM hinge_capacity_snapshots s
                USING screen_editions e
                WHERE s.edition_id = e.id AND e.accession LIKE 'LOANT%'""")
            conn.execute(
                """
                DELETE FROM loan_returns r
                USING loan_orders o
                WHERE r.loan_order_id = o.id AND o.accession LIKE 'LOANT%'""")
            conn.execute("DELETE FROM loan_orders WHERE accession LIKE 'LOANT%'")
            conn.execute(
                """
                DELETE FROM bend_reconstruction br
                USING bend_studies s, screen_editions e
                WHERE br.study_id = s.id AND s.edition_id = e.id AND e.accession LIKE 'LOANT%'""")
            conn.execute(
                """
                DELETE FROM bend_studies s
                USING screen_editions e
                WHERE s.edition_id = e.id AND e.accession LIKE 'LOANT%'""")
            conn.execute(
                """
                DELETE FROM jobs j
                USING screen_editions e
                WHERE j.kind = 'screen-hinge-nmf'
                  AND (j.payload->>'edition_id')::bigint = e.id AND e.accession LIKE 'LOANT%'""")
            conn.execute(
                """
                DELETE FROM bend_coupons c
                USING screen_editions e
                WHERE c.edition_id = e.id AND e.accession LIKE 'LOANT%'""")
            conn.execute("DELETE FROM screen_editions WHERE accession LIKE 'LOANT%'")

    purge()
    yield
    purge()


def _login(client, username, password):
    resp = client.post("/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


@pytest.fixture(scope="session")
def admin_token(client):
    return _login(client, "admin", "admin-wangxu-demo")


@pytest.fixture(scope="session")
def operator_token(client):
    return _login(client, "operator", "operator-wangxu-demo")


@pytest.fixture(scope="session")
def viewer_token(client):
    return _login(client, "viewer", "viewer-wangxu-demo")


@pytest.fixture
def auth(operator_token, admin_token, viewer_token):
    return {
        "operator": {"Authorization": f"Bearer {operator_token}"},
        "admin": {"Authorization": f"Bearer {admin_token}"},
        "viewer": {"Authorization": f"Bearer {viewer_token}"},
    }
