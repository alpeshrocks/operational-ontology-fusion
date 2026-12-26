"""Tests for FastAPI endpoints."""

from pathlib import Path

from fastapi.testclient import TestClient

from ontofusion.api import create_app


def test_api_endpoints_end_to_end(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "test.db")
    client = TestClient(app)

    assert client.get("/api/health").json() == {"status": "ok"}

    summary = client.get("/api/summary").json()
    assert summary["object_counts"]["Account"] == 8
    assert summary["quarantine_count"] == 6
    assert summary["audit_chain_valid"] is True

    objs = client.get("/api/objects", params={"object_type": "Account"}).json()
    assert len(objs) == 8

    detail = client.get("/api/objects/ACC-001").json()
    assert detail["object"]["object_id"] == "ACC-001"
    assert len(detail["provenance"]) > 0
    assert client.get("/api/objects/NOPE-999").status_code == 404

    graph = client.get("/api/graph").json()
    assert len(graph["nodes"]) >= 30
    assert len(graph["edges"]) >= 30

    assert len(client.get("/api/quarantine").json()) == 6
    assert len(client.get("/api/drift").json()) >= 10
    conflicts = client.get("/api/conflicts", params={"status": "open"}).json()
    assert len(conflicts) >= 5

    cid = conflicts[0]["conflict_id"]
    res_c = client.post(
        f"/api/conflicts/{cid}/resolve",
        json={"status": "resolved", "note": "Verified in ERP"},
    )
    assert res_c.status_code == 200
    assert res_c.json()["status"] == "resolved"

    # Writeback plan -> apply -> rollback
    plan_resp = client.post(
        "/api/writebacks/plan",
        json={
            "action_type": "reconcile_invoice",
            "params": {"invoice_id": "INV-3005", "strategy": "use_line_sum"},
        },
    )
    assert plan_resp.status_code == 200
    plan_id = plan_resp.json()["plan_id"]

    apply_resp = client.post(f"/api/writebacks/{plan_id}/apply", json={"actor": "test"})
    assert apply_resp.status_code == 200
    assert apply_resp.json()["status"] == "applied"

    rb_resp = client.post(f"/api/writebacks/{plan_id}/rollback", json={"actor": "test"})
    assert rb_resp.status_code == 200
    assert rb_resp.json()["status"] == "rolled_back"

    bad_plan = client.post(
        "/api/writebacks/plan",
        json={"action_type": "reconcile_invoice", "params": {"invoice_id": "MISSING"}},
    )
    assert bad_plan.status_code == 400

    audit = client.get("/api/audit").json()
    assert audit["chain_valid"] is True
    assert audit["total_entries"] >= 4
