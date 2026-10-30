"""Run the MCP server:  .venv/bin/python -m backend.mcp_server"""

import logging
import os
import sys

import uvicorn

from backend.mcp_server.server import create_http_app

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

if __name__ == "__main__":
    uvicorn.run(create_http_app(), host=os.environ.get("MCP_HOST", "127.0.0.1"),
                port=int(os.environ.get("MCP_PORT", 8001)), log_level="info")
