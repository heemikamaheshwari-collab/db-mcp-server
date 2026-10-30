import { useEffect, useState } from "react";
import type { User } from "oidc-client-ts";
import { api, ApiError, type Me } from "./api";
import { login, logout, userManager } from "./auth";
import { Badge, ErrorBox } from "./components/common";
import { AuditPage } from "./pages/AuditPage";
import { DataPage } from "./pages/DataPage";
import { EditPage } from "./pages/EditPage";
import { QueryPage } from "./pages/QueryPage";

type Page = "data" | "query" | "edit" | "audit";
const ROLE_TONE: Record<string, string> = { viewer: "neutral", editor: "api", regional_manager: "mcp", admin: "denied" };

function pageFromHash(): Page {
  const p = window.location.hash.slice(1);
  return p === "query" || p === "edit" || p === "audit" ? p : "data";
}

function LoginScreen({ error }: { error?: unknown }) {
  return (
    <main className="login">
      <div className="login-card">
        <div className="logo" aria-hidden>🛢️</div>
        <h1>Shop Database</h1>
        <p className="muted">Sign in with your company account. What you can see and change depends on your role,
          and the database itself enforces it.</p>
        <ErrorBox error={error} />
        <button className="btn btn-primary btn-wide" onClick={() => void login()}>Sign in with Keycloak</button>
      </div>
    </main>
  );
}

export function App({ user }: { user: User | null }) {
  const [signedIn, setSignedIn] = useState(user !== null);
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [page, setPage] = useState<Page>(pageFromHash);

  useEffect(() => {
    const onHash = () => setPage(pageFromHash());
    window.addEventListener("hashchange", onHash);
    const onExpired = () => setSignedIn(false);
    userManager.events.addAccessTokenExpired(onExpired);
    userManager.events.addUserSignedOut(onExpired);
    return () => {
      window.removeEventListener("hashchange", onHash);
      userManager.events.removeAccessTokenExpired(onExpired);
      userManager.events.removeUserSignedOut(onExpired);
    };
  }, []);

  useEffect(() => {
    if (!signedIn) return;
    api.me().then(setMe, (e) => {
      if (e instanceof ApiError && e.status === 401) setSignedIn(false);
      setError(e);
    });
  }, [signedIn]);

  if (!signedIn) return <LoginScreen />;
  if (!me) {
    return error ? (
      <main className="login"><div className="login-card">
        <h1>Shop Database</h1>
        <ErrorBox error={error} />
        <button className="btn" onClick={() => void logout()}>Sign out</button>
      </div></main>
    ) : <main className="login"><p className="muted">Loading…</p></main>;
  }

  const pages: { id: Page; label: string; show: boolean }[] = [
    { id: "data", label: "Data", show: true },
    { id: "query", label: "Query", show: true },
    { id: "edit", label: "Edit", show: true },
    { id: "audit", label: "Audit log", show: me.can_view_audit_log },
  ];
  const current = pages.find((p) => p.id === page && p.show) ? page : "data";

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">🛢️ <span>Shop Database</span></div>
        <nav aria-label="Pages">
          {pages.filter((p) => p.show).map((p) => (
            <a key={p.id} href={`#${p.id}`} className={current === p.id ? "on" : ""}
              aria-current={current === p.id ? "page" : undefined}>{p.label}</a>
          ))}
        </nav>
        <div className="who">
          <span className="who-name">{me.user}</span>
          <Badge tone={ROLE_TONE[me.role] ?? "neutral"}>{me.role.replace("_", " ")}</Badge>
          <button className="btn btn-small" onClick={() => void logout()}>Sign out</button>
        </div>
      </header>
      <main className="content">
        {current === "data" && <DataPage me={me} />}
        {current === "query" && <QueryPage />}
        {current === "edit" && <EditPage me={me} />}
        {current === "audit" && <AuditPage />}
      </main>
    </div>
  );
}
