"""
FastAPI application entry point.

Routes:
  POST /chat          – Main agent endpoint (requires X-API-Key header in prod).
  GET  /health        – Readiness probe.
  GET  /              – Serves web/index.html (chat UI).
  GET  /sessions      – Debug: list active session IDs.
  DELETE /sessions/{id} – Clear a conversation session.

Security:
  API key validation via X-API-Key header. Set API_KEY env var (default: "demo").
  Set REQUIRE_API_KEY=false to disable for rapid local testing.

Multi-turn:
  Conversations are keyed by conversation_id. In-memory store — lost on restart.
  Set AGENT_MAX_HISTORY_PAIRS to control rolling window (default 10 turns).
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

# Fix missing certifi CA bundle (OneDrive sync issue): extract Windows system
# certs to %TEMP% and point certifi / requests there BEFORE requests is imported.
def _ensure_ca_bundle() -> None:
    import base64
    import ssl
    import tempfile
    import certifi

    if os.path.exists(certifi.where()):
        return  # certifi is intact — nothing to do

    ctx = ssl.create_default_context()
    der_certs = ctx.get_ca_certs(binary_form=True)
    pem_parts: list[str] = []
    for der in der_certs:
        b64 = base64.b64encode(der).decode("ascii")
        pem_parts.append("-----BEGIN CERTIFICATE-----")
        pem_parts.extend(b64[i : i + 64] for i in range(0, len(b64), 64))
        pem_parts.append("-----END CERTIFICATE-----")

    tmp = tempfile.NamedTemporaryFile(
        suffix=".pem", prefix="cacert_", delete=False, mode="w",
    )
    tmp.write("\n".join(pem_parts))
    tmp.close()

    os.environ["REQUESTS_CA_BUNDLE"] = tmp.name
    os.environ["SSL_CERT_FILE"] = tmp.name
    certifi.where = lambda: tmp.name          # type: ignore[assignment]

try:
    _ensure_ca_bundle()
except Exception:
    pass

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

# Load .env before any module-level env reads
load_dotenv()

from agent.models import ChatRequest, ChatResponse, HealthResponse  # noqa: E402
from agent.orchestrator import run_chat  # noqa: E402
from agent.tools_glossary import _GLOSSARY  # noqa: E402
from agent.tools_powerbi import MAX_ROWS  # noqa: E402

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
)
logger = logging.getLogger(__name__)

# ── App ───────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Clinical Operations Agent",
    description=(
        "Semantic-first clinical operations agent powered by Azure OpenAI "
        "and Power BI ExecuteQueries. For operational decision support only."
    ),
    version="0.2.0",
    contact={"name": "HLS Hackathon 2026"},
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Restrict in production
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)

# ── Static web UI ─────────────────────────────────────────────────────────────

_WEB_DIR = Path(os.environ.get("WEB_DIR", "")).resolve() \
    if os.environ.get("WEB_DIR") \
    else Path(__file__).resolve().parent.parent / "web"
if _WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(_WEB_DIR)), name="static")

# ── API key auth ──────────────────────────────────────────────────────────────

_API_KEY = os.environ.get("API_KEY", "demo")
_REQUIRE_API_KEY = os.environ.get("REQUIRE_API_KEY", "true").lower() != "false"


def _verify_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if not _REQUIRE_API_KEY:
        return
    if x_api_key != _API_KEY:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-API-Key header.",
        )


# ── In-memory session store ───────────────────────────────────────────────────

_sessions: dict[str, list[dict]] = {}
_sessions_lock = Lock()


def _get_history(conversation_id: str | None) -> list[dict]:
    if not conversation_id:
        return []
    with _sessions_lock:
        return list(_sessions.get(conversation_id, []))


def _save_history(conversation_id: str | None, history: list[dict]) -> None:
    if not conversation_id:
        return
    with _sessions_lock:
        _sessions[conversation_id] = history


# ── Routes ────────────────────────────────────────────────────────────────────

@app.get("/", include_in_schema=False, response_model=None)
async def root():
    """Serve the chat UI if available, otherwise redirect to /docs."""
    index = _WEB_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    return HTMLResponse(
        '<html><body><p>Chat UI not found. Visit <a href="/docs">/docs</a>.</p></body></html>'
    )


@app.post(
    "/chat",
    response_model=ChatResponse,
    summary="Ask a clinical operations question",
    dependencies=[Depends(_verify_api_key)],
)
def chat(request: ChatRequest) -> ChatResponse:
    """
    Accept a natural-language question about bed census, staffing, or discharge planning.
    Returns a structured response with narrative, KPIs, measure definitions,
    and the DAX query executed against the Power BI semantic model.
    """
    logger.info(
        "chat request – user=%s conversation=%s message=%.80s",
        request.user_id,
        request.conversation_id,
        request.message,
    )

    history = _get_history(request.conversation_id)
    response, updated_history = run_chat(request, history=history)
    _save_history(request.conversation_id, updated_history)

    logger.info(
        "chat response – kpis=%d measures=%d history_turns=%d",
        len(response.kpis),
        len(response.measures_used),
        len(updated_history) // 2,
    )
    return response


@app.get(
    "/health",
    response_model=HealthResponse,
    summary="Readiness / health check",
)
async def health() -> HealthResponse:
    """Returns service health and dependency status."""
    services: dict[str, str] = {
        "api": "ok",
        "glossary": f"ok ({len(_GLOSSARY)} measures loaded)",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "active_sessions": str(len(_sessions)),
    }

    pbi_configured = bool(
        os.environ.get("PBI_WORKSPACE_ID") and os.environ.get("PBI_DATASET_ID")
    )
    services["powerbi"] = "configured" if pbi_configured else "demo-mode (no credentials)"

    foundry_configured = bool(
        os.environ.get("FOUNDRY_BASE_URL")
        and "resource" not in os.environ.get("FOUNDRY_BASE_URL", "")
    )
    services["foundry"] = "configured" if foundry_configured else "check FOUNDRY_BASE_URL"

    return HealthResponse(status="ok", services=services)


@app.get(
    "/sessions",
    summary="List active conversation session IDs (debug)",
    dependencies=[Depends(_verify_api_key)],
)
async def list_sessions() -> dict:
    with _sessions_lock:
        return {
            "active_sessions": len(_sessions),
            "session_ids": list(_sessions.keys()),
        }


@app.delete(
    "/sessions/{conversation_id}",
    summary="Clear a conversation session",
    dependencies=[Depends(_verify_api_key)],
)
async def delete_session(conversation_id: str) -> dict:
    with _sessions_lock:
        existed = conversation_id in _sessions
        _sessions.pop(conversation_id, None)
    return {"cleared": existed, "conversation_id": conversation_id}


@app.get(
    "/schema",
    summary="Full semantic model schema (tables, columns, relationships, sample values)",
)
async def get_schema() -> dict:
    """
    Returns the complete table/column schema for the Synthea HLS DirectLake dataset,
    including relationship warnings, known categorical values, and data statistics.
    No authentication required — read-only metadata.
    """
    from agent.tools_powerbi import list_schema
    return list_schema()
