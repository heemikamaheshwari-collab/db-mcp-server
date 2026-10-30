"""Scripted demo: launches the server over stdio (exactly like Claude Desktop does)
and walks through the main scenarios for each role.

Usage:  python demo_client.py
Useful for screenshots and as a backup if the live AI demo fails.
Run `python seed_db.py` first to reset the data.
"""

import asyncio
import json
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

PROJECT = Path(__file__).resolve().parent
BOLD, GREEN, RED, DIM, RESET = "\033[1m", "\033[32m", "\033[31m", "\033[2m", "\033[0m"


def server(role: str) -> StdioServerParameters:
    return StdioServerParameters(command=sys.executable, args=[str(PROJECT / "server.py")],
                                 env={"DB_ROLE": role}, cwd=PROJECT)


async def step(client, title, tool, **args):
    print(f"\n{BOLD}▶ {title}{RESET}\n{DIM}  {tool}({json.dumps(args)}){RESET}")
    result = await client.call_tool(tool, args)
    text = result.content[0].text if result.content else ""
    if result.is_error:
        print(f"  {RED}✗ {text}{RESET}")
        return None
    data = json.loads(text)
    shown = json.dumps(data, indent=2, ensure_ascii=False)
    lines = shown.splitlines()
    print(f"  {GREEN}✓{RESET} " + "\n    ".join(lines[:25] + (["  ..."] if len(lines) > 25 else [])))
    return data


TOP_CUSTOMERS = """
SELECT c.name, c.email, c.city, ROUND(SUM(oi.quantity * oi.unit_price)) AS total_spent
FROM customers c
JOIN orders o ON o.customer_id = c.id
JOIN order_items oi ON oi.order_id = o.id
WHERE o.status != 'cancelled'
GROUP BY c.id ORDER BY total_spent DESC LIMIT 5
"""


async def main():
    print(f"\n{BOLD}===== ROLE: viewer ====={RESET}")
    async with Client(server("viewer")) as c:
        await step(c, "What can I do?", "get_my_permissions")
        await step(c, "List tables", "list_tables")
        await step(c, "Top 5 customers by spend (emails masked)", "run_query", sql=TOP_CUSTOMERS)
        await step(c, "Try to bypass masking with an alias", "run_query",
                   sql="SELECT email AS e FROM customers LIMIT 2")
        await step(c, "Try to read password hashes", "run_query", sql="SELECT password_hash FROM customers")
        await step(c, "SQL injection attempt", "run_query", sql="SELECT 1; DROP TABLE orders")
        await step(c, "Viewer tries to update an order", "update_rows",
                   table="orders", values={"status": "shipped"}, where={"id": 9})

    print(f"\n{BOLD}===== ROLE: editor ====={RESET}")
    async with Client(server("editor")) as c:
        preview = await step(c, "Mark order 9 as shipped (preview)", "update_rows",
                             table="orders", values={"status": "shipped"}, where={"id": 9})
        if preview:
            await step(c, "User approved -> confirm", "confirm_write", confirm_token=preview["confirm_token"])
        await step(c, "Check order 9", "run_query", sql="SELECT id, status FROM orders WHERE id = 9")
        await step(c, "Editor tries to delete an order", "delete_rows", table="orders", where={"id": 9})

    print(f"\n{BOLD}===== ROLE: admin ====={RESET}")
    async with Client(server("admin")) as c:
        await step(c, "Delete all cancelled orders", "delete_rows", table="orders", where={"status": "cancelled"})
        await step(c, "Query plan with an index", "explain_query",
                   sql="SELECT * FROM orders WHERE customer_id = 7")
        await step(c, "Query plan without an index", "explain_query",
                   sql="SELECT * FROM orders WHERE status = 'pending'")
        await step(c, "Recent audit log", "view_audit_log", limit=8)


if __name__ == "__main__":
    asyncio.run(main())
