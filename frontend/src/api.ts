// Typed client for the REST API (door 1). Every call carries the user's access token;
// the API and the database decide what is allowed. The UI only hides what it knows
// will be refused, for convenience.
import { accessToken } from "./auth";

const API = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

export type Scalar = string | number | boolean | null;
export type Cell = Scalar | Record<string, unknown> | unknown[];

export interface Me {
  user: string;
  role: string;
  permissions: Record<string, string[]>;
  masked_columns: Record<string, string[]>;
  row_scope: string | null;
  can_view_audit_log: boolean;
  limits: { max_rows_per_query: number; max_rows_per_write: number; query_timeout_ms: number; confirm_token_ttl_seconds: number };
}

export interface QueryResult { columns: string[]; rows: Cell[][]; row_count: number; truncated: boolean }
export interface BrowseResult extends QueryResult {
  table: string; total: number; limit: number; offset: number; order_by: string; descending: boolean;
}
export interface Column { name: string; type: string; nullable: boolean; default: string | null; primary_key: boolean; masked: boolean }
export interface TableInfo { table: string; row_count: number; columns: Column[]; indexes: string[] }
export interface Plan { plan: string[]; uses_index: boolean; full_table_scans: string[] }
export interface WritePreview {
  status: "pending_confirmation"; preview: string; affected_primary_keys: Cell[];
  confirm_token: string; expires_in_seconds: number;
}
export interface WriteResult { status: "committed"; operation: string; table: string; rows_affected: number; last_row_id?: number }
export interface AuditEvent {
  id: number; at: string; app_user: string; role: string; door: string; tool: string;
  arguments: Record<string, unknown>; status: "ok" | "denied" | "rejected" | "error";
  detail: string | null; rows: number | null; duration_ms: number | null;
}
export interface AuditChange {
  id: number; at: string; app_user: string | null; db_role: string; door: string | null; table_name: string;
  operation: "INSERT" | "UPDATE" | "DELETE"; row_id: number | null;
  old_data: Record<string, Cell> | null; new_data: Record<string, Cell> | null;
}

/** An error the API reported, e.g. { status: 403, label: "Permission denied", detail: "..." } */
export class ApiError extends Error {
  constructor(public status: number, public label: string, detail: string) {
    super(detail);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const token = await accessToken();
  let response: Response;
  try {
    response = await fetch(API + path, {
      method,
      headers: {
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "API unreachable", `Cannot reach the API at ${API}. Is \`make api\` running?`);
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail
      : Array.isArray(data.detail) ? data.detail.map((d: { msg?: string }) => d.msg).join("; ")
      : response.statusText;
    throw new ApiError(response.status, data.error ?? (response.status === 422 ? "Rejected" : "Error"), detail);
  }
  return data as T;
}

export const api = {
  me: () => request<Me>("GET", "/api/me"),
  tables: () => request<{ tables: { name: string; rows: number }[] }>("GET", "/api/tables"),
  describe: (table: string) => request<TableInfo>("GET", `/api/tables/${encodeURIComponent(table)}`),
  browse: (table: string, p: { limit: number; offset: number; orderBy?: string; desc?: boolean }) => {
    const qs = new URLSearchParams({ limit: String(p.limit), offset: String(p.offset), desc: String(!!p.desc) });
    if (p.orderBy) qs.set("order_by", p.orderBy);
    return request<BrowseResult>("GET", `/api/tables/${encodeURIComponent(table)}/rows?${qs}`);
  },
  query: (sql: string) => request<QueryResult>("POST", "/api/query", { sql }),
  explain: (sql: string) => request<Plan>("POST", "/api/query/explain", { sql }),
  prepareUpdate: (table: string, values: Record<string, Scalar>, where: Record<string, Scalar>) =>
    request<WritePreview>("POST", "/api/writes/update", { table, values, where }),
  prepareInsert: (table: string, values: Record<string, Scalar>) =>
    request<WritePreview>("POST", "/api/writes/insert", { table, values }),
  prepareDelete: (table: string, where: Record<string, Scalar>) =>
    request<WritePreview>("POST", "/api/writes/delete", { table, where }),
  confirm: (token: string) => request<WriteResult>("POST", `/api/writes/${encodeURIComponent(token)}/confirm`),
  cancel: (token: string) => request<{ status: string }>("DELETE", `/api/writes/${encodeURIComponent(token)}`),
  auditEvents: (limit = 50) => request<{ entries: AuditEvent[] }>("GET", `/api/audit/events?limit=${limit}`),
  auditChanges: (limit = 50) => request<{ entries: AuditChange[] }>("GET", `/api/audit/changes?limit=${limit}`),
};

export const can = (me: Me, table: string, op: "select" | "insert" | "update" | "delete") =>
  (me.permissions[table] ?? []).includes(op);
