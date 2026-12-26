"""FastAPI server exposing the operational ontology graph, conflict queue, and writebacks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ontofusion.graph import OntologyGraph
from ontofusion.models import ConflictStatus, WritebackPlanRequest
from ontofusion.pipeline import run_fusion_pipeline
from ontofusion.writeback import (
    apply_writeback_plan,
    create_writeback_plan,
    rollback_writeback_plan,
)


class ConflictResolveRequest(BaseModel):
    status: ConflictStatus = ConflictStatus.RESOLVED
    note: str
    actor: str = "ops_analyst"


class ActorRequest(BaseModel):
    actor: str = "ops_analyst"


def create_app(
    db_path: str | Path = "data/ontofusion.db",
    web_dist: str | Path | None = None,
) -> FastAPI:
    app = FastAPI(title="Operational Ontology Fusion", version="0.1.0")
    graph = OntologyGraph(db_path=db_path)
    app.state.graph = graph

    if not graph.list_objects(limit=1):
        run_fusion_pipeline(graph)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/summary")
    def summary() -> dict[str, Any]:
        return graph.get_summary()

    @app.get("/api/objects")
    def list_objects(
        object_type: str | None = Query(default=None),
        q: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        return [
            o.model_dump() for o in graph.list_objects(object_type=object_type, q=q, limit=limit)
        ]

    @app.get("/api/objects/{object_id}")
    def get_object(object_id: str) -> dict[str, Any]:
        detail = graph.get_object_detail(object_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Object not found: {object_id}")
        return detail

    @app.get("/api/graph")
    def get_graph(limit: int = Query(default=250, ge=1, le=1000)) -> dict[str, Any]:
        objs = graph.list_objects(limit=limit)
        obj_ids = {o.object_id for o in objs}
        links = [
            lnk.model_dump()
            for lnk in graph.list_all_links(limit=limit * 3)
            if lnk.source_id in obj_ids and lnk.target_id in obj_ids
        ]
        return {"nodes": [o.model_dump() for o in objs], "edges": links}

    @app.get("/api/quarantine")
    def list_quarantine() -> list[dict[str, Any]]:
        return [q.model_dump() for q in graph.list_quarantine()]

    @app.get("/api/drift")
    def list_drift() -> list[dict[str, Any]]:
        return [d.model_dump() for d in graph.list_drift_issues()]

    @app.get("/api/conflicts")
    def list_conflicts(status: str | None = Query(default=None)) -> list[dict[str, Any]]:
        return [c.model_dump() for c in graph.list_conflicts(status=status)]

    @app.post("/api/conflicts/{conflict_id}/resolve")
    def resolve_conflict(conflict_id: str, body: ConflictResolveRequest) -> dict[str, Any]:
        item = graph.resolve_conflict(conflict_id, body.status, body.note, actor=body.actor)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Conflict not found: {conflict_id}")
        return item.model_dump()

    @app.get("/api/writebacks")
    def list_writebacks() -> list[dict[str, Any]]:
        return [p.model_dump() for p in graph.list_writeback_plans()]

    @app.post("/api/writebacks/plan")
    def plan_writeback(req: WritebackPlanRequest) -> dict[str, Any]:
        try:
            plan = create_writeback_plan(graph, req.action_type, req.params, actor=req.actor)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return plan.model_dump()

    @app.post("/api/writebacks/{plan_id}/apply")
    def apply_writeback(plan_id: str, body: ActorRequest | None = None) -> dict[str, Any]:
        try:
            plan = apply_writeback_plan(
                graph, plan_id, actor=(body.actor if body else "ops_analyst")
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return plan.model_dump()

    @app.post("/api/writebacks/{plan_id}/rollback")
    def rollback_writeback(plan_id: str, body: ActorRequest | None = None) -> dict[str, Any]:
        try:
            plan = rollback_writeback_plan(
                graph, plan_id, actor=(body.actor if body else "ops_analyst")
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return plan.model_dump()

    @app.get("/api/audit")
    def list_audit(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        chain_ok, total = graph.verify_audit_chain()
        return {
            "chain_valid": chain_ok,
            "total_entries": total,
            "entries": [a.model_dump() for a in graph.list_audit(limit=limit)],
        }

    @app.post("/api/pipeline/run")
    def rerun_pipeline() -> dict[str, Any]:
        return run_fusion_pipeline(graph, reset=True).model_dump()

    # Serve built Vite frontend if present
    dist_path = Path(web_dist) if web_dist else Path(__file__).resolve().parents[2] / "web" / "dist"
    if dist_path.exists() and (dist_path / "index.html").exists():
        assets_dir = dist_path / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = (dist_path / full_path).resolve()
            if full_path and candidate.is_file() and dist_path.resolve() in candidate.parents:
                return FileResponse(str(candidate))
            return FileResponse(str(dist_path / "index.html"))

    return app
