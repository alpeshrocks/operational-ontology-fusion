import { useEffect, useMemo, useState } from "react";
import type {
  AuditResponse,
  ConflictItem,
  DriftIssue,
  GraphData,
  ObjectDetail,
  ObjectType,
  OntologyObject,
  QuarantineRecord,
  Summary,
  WritebackPlan,
} from "./types";

type TabKey = "graph" | "provenance" | "conflicts" | "writeback";

const TYPE_ORDER: ObjectType[] = ["Account", "Order", "Shipment", "Invoice", "Ticket"];

const TYPE_BADGE: Record<ObjectType, string> = {
  Account: "badge-blue",
  Order: "badge-neutral",
  Shipment: "badge-green",
  Invoice: "badge-yellow",
  Ticket: "badge-red",
};

function fmtVal(val: unknown): string {
  if (val === null || val === undefined || val === "") return "—";
  if (typeof val === "object") return JSON.stringify(val);
  return String(val);
}

function severityBadge(sev: string): string {
  if (sev === "critical") return "badge badge-red";
  if (sev === "warning") return "badge badge-yellow";
  return "badge badge-blue";
}

function statusBadge(st: string): string {
  if (st === "applied" || st === "resolved") return "badge badge-green";
  if (st === "rolled_back" || st === "dismissed") return "badge badge-red";
  if (st === "planned" || st === "open") return "badge badge-yellow";
  return "badge badge-neutral";
}

async function apiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(body.detail || `Request failed (${res.status})`);
  }
  return (await res.json()) as T;
}

export function App() {
  const [tab, setTab] = useState<TabKey>("graph");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [graph, setGraph] = useState<GraphData>({ nodes: [], edges: [] });
  const [selectedId, setSelectedId] = useState<string>("ACC-001");
  const [detail, setDetail] = useState<ObjectDetail | null>(null);
  const [drift, setDrift] = useState<DriftIssue[]>([]);
  const [quarantine, setQuarantine] = useState<QuarantineRecord[]>([]);
  const [conflicts, setConflicts] = useState<ConflictItem[]>([]);
  const [writebacks, setWritebacks] = useState<WritebackPlan[]>([]);
  const [audit, setAudit] = useState<AuditResponse>({ chain_valid: true, total_entries: 0, entries: [] });
  const [typeFilter, setTypeFilter] = useState<string>("");
  const [search, setSearch] = useState<string>("");
  const [notice, setNotice] = useState<string>("");
  const [error, setError] = useState<string>("");

  // Writeback form state
  const [wbAction, setWbAction] = useState<WritebackPlan["action_type"]>("reconcile_invoice");
  const [wbInvoiceId, setWbInvoiceId] = useState<string>("INV-3003");
  const [wbStrategy, setWbStrategy] = useState<string>("use_line_sum");
  const [wbAccountId, setWbAccountId] = useState<string>("ACC-003");
  const [wbTargetId, setWbTargetId] = useState<string>("ACC-001");
  const [wbReason, setWbReason] = useState<string>("Wire payment confirmed by finance");

  async function refreshAll() {
    try {
      const [sum, g, dr, qr, cf, wb, au] = await Promise.all([
        apiJson<Summary>("/api/summary"),
        apiJson<GraphData>("/api/graph"),
        apiJson<DriftIssue[]>("/api/drift"),
        apiJson<QuarantineRecord[]>("/api/quarantine"),
        apiJson<ConflictItem[]>("/api/conflicts"),
        apiJson<WritebackPlan[]>("/api/writebacks"),
        apiJson<AuditResponse>("/api/audit"),
      ]);
      setSummary(sum);
      setGraph(g);
      setDrift(dr);
      setQuarantine(qr);
      setConflicts(cf);
      setWritebacks(wb);
      setAudit(au);
      if (g.nodes.length > 0 && !g.nodes.some((n) => n.object_id === selectedId)) {
        setSelectedId(g.nodes[0].object_id);
      }
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load ontology state");
    }
  }

  useEffect(() => {
    void refreshAll();
  }, []);

  useEffect(() => {
    if (!selectedId) return;
    let active = true;
    apiJson<ObjectDetail>(`/api/objects/${encodeURIComponent(selectedId)}`)
      .then((d) => {
        if (active) setDetail(d);
      })
      .catch(() => {
        if (active) setDetail(null);
      });
    return () => {
      active = false;
    };
  }, [selectedId, summary?.audit_entry_count]);

  const filteredObjects = useMemo(() => {
    const q = search.trim().toLowerCase();
    return graph.nodes.filter((n) => {
      if (typeFilter && n.object_type !== typeFilter) return false;
      if (!q) return true;
      return (
        n.object_id.toLowerCase().includes(q) ||
        n.label.toLowerCase().includes(q) ||
        JSON.stringify(n.properties).toLowerCase().includes(q)
      );
    });
  }, [graph.nodes, typeFilter, search]);

  const accounts = useMemo(
    () => graph.nodes.filter((n) => n.object_type === "Account" && n.status === "active"),
    [graph.nodes],
  );
  const invoices = useMemo(
    () => graph.nodes.filter((n) => n.object_type === "Invoice"),
    [graph.nodes],
  );

  // Layered SVG coordinates for graph explorer
  const layout = useMemo(() => {
    const colX: Record<ObjectType, number> = {
      Account: 90,
      Order: 270,
      Shipment: 460,
      Invoice: 630,
      Ticket: 800,
    };
    const grouped = new Map<ObjectType, OntologyObject[]>();
    TYPE_ORDER.forEach((t) => grouped.set(t, []));
    graph.nodes.forEach((n) => {
      const list = grouped.get(n.object_type);
      if (list) list.push(n);
    });
    const pos = new Map<string, { x: number; y: number; node: OntologyObject }>();
    let maxRows = 1;
    TYPE_ORDER.forEach((t) => {
      const list = grouped.get(t) || [];
      maxRows = Math.max(maxRows, list.length);
      list.forEach((node, idx) => {
        pos.set(node.object_id, { x: colX[t], y: 58 + idx * 52, node });
      });
    });
    return { pos, height: Math.max(320, maxRows * 52 + 64), width: 900, colX };
  }, [graph.nodes]);

  const connectedIds = useMemo(() => {
    const set = new Set<string>([selectedId]);
    graph.edges.forEach((e) => {
      if (e.source_id === selectedId) set.add(e.target_id);
      if (e.target_id === selectedId) set.add(e.source_id);
    });
    return set;
  }, [graph.edges, selectedId]);

  async function handleRebuild() {
    setError("");
    try {
      await apiJson("/api/pipeline/run", { method: "POST" });
      setNotice("Pipeline re-ran cleanly across all 4 synthetic sources.");
      await refreshAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Pipeline rebuild failed");
    }
  }

  async function handleResolveConflict(id: string, status: "resolved" | "dismissed") {
    try {
      await apiJson(`/api/conflicts/${encodeURIComponent(id)}/resolve`, {
        method: "POST",
        body: JSON.stringify({ status, note: `Marked ${status} in console` }),
      });
      setNotice(`Conflict ${id} marked ${status}.`);
      await refreshAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Conflict update failed");
    }
  }

  async function handleCreatePlan() {
    setError("");
    const params: Record<string, unknown> =
      wbAction === "reconcile_invoice"
        ? { invoice_id: wbInvoiceId, strategy: wbStrategy, note: wbReason }
        : wbAction === "release_credit_hold"
          ? { account_id: wbAccountId, reason: wbReason }
          : { source_account_id: wbAccountId, target_account_id: wbTargetId };
    try {
      const plan = await apiJson<WritebackPlan>("/api/writebacks/plan", {
        method: "POST",
        body: JSON.stringify({ action_type: wbAction, params }),
      });
      setNotice(`Dry-run plan ${plan.plan_id} created. Review blast radius and diff before apply.`);
      await refreshAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to plan writeback");
    }
  }

  async function handlePlanAction(planId: string, verb: "apply" | "rollback") {
    setError("");
    try {
      await apiJson(`/api/writebacks/${encodeURIComponent(planId)}/${verb}`, {
        method: "POST",
        body: JSON.stringify({ actor: "console_analyst" }),
      });
      setNotice(`Plan ${planId} ${verb === "apply" ? "applied" : "rolled back"}.`);
      await refreshAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : `Failed to ${verb} plan`);
    }
  }

  const totalObjects = summary
    ? Object.values(summary.object_counts).reduce((a, b) => a + b, 0)
    : 0;

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <h1>Meridian Supply Ontology</h1>
          <p>
            Fused operational graph, schema-drift firewall, field-level provenance, and reversible writebacks.
          </p>
        </div>
        <div className="actions-row">
          <button className="btn" onClick={() => void refreshAll()}>
            Refresh
          </button>
          <button className="btn btn-primary" onClick={() => void handleRebuild()}>
            Re-run Fusion
          </button>
        </div>
      </header>

      {error && <div className="notice notice-err">{error}</div>}
      {notice && !error && <div className="notice">{notice}</div>}

      <section className="kpis">
        <div className="kpi">
          <div className="label">Active Objects</div>
          <div className="value">{totalObjects}</div>
          <div className="sub">{summary?.link_count ?? 0} typed links</div>
        </div>
        <div className="kpi">
          <div className="label">Order Exposure</div>
          <div className="value">
            ${summary ? summary.total_order_exposure_usd.toLocaleString() : "0"}
          </div>
          <div className="sub">clean ERP orders</div>
        </div>
        <div className="kpi">
          <div className="label">Quarantined</div>
          <div className="value">{summary?.quarantine_count ?? 0}</div>
          <div className="sub">{summary?.drift_issue_count ?? 0} drift issues</div>
        </div>
        <div className="kpi">
          <div className="label">Open Conflicts</div>
          <div className="value">{summary?.open_conflict_count ?? 0}</div>
          <div className="sub">{summary?.total_conflict_count ?? 0} total logged</div>
        </div>
        <div className="kpi">
          <div className="label">Audit Chain</div>
          <div className="value">{summary?.audit_chain_valid ? "Valid" : "Broken"}</div>
          <div className="sub">{summary?.audit_entry_count ?? 0} hashed entries</div>
        </div>
      </section>

      <nav className="tabs">
        <button className={`tab ${tab === "graph" ? "active" : ""}`} onClick={() => setTab("graph")}>
          Object Graph
        </button>
        <button
          className={`tab ${tab === "provenance" ? "active" : ""}`}
          onClick={() => setTab("provenance")}
        >
          Provenance &amp; Firewall ({quarantine.length + drift.length})
        </button>
        <button
          className={`tab ${tab === "conflicts" ? "active" : ""}`}
          onClick={() => setTab("conflicts")}
        >
          Conflict Queue ({summary?.open_conflict_count ?? 0})
        </button>
        <button
          className={`tab ${tab === "writeback" ? "active" : ""}`}
          onClick={() => setTab("writeback")}
        >
          Writebacks &amp; Audit ({writebacks.length})
        </button>
      </nav>

      {tab === "graph" && (
        <div className="grid-2">
          <div>
            <div className="card">
              <h2>Ontology Graph Explorer</h2>
              <div className="graph-box">
                <svg viewBox={`0 0 ${layout.width} ${layout.height}`} width="100%">
                  {TYPE_ORDER.map((t) => (
                    <text
                      key={t}
                      x={layout.colX[t]}
                      y={24}
                      textAnchor="middle"
                      fontSize="10.5"
                      fontFamily="var(--mono)"
                      fill="#787774"
                    >
                      {t.toUpperCase()}
                    </text>
                  ))}
                  {graph.edges.map((e) => {
                    const s = layout.pos.get(e.source_id);
                    const t = layout.pos.get(e.target_id);
                    if (!s || !t) return null;
                    const highlight = e.source_id === selectedId || e.target_id === selectedId;
                    return (
                      <line
                        key={e.link_id}
                        x1={s.x}
                        y1={s.y}
                        x2={t.x}
                        y2={t.y}
                        stroke={highlight ? "#111111" : "#dadad7"}
                        strokeWidth={highlight ? 1.8 : 1}
                        opacity={highlight ? 0.95 : 0.6}
                      />
                    );
                  })}
                  {Array.from(layout.pos.values()).map(({ x, y, node }) => {
                    const isSel = node.object_id === selectedId;
                    const isDim = !connectedIds.has(node.object_id);
                    return (
                      <g
                        key={node.object_id}
                        transform={`translate(${x - 62}, ${y - 16})`}
                        onClick={() => setSelectedId(node.object_id)}
                        style={{ cursor: "pointer", opacity: isDim ? 0.45 : 1 }}
                      >
                        <rect
                          width={124}
                          height={32}
                          rx={5}
                          fill={isSel ? "#111111" : "#ffffff"}
                          stroke={isSel ? "#111111" : "#d8d8d4"}
                          strokeWidth={1}
                        />
                        <text
                          x={8}
                          y={13}
                          fontSize="9.5"
                          fontFamily="var(--mono)"
                          fill={isSel ? "#d7d7d4" : "#787774"}
                        >
                          {node.object_id}
                        </text>
                        <text
                          x={8}
                          y={25}
                          fontSize="10.5"
                          fontFamily="var(--sans)"
                          fill={isSel ? "#ffffff" : "#111111"}
                        >
                          {node.label.slice(0, 17)}
                        </text>
                      </g>
                    );
                  })}
                </svg>
              </div>
            </div>

            <div className="card">
              <h2>Objects</h2>
              <div className="toolbar">
                <input
                  className="input"
                  placeholder="Filter by ID, name, or field"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
                <select
                  className="select"
                  value={typeFilter}
                  onChange={(e) => setTypeFilter(e.target.value)}
                >
                  <option value="">All types</option>
                  {TYPE_ORDER.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
              </div>
              <table className="table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Type</th>
                    <th>Label</th>
                    <th>Sources</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredObjects.map((o) => (
                    <tr
                      key={o.object_id}
                      className={`clickable ${o.object_id === selectedId ? "selected" : ""}`}
                      onClick={() => setSelectedId(o.object_id)}
                    >
                      <td className="mono">{o.object_id}</td>
                      <td>
                        <span className={`badge ${TYPE_BADGE[o.object_type]}`}>
                          {o.object_type}
                        </span>
                      </td>
                      <td>{o.label}</td>
                      <td className="mono">{Object.keys(o.source_keys).join(", ")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <aside className="card">
            <h2>Object Inspector</h2>
            {!detail ? (
              <p className="muted">Select a node to inspect fields, provenance, and links.</p>
            ) : (
              <>
                <div className="actions-row" style={{ marginBottom: 10 }}>
                  <span className={`badge ${TYPE_BADGE[detail.object.object_type]}`}>
                    {detail.object.object_type}
                  </span>
                  <span className="mono">{detail.object.object_id}</span>
                  <span className="badge badge-neutral">{detail.object.status}</span>
                </div>
                <p style={{ margin: "0 0 12px", fontWeight: 500, color: "var(--ink)" }}>
                  {detail.object.label}
                </p>

                <h3>Properties</h3>
                <table className="table">
                  <tbody>
                    {Object.entries(detail.object.properties).map(([k, v]) => (
                      <tr key={k}>
                        <td className="mono muted">{k}</td>
                        <td className="mono">{fmtVal(v)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>

                <h3>Field Provenance</h3>
                <table className="table">
                  <thead>
                    <tr>
                      <th>Field</th>
                      <th>Value</th>
                      <th>Source</th>
                      <th>Rule</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.provenance.map((p, idx) => (
                      <tr key={`${p.field}-${p.source_record_id}-${idx}`}>
                        <td className="mono">{p.field}</td>
                        <td className="mono">
                          {fmtVal(p.value)}{" "}
                          {p.is_winner ? (
                            <span className="badge badge-green">win</span>
                          ) : (
                            <span className="badge badge-neutral">alt</span>
                          )}
                        </td>
                        <td className="mono">{p.source_system}:{p.source_record_id}</td>
                        <td className="mono muted">{p.survivorship_rule}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>

                <h3>Linked Neighbors ({detail.neighbors.length})</h3>
                <div className="actions-row">
                  {detail.neighbors.map((n) => (
                    <button
                      key={n.object_id}
                      className="btn mono"
                      onClick={() => setSelectedId(n.object_id)}
                    >
                      {n.object_id}
                    </button>
                  ))}
                </div>
              </>
            )}
          </aside>
        </div>
      )}

      {tab === "provenance" && (
        <div className="grid-2">
          <div className="card">
            <h2>Quarantined Records ({quarantine.length})</h2>
            <p className="muted" style={{ marginTop: 0 }}>
              Hard-corrupt rows blocked by the ingestion firewall before entering the ontology graph.
            </p>
            <table className="table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Feed</th>
                  <th>Fault</th>
                  <th>Reason</th>
                </tr>
              </thead>
              <tbody>
                {quarantine.map((q) => (
                  <tr key={q.quarantine_id}>
                    <td className="mono">{q.source_record_id}</td>
                    <td className="mono">{q.feed_name}</td>
                    <td>
                      <span className="badge badge-red">{q.fault_code}</span>
                    </td>
                    <td>{q.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="card">
            <h2>Schema-Drift &amp; Quality Issues ({drift.length})</h2>
            <table className="table">
              <thead>
                <tr>
                  <th>Severity</th>
                  <th>Code</th>
                  <th>Message</th>
                </tr>
              </thead>
              <tbody>
                {drift.map((d) => (
                  <tr key={d.issue_id}>
                    <td>
                      <span className={severityBadge(d.severity)}>{d.severity}</span>
                    </td>
                    <td className="mono">{d.fault_code}</td>
                    <td>{d.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "conflicts" && (
        <div className="card">
          <h2>Cross-Source Conflict Queue</h2>
          <table className="table">
            <thead>
              <tr>
                <th>ID</th>
                <th>Type</th>
                <th>Status</th>
                <th>Summary</th>
                <th>Objects</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {conflicts.map((c) => (
                <tr key={c.conflict_id}>
                  <td className="mono">{c.conflict_id}</td>
                  <td>
                    <span className="badge badge-neutral">{c.conflict_type}</span>
                  </td>
                  <td>
                    <span className={statusBadge(c.status)}>{c.status}</span>
                  </td>
                  <td>{c.summary}</td>
                  <td className="mono">
                    {c.object_ids.map((oid) => (
                      <button
                        key={oid}
                        className="btn mono"
                        style={{ padding: "2px 6px", marginRight: 4 }}
                        onClick={() => {
                          setSelectedId(oid);
                          setTab("graph");
                        }}
                      >
                        {oid}
                      </button>
                    ))}
                  </td>
                  <td>
                    {c.status === "open" ? (
                      <div className="actions-row">
                        <button
                          className="btn"
                          onClick={() => void handleResolveConflict(c.conflict_id, "resolved")}
                        >
                          Resolve
                        </button>
                        <button
                          className="btn"
                          onClick={() => void handleResolveConflict(c.conflict_id, "dismissed")}
                        >
                          Dismiss
                        </button>
                      </div>
                    ) : (
                      <span className="muted mono">{c.resolution_note || "closed"}</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === "writeback" && (
        <div>
          <div className="card">
            <h2>Typed Writeback Planner (Dry-Run Diff)</h2>
            <div className="form-grid">
              <div className="field">
                <label>Action Type</label>
                <select
                  className="select"
                  value={wbAction}
                  onChange={(e) => setWbAction(e.target.value as WritebackPlan["action_type"])}
                >
                  <option value="reconcile_invoice">reconcile_invoice</option>
                  <option value="release_credit_hold">release_credit_hold</option>
                  <option value="merge_accounts">merge_accounts</option>
                </select>
              </div>
              {wbAction === "reconcile_invoice" && (
                <>
                  <div className="field">
                    <label>Invoice ID</label>
                    <select
                      className="select"
                      value={wbInvoiceId}
                      onChange={(e) => setWbInvoiceId(e.target.value)}
                    >
                      {invoices.map((i) => (
                        <option key={i.object_id} value={i.object_id}>
                          {i.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="field">
                    <label>Strategy</label>
                    <select
                      className="select"
                      value={wbStrategy}
                      onChange={(e) => setWbStrategy(e.target.value)}
                    >
                      <option value="use_line_sum">use_line_sum</option>
                      <option value="use_po_amount">use_po_amount</option>
                      <option value="flag_dispute">flag_dispute</option>
                    </select>
                  </div>
                </>
              )}
              {wbAction === "release_credit_hold" && (
                <>
                  <div className="field">
                    <label>Account</label>
                    <select
                      className="select"
                      value={wbAccountId}
                      onChange={(e) => setWbAccountId(e.target.value)}
                    >
                      {accounts.map((a) => (
                        <option key={a.object_id} value={a.object_id}>
                          {a.object_id} — {a.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="field">
                    <label>Reason</label>
                    <input
                      className="input"
                      value={wbReason}
                      onChange={(e) => setWbReason(e.target.value)}
                    />
                  </div>
                </>
              )}
              {wbAction === "merge_accounts" && (
                <>
                  <div className="field">
                    <label>Source Account</label>
                    <select
                      className="select"
                      value={wbAccountId}
                      onChange={(e) => setWbAccountId(e.target.value)}
                    >
                      {accounts.map((a) => (
                        <option key={a.object_id} value={a.object_id}>
                          {a.object_id} — {a.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="field">
                    <label>Target Account</label>
                    <select
                      className="select"
                      value={wbTargetId}
                      onChange={(e) => setWbTargetId(e.target.value)}
                    >
                      {accounts.map((a) => (
                        <option key={a.object_id} value={a.object_id}>
                          {a.object_id} — {a.label}
                        </option>
                      ))}
                    </select>
                  </div>
                </>
              )}
            </div>
            <button className="btn btn-primary" onClick={() => void handleCreatePlan()}>
              Preview Dry-Run Plan
            </button>
          </div>

          <div className="card">
            <h2>Plans &amp; Diff Previews ({writebacks.length})</h2>
            {writebacks.length === 0 ? (
              <p className="muted">No writeback plans yet. Create a dry-run preview above.</p>
            ) : (
              writebacks.map((p) => (
                <div
                  key={p.plan_id}
                  style={{ borderTop: "1px solid var(--border)", paddingTop: 14, marginTop: 14 }}
                >
                  <div className="actions-row" style={{ justifyContent: "space-between" }}>
                    <div className="actions-row">
                      <span className="mono">{p.plan_id}</span>
                      <span className="badge badge-neutral">{p.action_type}</span>
                      <span className={statusBadge(p.status)}>{p.status}</span>
                      <strong>{p.summary}</strong>
                    </div>
                    <div className="actions-row">
                      <button
                        className="btn btn-primary"
                        disabled={p.status !== "planned"}
                        onClick={() => void handlePlanAction(p.plan_id, "apply")}
                      >
                        Apply
                      </button>
                      <button
                        className="btn btn-danger"
                        disabled={p.status !== "applied"}
                        onClick={() => void handlePlanAction(p.plan_id, "rollback")}
                      >
                        Rollback
                      </button>
                    </div>
                  </div>
                  <p className="mono muted" style={{ margin: "6px 0" }}>
                    blast_radius: {JSON.stringify(p.blast_radius)}
                  </p>
                  <div className="diff-grid">
                    {p.diffs.map((d, i) => (
                      <div key={`${p.plan_id}-${i}`} className="diff-row">
                        <span>
                          {d.object_id}.{d.field}
                        </span>
                        <span className="diff-before">{fmtVal(d.before)}</span>
                        <span style={{ textAlign: "center" }}>-&gt;</span>
                        <span className="diff-after">{fmtVal(d.after)}</span>
                      </div>
                    ))}
                  </div>
                </div>
              ))
            )}
          </div>

          <div className="card">
            <h2>
              Audit Log ({audit.total_entries}){" "}
              <span className={`badge ${audit.chain_valid ? "badge-green" : "badge-red"}`}>
                {audit.chain_valid ? "hash chain valid" : "chain invalid"}
              </span>
            </h2>
            <table className="table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Event</th>
                  <th>Actor</th>
                  <th>Summary</th>
                  <th>Hash</th>
                </tr>
              </thead>
              <tbody>
                {audit.entries.map((a) => (
                  <tr key={a.audit_id}>
                    <td className="mono">{a.audit_id}</td>
                    <td className="mono">{a.event_type}</td>
                    <td className="mono">{a.actor}</td>
                    <td>{a.summary}</td>
                    <td className="mono muted">{a.entry_hash.slice(0, 12)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
