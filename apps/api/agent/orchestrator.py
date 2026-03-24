"""
Agent orchestrator.

Supports two LLM backends, selected automatically:
  1. Azure OpenAI (default) — uses cogfoundry + DefaultAzureCredential.
     Set AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_DEPLOYMENT.
  2. Anthropic API (fallback) — set ANTHROPIC_API_KEY to use directly.

Multi-turn:
  Pass `history` (list of {role, content} dicts from prior turns) to preserve
  conversation context across calls. The updated history is returned alongside
  the ChatResponse so callers can persist it.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

from .models import (
    ChatRequest, ChatResponse, ClarificationOption, ClarificationRequest,
    ConfidenceInfo, KPI, MeasureUsed,
)
from .prompts import OPENAI_TOOLS, TOOLS, build_system_prompt
from .tools_glossary import glossary_search
from .tools_powerbi import execute_dax, list_schema

logger = logging.getLogger(__name__)

_MAX_TOOL_ROUNDS = int(os.environ.get("AGENT_MAX_TOOL_ROUNDS", "6"))
# Max user/assistant pairs to retain in rolling window (keeps context manageable)
_MAX_HISTORY_PAIRS = int(os.environ.get("AGENT_MAX_HISTORY_PAIRS", "10"))


# ─────────────────────────────────────────────────────────────────────────────
# Tool dispatch (shared by both backends)
# ─────────────────────────────────────────────────────────────────────────────

def _dispatch_tool(name: str, inputs: dict[str, Any]) -> str:
    if name == "glossary_search":
        results = glossary_search(
            query=inputs.get("query", ""),
            top_k=inputs.get("top_k", 5),
        )
        return json.dumps({"measures": results}, ensure_ascii=False)

    if name == "powerbi_list_schema":
        return json.dumps(list_schema(), ensure_ascii=False)

    if name == "powerbi_execute_dax":
        dax = inputs.get("dax_query", "")
        if not dax.strip().upper().startswith("EVALUATE"):
            return json.dumps({"error": "DAX query must start with EVALUATE."})
        result = execute_dax(dax)
        return json.dumps(result, ensure_ascii=False, default=str)

    return json.dumps({"error": f"Unknown tool: {name}"})


# ─────────────────────────────────────────────────────────────────────────────
# Azure OpenAI backend
# ─────────────────────────────────────────────────────────────────────────────

def _run_azure_openai(
    system: str,
    user_message: str,
    history: list[dict] | None = None,
) -> tuple[str, list[dict]]:
    """Tool-calling loop using Azure OpenAI. Returns (raw_text, updated_history)."""
    from openai import AzureOpenAI

    endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT", "https://cogfoundry.cognitiveservices.azure.com/")
    deployment = os.environ.get("AZURE_OPENAI_DEPLOYMENT", "gpt-4.1")
    api_version = os.environ.get("AZURE_OPENAI_API_VERSION", "2025-01-01-preview")
    api_key = os.environ.get("AZURE_OPENAI_API_KEY")

    if api_key:
        client = AzureOpenAI(
            azure_endpoint=endpoint,
            api_key=api_key,
            api_version=api_version,
        )
    else:
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider
        credential = DefaultAzureCredential()
        token_provider = get_bearer_token_provider(
            credential, "https://cognitiveservices.azure.com/.default"
        )
        client = AzureOpenAI(
            azure_endpoint=endpoint,
            azure_ad_token_provider=token_provider,
            api_version=api_version,
        )

    # Build message list: system + rolling history + current user turn
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for turn in (history or []):
        messages.append(turn)
    messages.append({"role": "user", "content": user_message})

    last_text = ""

    for _round in range(_MAX_TOOL_ROUNDS):
        response = client.chat.completions.create(
            model=deployment,
            messages=messages,
            tools=OPENAI_TOOLS,
            tool_choice="auto",
            max_tokens=4096,
        )

        msg = response.choices[0].message
        finish_reason = response.choices[0].finish_reason
        logger.debug("Azure OpenAI round %d – finish_reason=%s", _round + 1, finish_reason)

        if msg.content:
            last_text = msg.content

        if finish_reason == "stop" or not msg.tool_calls:
            break

        # Append assistant message with tool_calls
        messages.append(msg.model_dump(exclude_none=True))

        # Execute each tool call
        for tc in msg.tool_calls:
            logger.info("Tool call: %s", tc.function.name)
            try:
                inputs = json.loads(tc.function.arguments)
            except json.JSONDecodeError:
                inputs = {}
            result = _dispatch_tool(tc.function.name, inputs)
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": result,
            })

    # Append this turn to the rolling history (user + assistant text only)
    updated_history = list(history or []) + [
        {"role": "user", "content": user_message},
        {"role": "assistant", "content": last_text},
    ]
    # Trim to rolling window
    max_items = _MAX_HISTORY_PAIRS * 2
    if len(updated_history) > max_items:
        updated_history = updated_history[-max_items:]

    return last_text, updated_history


# ─────────────────────────────────────────────────────────────────────────────
# Anthropic backend (used when ANTHROPIC_API_KEY is set)
# ─────────────────────────────────────────────────────────────────────────────

def _run_anthropic(
    system: str,
    user_message: str,
    history: list[dict] | None = None,
) -> tuple[str, list[dict]]:
    """Tool-calling loop using the Anthropic SDK. Returns (raw_text, updated_history)."""
    import anthropic

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    model = os.environ.get("FOUNDRY_DEPLOYMENT_NAME", "claude-sonnet-4-6")

    if api_key:
        client = anthropic.Anthropic(api_key=api_key)
    else:
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider
        foundry_url = os.environ.get("FOUNDRY_BASE_URL", "")
        credential = DefaultAzureCredential()
        token_provider = get_bearer_token_provider(credential, "https://ai.azure.com/.default")
        client = anthropic.Anthropic(base_url=foundry_url, auth_token=token_provider)

    # Build messages from history + current turn
    messages: list[dict[str, Any]] = []
    for turn in (history or []):
        messages.append(turn)
    messages.append({"role": "user", "content": user_message})

    last_text = ""

    for _round in range(_MAX_TOOL_ROUNDS):
        response = client.messages.create(
            model=model,
            max_tokens=4096,
            system=system,
            tools=TOOLS,
            messages=messages,
        )

        tool_uses = [b for b in response.content if b.type == "tool_use"]
        texts = [b.text for b in response.content if b.type == "text"]
        if texts:
            last_text = "\n".join(texts)

        if response.stop_reason == "end_turn" or not tool_uses:
            break

        messages.append({"role": "assistant", "content": response.content})
        tool_results = []
        for tu in tool_uses:
            logger.info("Tool call: %s", tu.name)
            result = _dispatch_tool(tu.name, tu.input)
            tool_results.append({"type": "tool_result", "tool_use_id": tu.id, "content": result})
        messages.append({"role": "user", "content": tool_results})

    updated_history = list(history or []) + [
        {"role": "user", "content": user_message},
        {"role": "assistant", "content": last_text},
    ]
    max_items = _MAX_HISTORY_PAIRS * 2
    if len(updated_history) > max_items:
        updated_history = updated_history[-max_items:]

    return last_text, updated_history


# ─────────────────────────────────────────────────────────────────────────────
# Response parser
# ─────────────────────────────────────────────────────────────────────────────

def _parse_response(raw: str) -> ChatResponse:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = "\n".join(l for l in cleaned.splitlines() if not l.strip().startswith("```"))

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        logger.warning("Could not parse model JSON: %s\nRaw: %.200s", exc, raw)
        return ChatResponse(
            answer=raw or "Agent did not return a parseable response.",
            warnings=[
                "Response could not be parsed as structured JSON.",
                "Not medical advice. For operational planning and decision support only.",
            ],
        )

    kpis = [KPI(**k) for k in data.get("kpis", [])]
    measures = [MeasureUsed(**m) for m in data.get("measures_used", [])]
    confidence_raw = data.get("confidence", {})
    confidence = ConfidenceInfo(
        level=confidence_raw.get("level", "low"),
        reasons=confidence_raw.get("reasons", []),
    )
    warnings = data.get("warnings", ["Not medical advice. For operational planning and decision support only."])

    # Parse optional clarification request
    clarification_needed: ClarificationRequest | None = None
    clar_raw = data.get("clarification_needed")
    if isinstance(clar_raw, dict) and clar_raw.get("question"):
        opts = [
            ClarificationOption(label=o.get("label", ""), value=o.get("value", o.get("label", "")))
            for o in clar_raw.get("options", [])
        ]
        clarification_needed = ClarificationRequest(
            question=clar_raw["question"],
            options=opts,
        )

    return ChatResponse(
        answer=data.get("answer", ""),
        kpis=kpis,
        measures_used=measures,
        dax_executed=data.get("dax_executed"),
        data_timestamp_utc=data.get(
            "data_timestamp_utc", datetime.now(timezone.utc).isoformat()
        ),
        confidence=confidence,
        warnings=warnings,
        clarification_needed=clarification_needed,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Public entry point
# ─────────────────────────────────────────────────────────────────────────────

def run_chat(
    request: ChatRequest,
    history: list[dict] | None = None,
) -> tuple[ChatResponse, list[dict]]:
    """
    Run one agent turn.

    Args:
        request: The incoming chat request.
        history: Prior conversation turns [{role, content}, ...] for multi-turn context.

    Returns:
        (ChatResponse, updated_history) — callers should persist updated_history
        keyed by conversation_id for subsequent turns.
    """
    ctx = request.context
    system = build_system_prompt(
        facility=ctx.facility or "Demo Hospital",
        units=ctx.units or [],
        horizon_hours=ctx.horizon_hours,
        dim_unit_table=os.environ.get("PBI_DIM_UNIT_TABLE", "DimUnit"),
        dim_unit_column=os.environ.get("PBI_DIM_UNIT_COLUMN", "UnitName"),
        dim_date_table=os.environ.get("PBI_DIM_DATE_TABLE", "DimDate"),
        dim_date_column=os.environ.get("PBI_DIM_DATE_COLUMN", "Date"),
    )

    context_hint = ""
    if ctx.units:
        context_hint += f" Focus on units: {', '.join(ctx.units)}."
    if ctx.horizon_hours != 24:
        context_hint += f" Forecast horizon: {ctx.horizon_hours} hours."
    user_message = request.message + context_hint

    # Backend selection priority:
    #   1. LLM_BACKEND env var ("azure-openai" or "anthropic") — explicit override
    #   2. ANTHROPIC_API_KEY that looks like a real Anthropic key (sk-ant-...)
    #   3. Default: Azure OpenAI
    backend = os.environ.get("LLM_BACKEND", "").lower()
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "")
    use_anthropic = (
        backend == "anthropic"
        or (backend == "" and anthropic_key.startswith("sk-ant-"))
    )

    try:
        if use_anthropic:
            logger.info("Using Anthropic backend")
            raw, updated_history = _run_anthropic(system, user_message, history)
        else:
            logger.info("Using Azure OpenAI backend (deployment: %s)",
                        os.environ.get("AZURE_OPENAI_DEPLOYMENT", "gpt-4.1"))
            raw, updated_history = _run_azure_openai(system, user_message, history)
    except Exception as exc:
        logger.exception("Agent loop failed: %s", exc)
        return (
            ChatResponse(
                answer=f"The agent encountered an error: {exc}",
                confidence=ConfidenceInfo(level="low", reasons=[str(exc)]),
                warnings=["Not medical advice. For operational planning and decision support only."],
            ),
            list(history or []),
        )

    return _parse_response(raw), updated_history
