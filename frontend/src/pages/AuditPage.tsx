import { useCallback, useEffect, useState } from "react";
import { api, type AuditChange, type AuditEvent, type Cell } from "../api";
import { Badge, CellValue, ErrorBox } from "../components/common";

const STATUS_TONE: Record<AuditEvent["status"], string> = { ok: "ok", denied: "denied", rejected: "rejected", error: "error" };
const time = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });

function summary(args: Record<string, unknown>): string {
  if (typeof args.sql === "string") return args.sql.replace(/\s+/g, " ").slice(0, 120);
  return Object.entries(args).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join(" ").slice(0, 120);
}

function Diff({ change }: { change: AuditChange }) {
  const before = change.old_data ?? {};
  const after = change.new_data ?? {};
  const keys = change.operation === "UPDATE"
    ? Object.keys(after).filter((k) => JSON.stringify(before[k]) !== JSON.stringify(after[k]))
    : Object.keys(change.operation === "DELETE" ? before : after);
  return (
    <span className="diff">
      {keys.map((k) => (
        <span key={k}>
          <b>{k}</b>:{" "}
          {change.operation !== "INSERT" && <s><CellValue value={before[k] as Cell} /></s>}
          {change.operation === "UPDATE" && " → "}
          {change.operation !== "DELETE" && <CellValue value={after[k] as Cell} />}
        </span>
      ))}
    </span>
  );
}

export function AuditPage() {
  const [tab, setTab] = useState<"events" | "changes">("events");
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [changes, setChanges] = useState<AuditChange[]>([]);
  const [door, setDoor] = useState("all");
  const [status, setStatus] = useState("all");
  const [live, setLive] = useState(true);
  const [error, setError] = useState<unknown>(null);

  const refresh = useCallback(async () => {
    try {
      const [e, c] = await Promise.all([api.auditEvents(100), api.auditChanges(50)]);
      setEvents(e.entries);
      setChanges(c.entries);
      setError(null);
    } catch (err) { setError(err); }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => void refresh(), 3000);
    return () => clearInterval(timer);
  }, [live, refresh]);

  // Reading the audit log is itself audited; hide those rows so the live view stays readable.
  const shown = events.filter((e) => !e.tool.startsWith("view_")
    && (door === "all" || e.door === door) && (status === "all" || e.status === status));
  const blocked = events.filter((e) => e.status !== "ok").length;

  return (
    <section>
      <header className="page-head">
        <h1>Audit log</h1>
        <p className="muted">Every call through both doors (web UI and Claude), and every row change recorded by the database.
          Nobody can edit or delete these records, not even an admin.</p>
      </header>

      <div className="toolbar">
        <div className="segmented">
          <button className={tab === "events" ? "on" : ""} onClick={() => setTab("events")}>Calls <span className="count">{events.length}</span></button>
          <button className={tab === "changes" ? "on" : ""} onClick={() => setTab("changes")}>Data changes <span className="count">{changes.length}</span></button>
        </div>
        {tab === "events" && (
          <>
            <label className="field inline"><span>Door</span>
              <select value={door} onChange={(e) => setDoor(e.target.value)}>
                <option value="all">all</option><option value="api">web UI (api)</option><option value="mcp">Claude (mcp)</option>
              </select>
            </label>
            <label className="field inline"><span>Status</span>
              <select value={status} onChange={(e) => setStatus(e.target.value)}>
                <option value="all">all</option><option>ok</option><option>denied</option><option>rejected</option><option>error</option>
              </select>
            </label>
            <span className="muted">{blocked} blocked of last {events.length}</span>
          </>
        )}
        <label className="toggle"><input type="checkbox" checked={live} onChange={(e) => setLive(e.target.checked)} /> Live</label>
        <button className="btn" onClick={() => void refresh()}>Refresh</button>
      </div>

      <ErrorBox error={error} />

      {tab === "events" ? (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Time</th><th>User</th><th>Door</th><th>Action</th><th>Status</th><th>Details</th><th className="num">Rows</th></tr></thead>
            <tbody>
              {shown.length === 0 && <tr><td colSpan={7} className="empty">No calls match</td></tr>}
              {shown.map((e) => (
                <tr key={e.id}>
                  <td className="nowrap">{time(e.at)}</td>
                  <td>{e.app_user} <small className="muted">{e.role}</small></td>
                  <td><Badge tone={e.door === "mcp" ? "mcp" : "api"}>{e.door === "mcp" ? "Claude" : "Web UI"}</Badge></td>
                  <td><code>{e.tool}</code></td>
                  <td><Badge tone={STATUS_TONE[e.status]}>{e.status}</Badge></td>
                  <td className="detail">{e.status === "ok" ? summary(e.arguments) : e.detail}</td>
                  <td className="num">{e.rows ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Time</th><th>User</th><th>Door</th><th>Change</th><th>Values</th></tr></thead>
            <tbody>
              {changes.length === 0 && <tr><td colSpan={5} className="empty">No data changes yet</td></tr>}
              {changes.map((c) => (
                <tr key={c.id}>
                  <td className="nowrap">{time(c.at)}</td>
                  <td>{c.app_user ?? "—"} <small className="muted">{c.db_role}</small></td>
                  <td>{c.door && <Badge tone={c.door === "mcp" ? "mcp" : "api"}>{c.door === "mcp" ? "Claude" : "Web UI"}</Badge>}</td>
                  <td className="nowrap"><Badge tone={c.operation === "DELETE" ? "denied" : "neutral"}>{c.operation}</Badge> {c.table_name} #{c.row_id}</td>
                  <td><Diff change={c} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
