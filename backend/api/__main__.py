"""Run the REST API:  .venv/bin/python -m backend.api   (docs at http://localhost:8000/docs)"""

import logging
import os
import sys

import uvicorn

from backend.api.app import create_app

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

if __name__ == "__main__":
    uvicorn.run(create_app(), host=os.environ.get("API_HOST", "127.0.0.1"),
                port=int(os.environ.get("API_PORT", 8000)), log_level="info")
