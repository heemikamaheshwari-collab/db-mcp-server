import { useEffect, useMemo, useState } from "react";
import { api, can, type Cell, type Column, type Me, type Scalar, type WritePreview, type WriteResult } from "../api";
import { ConfirmDialog, ErrorBox, isMasked } from "../components/common";

// Known value lists make the demo forms friendlier (the database still checks them).
const CHOICES: Record<string, string[]> = {
  "orders.status": ["pending", "shipped", "delivered", "cancelled"],
  "customers.region": ["North", "South", "East", "West"],
};
const NUMERIC = /^(integer|bigint|smallint|numeric|real|double)/;

function toValue(raw: string, column: Column): Scalar {
  if (raw === "" && column.nullable) return null;
  if (NUMERIC.test(column.type) && raw.trim() !== "" && !Number.isNaN(Number(raw))) return Number(raw);
  if (column.type === "boolean") return raw === "true";
  return raw;
}

export function EditPage({ me }: { me: Me }) {
  const writable = useMemo(
    () => Object.keys(me.permissions).filter((t) => (["insert", "update", "delete"] as const).some((op) => can(me, t, op))),
    [me],
  );
  const [table, setTable] = useState(writable.includes("orders") ? "orders" : writable[0] ?? "");
  const [mode, setMode] = useState<"edit" | "new">("edit");
  const [columns, setColumns] = useState<Column[]>([]);
  const [id, setId] = useState("9");
  const [row, setRow] = useState<Record<string, Cell> | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [preview, setPreview] = useState<WritePreview | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    if (!table) return;
    setRow(null); setForm({}); setDone(null); setError(null);
    api.describe(table).then((info) => setColumns(info.columns), setError);
  }, [table]);

  const editable = columns.filter((c) => !c.primary_key);

  const load = async (keepMessage = false) => {
    setError(null); setRow(null);
    if (!keepMessage) setDone(null);
    const n = Number.parseInt(id, 10);
    if (!Number.isInteger(n) || n < 1) { setError(new Error("Enter a row id (a positive number)")); return; }
    try {
      // table comes from the list above and n is an integer; the API validates the SQL anyway.
      const r = await api.query(`SELECT * FROM ${table} WHERE id = ${n}`);
      if (r.rows.length === 0) {
        setError(new Error(`No ${table} row ${n} is visible to you`));
        return;
      }
      const loaded = Object.fromEntries(r.columns.map((c, i) => [c, r.rows[0][i]]));
      setRow(loaded);
      setForm(Object.fromEntries(editable.map((c) => [c.name, loaded[c.name] == null ? "" : String(loaded[c.name])])));
    } catch (e) { setError(e); }
  };

  const changed = (): Record<string, Scalar> => {
    const values: Record<string, Scalar> = {};
    for (const c of editable) {
      const raw = form[c.name] ?? "";
      if (mode === "new" ? raw !== "" : raw !== (row?.[c.name] == null ? "" : String(row[c.name]))) {
        values[c.name] = toValue(raw, c);
      }
    }
    return values;
  };

  const prepare = async (kind: "update" | "insert" | "delete") => {
    setError(null); setDone(null);
    try {
      if (kind === "delete") setPreview(await api.prepareDelete(table, { id: Number(row?.id) }));
      else if (kind === "insert") setPreview(await api.prepareInsert(table, changed()));
      else {
        const values = changed();
        if (Object.keys(values).length === 0) { setError(new Error("Change at least one field first")); return; }
        setPreview(await api.prepareUpdate(table, values, { id: Number(row?.id) }));
      }
    } catch (e) { setError(e); }
  };

  const finished = (result: WriteResult) => {
    setPreview(null);
    setDone(`✓ ${result.operation} committed: ${result.rows_affected} row(s) in ${result.table}`
      + (result.last_row_id ? ` (new id ${result.last_row_id})` : ""));
    if (result.operation === "delete") { setRow(null); setForm({}); }
    else if (result.operation === "insert" && result.last_row_id) { setMode("edit"); setId(String(result.last_row_id)); }
    else void load(true);
  };

  if (writable.length === 0) {
    return (
      <section>
        <header className="page-head"><h1>Edit</h1></header>
        <div className="card">Your role (<b>{me.role}</b>) can only read data. Changes are refused by the database.</div>
      </section>
    );
  }

  const field = (c: Column) => {
    const key = `${table}.${c.name}`;
    const value = form[c.name] ?? "";
    const readOnly = c.masked || (row !== null && isMasked(row[c.name]));
    return (
      <label key={c.name} className="field">
        <span>{c.name} <small className="muted">{c.type}{!c.nullable && " · required"}{readOnly && " · masked"}</small></span>
        {CHOICES[key] ? (
          <select value={value} onChange={(e) => setForm({ ...form, [c.name]: e.target.value })} disabled={readOnly}>
            {mode === "new" && <option value="">—</option>}
            {CHOICES[key].map((o) => <option key={o}>{o}</option>)}
          </select>
        ) : (
          <input value={value} readOnly={readOnly} placeholder={mode === "new" && c.default ? `default: ${c.default}` : ""}
            onChange={(e) => setForm({ ...form, [c.name]: e.target.value })} />
        )}
      </label>
    );
  };

  return (
    <section>
      <header className="page-head">
        <h1>Edit</h1>
        <p className="muted">Changes are two-step: the server shows a preview, and nothing is written until you confirm.</p>
      </header>

      <div className="toolbar">
        <label className="field inline">
          <span>Table</span>
          <select value={table} onChange={(e) => { setTable(e.target.value); setMode("edit"); }}>
            {writable.map((t) => <option key={t}>{t}</option>)}
          </select>
        </label>
        {can(me, table, "insert") && (
          <div className="segmented">
            <button className={mode === "edit" ? "on" : ""} onClick={() => { setMode("edit"); setRow(null); }}>Edit existing</button>
            <button className={mode === "new" ? "on" : ""} onClick={() => { setMode("new"); setRow(null); setForm({}); }}>Add new</button>
          </div>
        )}
        {mode === "edit" && (
          <form className="inline-form" onSubmit={(e) => { e.preventDefault(); void load(); }}>
            <label className="field inline"><span>Row id</span>
              <input value={id} onChange={(e) => setId(e.target.value)} inputMode="numeric" size={6} />
            </label>
            <button className="btn">Load</button>
          </form>
        )}
      </div>

      <ErrorBox error={error} />
      {done && <div className="alert alert-ok" role="status">{done}</div>}

      {(row || mode === "new") && (
        <div className="card">
          <div className="form-grid">{editable.map(field)}</div>
          <div className="actions left">
            {mode === "edit" && can(me, table, "update") && (
              <button className="btn btn-primary" onClick={() => prepare("update")}>Preview update</button>
            )}
            {mode === "new" && <button className="btn btn-primary" onClick={() => prepare("insert")}>Preview insert</button>}
            {mode === "edit" && can(me, table, "delete") && (
              <button className="btn btn-danger" onClick={() => prepare("delete")}>Preview delete</button>
            )}
          </div>
        </div>
      )}

      {preview && <ConfirmDialog preview={preview} onDone={finished} onClose={() => setPreview(null)} />}
    </section>
  );
}
