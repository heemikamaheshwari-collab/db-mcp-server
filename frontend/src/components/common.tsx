import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError, type Cell, type WritePreview, type WriteResult } from "../api";

export const isMasked = (value: Cell) => typeof value === "string" && value.includes("****");

export function CellValue({ value }: { value: Cell }) {
  if (value === null) return <span className="null">null</span>;
  if (isMasked(value)) {
    return <span className="masked" title="Masked for your role by the database">{String(value)}</span>;
  }
  if (typeof value === "object") return <code className="json">{JSON.stringify(value)}</code>;
  return <>{String(value)}</>;
}

export function ResultTable({ columns, rows, onSort, sortBy, desc }: {
  columns: string[];
  rows: Cell[][];
  onSort?: (column: string) => void;
  sortBy?: string;
  desc?: boolean;
}) {
  if (columns.length === 0) return null;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c} aria-sort={sortBy === c ? (desc ? "descending" : "ascending") : undefined}>
                {onSort ? (
                  <button className="th-sort" onClick={() => onSort(c)}>
                    {c} {sortBy === c ? (desc ? "↓" : "↑") : ""}
                  </button>
                ) : c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr><td colSpan={columns.length} className="empty">No rows visible to you</td></tr>
          )}
          {rows.map((row, i) => (
            <tr key={i}>
              {row.map((v, j) => <td key={j} className={typeof v === "number" ? "num" : undefined}><CellValue value={v} /></td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  const e = error instanceof ApiError ? error : new ApiError(0, "Error", String(error));
  const kind = e.status === 403 ? "denied" : e.status === 422 || e.status === 408 || e.status === 409 ? "rejected" : "error";
  return (
    <div className={`alert alert-${kind}`} role="alert">
      <strong>{e.label}{e.status ? ` (${e.status})` : ""}</strong>
      <span>{e.message}</span>
    </div>
  );
}

export function Badge({ children, tone = "neutral" }: { children: ReactNode; tone?: string }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

/** Step 2 of every write: show the server's preview, then confirm or cancel. */
export function ConfirmDialog({ preview, onDone, onClose }: {
  preview: WritePreview;
  onDone: (result: WriteResult) => void;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [secondsLeft, setSecondsLeft] = useState(preview.expires_in_seconds);

  useEffect(() => {
    ref.current?.showModal();
    const timer = setInterval(() => setSecondsLeft((s) => Math.max(0, s - 1)), 1000);
    return () => clearInterval(timer);
  }, []);

  const cancel = async () => {
    await api.cancel(preview.confirm_token).catch(() => undefined); // already gone is fine
    onClose();
  };
  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      onDone(await api.confirm(preview.confirm_token));
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  };

  return (
    <dialog ref={ref} className="dialog" onCancel={(e) => { e.preventDefault(); void cancel(); }}>
      <h2>Confirm change</h2>
      <p className="preview">{preview.preview}</p>
      <dl className="kv">
        <dt>Rows (primary keys)</dt>
        <dd>{preview.affected_primary_keys.length ? preview.affected_primary_keys.map(String).join(", ") : "new row"}</dd>
        <dt>Preview expires in</dt>
        <dd>{Math.floor(secondsLeft / 60)}:{String(secondsLeft % 60).padStart(2, "0")}</dd>
      </dl>
      <p className="hint">Nothing has changed yet. The database re-checks your permissions when you confirm,
        and rolls back if the data changed since this preview.</p>
      <ErrorBox error={error} />
      <div className="actions">
        <button className="btn" onClick={cancel} disabled={busy}>Cancel</button>
        <button className="btn btn-primary" onClick={confirm} disabled={busy || secondsLeft === 0} autoFocus>
          {busy ? "Applying…" : "Confirm"}
        </button>
      </div>
    </dialog>
  );
}
