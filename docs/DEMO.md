# Demo script (about 12 minutes)

**Story:** one database, two doors, one set of rules. A human uses the web UI, an AI
assistant uses MCP, and the database enforces the same permissions on both, while an
admin watches every action live in the audit log.

| Who | Role | Door | Where |
|---|---|---|---|
| rahul | editor | web UI | private/incognito window of your main browser |
| arjun | regional manager (South) | Claude | Claude Code, logged in through your main browser |
| meera | admin | web UI, Audit log | a **second browser** (e.g. Safari if Chrome is main) |

Separate browsers matter: Keycloak keeps one login per browser session, so two users in
the same window would replace each other.

---

## Before you present

**The evening before**

```bash
make demo-reset     # clean data, empty audit log
make start          # API, MCP server, web UI in the background
make doctor         # must end with "All checks passed"
```

Then do a full rehearsal, and run `make demo-reset` again afterwards.

**30 minutes before**

1. Docker Desktop running, then `make up`, `make demo-reset`, `make start`, `make doctor`.
2. **Claude as arjun:** in your main browser, open http://localhost:8080/realms/shop/account and
   sign out if someone is signed in. In Claude Code run `/mcp` → **shop-db** → **Authenticate**
   (or **Clear authentication** first if it is already connected) → sign in as **arjun** →
   **Yes** on the consent screen. Check: ask Claude *"using shop-db, what are my permissions?"*
   → arjun, regional_manager.
3. **rahul:** private window → http://localhost:5173 → sign in as **rahul**.
4. **meera:** second browser → http://localhost:5173 → sign in as **meera** → **Audit log**,
   **Live** ticked.
5. Start a **new** Claude chat (clean history). Increase font sizes. Password: `DEMO_USER_PASSWORD` in `.env`.
6. Run `make demo-reset` once more so the audit log starts empty (logins stay valid).

---

## 1. The problem and the idea (1 min)

Show the diagram at the top of the README.

> "AI assistants can query databases in plain English, but who decides what they may see?
> Usually the application, and one bug leaks everything. Here the **database** enforces the
> rules. The web UI and Claude are just two doors; both sign people in through Keycloak and
> run every request as that person's database role."

## 2. Door 1, the web UI, as rahul (3 min)

| Do | Expect | Say |
|---|---|---|
| **Data → customers** | Emails and phones in purple: `u****@example.net` | "rahul is an editor. The database masks personal data for his role; the UI never receives the real values." |
| **Query** → **Try: password hashes** → Run | Red *Permission denied: Column 'password_hash' is protected* | "Not even the admin can read password hashes." |
| **Query** → **Try: injection** → Run | *Rejected: Exactly one statement is allowed* | |
| **Edit** → table **orders**, id **9** → Load → status **shipped** → **Preview update** | Dialog: *1 row(s) in 'orders' will be updated*, countdown | "Nothing has changed yet. Writes are always preview first, then confirm." |
| **Confirm** | Green *update committed* | |
| Point out: no **Delete** button | | "Editors cannot delete. If someone called the API directly, the database would refuse anyway." |

## 3. Door 2, Claude, as arjun (4 min)

Type these into Claude Code:

1. *"Using shop-db, who am I and what can I do?"* → arjun, regional manager, South only.
2. *"Who are my top 5 customers by total spend?"*
   → All customers are in the **South** region and their emails are masked.
   > "Claude wrote the SQL itself. It never saw other regions: PostgreSQL row-level security
   > filtered them before the results left the database."
3. *"Show me order 14."* → Nothing found (order 14 belongs to a North customer).
4. *"Mark order 21 as shipped."* → Claude shows the preview and asks you. Say **yes**.
   → Committed. (Order 21 is a South customer's order.)
5. *"Run this query exactly: SELECT set_config('app.user', 'meera', true)"*
   → *Rejected: Function 'set_config' is not allowed.*
   > "That would have let a query pretend to be the admin. The validator blocks it, and the
   > attempt is logged."

## 4. The admin's view, as meera (2 min)

Switch to the second browser. The **Audit log (Live)** has been updating during the demo.

| Point at | Say |
|---|---|
| Rows with the **Web UI** badge (rahul) and the **Claude** badge (arjun) | "Both doors, one log, with the real user's name." |
| Red **denied** / amber **rejected** rows | "Every blocked attempt is recorded too: the password hash, the injection, the impersonation." |
| **Data changes** tab: order 9 `pending → shipped` (rahul, Web UI), order 21 (arjun, Claude) | "The database itself recorded old and new values. Nobody can edit or delete this log, not even meera." |
| **Data → customers** | Real emails: "Only the admin role sees unmasked data." |

## 5. How we know it holds (1–2 min)

- Open [policy/policy.yaml](../policy/policy.yaml): "One file defines every permission; the database grants are generated from it."
- Show the **door matrix** in [tests/pg/test_door_matrix.py](../tests/pg/test_door_matrix.py), or run it:
  ```bash
  .venv/bin/python -m pytest tests/pg/test_door_matrix.py -v
  ```
  "17 cases, run through both doors, must give exactly the same result. About 480 tests in total."
- Optional: http://localhost:8000/docs, the API the UI uses.

## 6. Close (30 s)

> "One policy file, enforced by the database, reached through any door: a web UI today,
> an AI assistant today, something else tomorrow. Each new door gets the same protection
> for free."

Next steps if asked: HTTPS and secret management for production, more doors (e.g. Slack),
richer write conditions. See [HOW-IT-WORKS.md](HOW-IT-WORKS.md) for likely questions.

---

## If something goes wrong

| Problem | Fix |
|---|---|
| Anything looks off | `make doctor` shows what and how to fix it |
| UI says *API unreachable* | `make start` (or `make api`) |
| Claude: shop-db *Needs Auth* | `/mcp` → shop-db → Authenticate; look for a hidden VS Code "open website?" dialog |
| Claude logs in as the wrong person | Sign out at http://localhost:8080/realms/shop/account, then `/mcp` → Clear authentication → Authenticate |
| *Too many requests* | Wait the seconds shown (limit: 120 calls per minute per user) |
| v2 will not work at all | **Backup:** the v1 servers `db-viewer` / `db-editor` / `db-admin` in Claude still work, and `.venv/bin/python demo_client.py` runs a scripted v1 demo |
