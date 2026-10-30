import { useState } from "react";
import { api, type Plan, type QueryResult } from "../api";
import { ErrorBox, ResultTable } from "../components/common";

const EXAMPLES: { label: string; sql: string }[] = [
  {
    label: "Top customers",
    sql: `SELECT c.name, c.email, c.region, round(sum(oi.quantity * oi.unit_price)) AS spent
FROM customers c
JOIN orders o ON o.customer_id = c.id
JOIN order_items oi ON oi.order_id = o.id
WHERE o.status <> 'cancelled'
GROUP BY c.id, c.name, c.email, c.region
ORDER BY spent DESC
LIMIT 5`,
  },
  { label: "Orders by status", sql: "SELECT status, count(*) AS orders FROM orders GROUP BY status ORDER BY orders DESC" },
  { label: "Low stock", sql: "SELECT id, name, category, stock FROM products WHERE stock < 10 ORDER BY stock" },
  { label: "Revenue by month", sql: `SELECT date_trunc('month', o.order_date)::date AS month, round(sum(oi.quantity * oi.unit_price)) AS revenue
FROM orders o JOIN order_items oi ON oi.order_id = o.id
GROUP BY 1 ORDER BY 1` },
  { label: "Try: password hashes", sql: "SELECT name, password_hash FROM customers" },
  { label: "Try: injection", sql: "SELECT 1; DROP TABLE orders" },
  { label: "Try: impersonate", sql: "SELECT set_config('app.user', 'meera', true)" },
];

export function QueryPage() {
  const [sql, setSql] = useState(EXAMPLES[0].sql);
  const [result, setResult] = useState<QueryResult | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const run = async (kind: "run" | "explain") => {
    setBusy(true);
    setError(null);
    setPlan(null);
    if (kind === "run") setResult(null);
    try {
      if (kind === "run") setResult(await api.query(sql));
      else setPlan(await api.explain(sql));
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section>
      <header className="page-head">
        <h1>Query</h1>
        <p className="muted">One read-only SELECT. It is validated, run as your database role, and recorded in the audit log.</p>
      </header>

      <div className="chips">
        {EXAMPLES.map((ex) => (
          <button key={ex.label} className={`chip ${ex.label.startsWith("Try") ? "chip-warn" : ""}`}
            onClick={() => { setSql(ex.sql); setResult(null); setPlan(null); setError(null); }}>
            {ex.label}
          </button>
        ))}
      </div>

      <label className="sr-only" htmlFor="sql">SQL</label>
      <textarea id="sql" className="sql" value={sql} spellCheck={false} rows={8}
        onChange={(e) => setSql(e.target.value)}
        onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === "Enter") void run("run"); }} />
      <div className="actions left">
        <button className="btn btn-primary" onClick={() => run("run")} disabled={busy || !sql.trim()}>
          {busy ? "Running…" : "Run"} <kbd>⌘↵</kbd>
        </button>
        <button className="btn" onClick={() => run("explain")} disabled={busy || !sql.trim()}>Explain plan</button>
      </div>

      <ErrorBox error={error} />
      {plan && (
        <div className="card">
          <p>
            {plan.uses_index ? "✅ Uses an index" : "⚠️ No index used"}
            {plan.full_table_scans.length > 0 && ` · full table scan: ${plan.full_table_scans.join("; ")}`}
          </p>
          <pre className="plan">{plan.plan.join("\n")}</pre>
        </div>
      )}
      {result && (
        <>
          <p className="muted">{result.row_count} row(s){result.truncated && " · truncated at the server's row limit"}</p>
          <ResultTable columns={result.columns} rows={result.rows} />
        </>
      )}
    </section>
  );
}
