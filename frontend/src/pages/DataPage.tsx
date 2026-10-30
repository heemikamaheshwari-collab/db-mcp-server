import { useEffect, useState } from "react";
import { api, type BrowseResult, type Me } from "../api";
import { ErrorBox, ResultTable } from "../components/common";

const PAGE = 25;

export function DataPage({ me }: { me: Me }) {
  const [tables, setTables] = useState<{ name: string; rows: number }[]>([]);
  const [table, setTable] = useState("customers");
  const [sort, setSort] = useState<{ by?: string; desc: boolean }>({ desc: false });
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<BrowseResult | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    api.tables().then((r) => setTables(r.tables.filter((t) => !t.name.startsWith("audit_"))), setError);
  }, []);

  useEffect(() => {
    let current = true;
    setLoading(true);
    setError(null);
    api.browse(table, { limit: PAGE, offset, orderBy: sort.by, desc: sort.desc })
      .then((r) => current && setData(r), (e) => current && setError(e))
      .finally(() => current && setLoading(false));
    return () => { current = false; };
  }, [table, offset, sort]);

  const pick = (name: string) => { setTable(name); setOffset(0); setSort({ desc: false }); };
  const sortBy = (column: string) => {
    setOffset(0);
    setSort((s) => ({ by: column, desc: s.by === column ? !s.desc : false }));
  };
  const masked = me.masked_columns[table] ?? [];

  return (
    <section>
      <header className="page-head">
        <h1>Data</h1>
        <p className="muted">Every row and value below is filtered and masked by the database for <b>{me.user}</b>.</p>
      </header>

      <div className="chips" role="tablist">
        {tables.map((t) => (
          <button key={t.name} role="tab" aria-selected={t.name === table}
            className={`chip ${t.name === table ? "chip-on" : ""}`} onClick={() => pick(t.name)}>
            {t.name} <span className="count">{t.rows}</span>
          </button>
        ))}
      </div>

      {(masked.length > 0 || me.row_scope) && (
        <div className="notes">
          {masked.length > 0 && <span>🔒 Masked for your role: {masked.join(", ")}</span>}
          {me.row_scope && <span>📍 You only see rows in your {me.row_scope}</span>}
        </div>
      )}

      <ErrorBox error={error} />
      {data && (
        <>
          <ResultTable columns={data.columns} rows={data.rows} onSort={sortBy} sortBy={data.order_by} desc={data.descending} />
          <div className="pager">
            <span className="muted">
              {data.total === 0 ? "No rows" : `Rows ${offset + 1}–${offset + data.row_count} of ${data.total} visible to you`}
              {loading && " · loading…"}
            </span>
            <div>
              <button className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>← Previous</button>
              <button className="btn" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next →</button>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
