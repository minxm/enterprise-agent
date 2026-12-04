"""Isolated contract-review server.

Started only by the approval loop test. It refuses a production database name
or port before opening a checkpoint connection.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

os.environ["AGENT_DISABLE_DOTENV"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from contextlib import ExitStack

from langgraph.checkpoint.postgres import PostgresSaver

from app.agents.contract_review.service import ContractReviewService
from app.clients.java_backend.approval_client import ContractApprovalClient
from app.main import create_app

_FORBIDDEN_PORTS = {5432, 55540, 55610, 55620, 6379, 56390}
_FORBIDDEN_NAMES = {
    "enterprise",
    "postgres",
    "day83_auth_shadow",
    "it_day105",
    "it_day107",
}


def _dsn() -> str:
    dsn = os.environ.get("APPROVAL_CHECKPOINT_DSN", "")
    parsed = urlparse(dsn)
    if parsed.scheme not in {"postgresql", "postgres"} or parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise SystemExit("审批检查点连接必须指向本机隔离库")
    if parsed.port in _FORBIDDEN_PORTS or parsed.port is None:
        raise SystemExit("审批检查点端口不在隔离范围")
    name = parsed.path.lstrip("/")
    if name in _FORBIDDEN_NAMES or not name.startswith("it_"):
        raise SystemExit("审批检查点数据库不在隔离范围")
    return dsn


def _build():
    java = os.environ.get("JAVA_BASE_URL", "")
    token = os.environ.get("AGENT_INTERNAL_TOKEN", "")
    parsed = urlparse(java)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or not token:
        raise SystemExit("审批回调地址不在隔离范围")
    stack = ExitStack()
    saver = stack.enter_context(PostgresSaver.from_conn_string(_dsn()))
    saver.setup()
    application = create_app()
    application.state.contract_review = ContractReviewService(
        ContractApprovalClient(java, token, timeout=5.0),
        saver,
    )
    application.state.review_checkpoint_stack = stack
    return application


app = _build()


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("APPROVAL_REVIEW_PORT", "18180"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
