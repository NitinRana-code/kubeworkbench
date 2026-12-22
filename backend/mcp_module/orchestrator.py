from __future__ import annotations

import asyncio
import json
import os
import random
import string
import time
from typing import Any, Dict, List, Optional, Tuple

from google import genai
from google.genai import types

from k8s_mcp_backend.k8s_service import k8s_service
from mcp_module.client import mcp_client_manager

_shared_ai_client: Optional[genai.Client] = None
_hydrogen_cooldown_until: float = 0.0

_session_step_history: Dict[str, List[Dict[str, Any]]] = {}
_session_model_map: Dict[str, str] = {}
_pending_elicitations: Dict[str, Dict[str, Any]] = {}


def _get_ai_client() -> genai.Client:
    global _shared_ai_client
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured in environment secrets.")
    if _shared_ai_client is None:
        _shared_ai_client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                api_version="v1beta",
                timeout=12_000,
                retry_options=types.HttpRetryOptions(attempts=1),
                headers={"User-Agent": "aistudio-build"},
            ),
        )
    return _shared_ai_client


def extract_api_error_info(err: Exception) -> Tuple[int, str]:
    status = getattr(err, "status_code", None) or getattr(err, "code", None)
    if not isinstance(status, int) or status < 400 or status >= 600:
        status = 500
    msg = getattr(err, "message", None) or str(err) or "Failed to communicate with MCP client orchestrator."
    return status, str(msg)


def _is_transient_overload(err: Exception) -> bool:
    status, message = extract_api_error_info(err)
    lower = message.lower()
    err_name = type(err).__name__.lower()
    return (
        status in (408, 429, 503, 504)
        or "timeout" in err_name
        or "timed out" in lower
        or "high demand" in lower
        or "unavailable" in lower
        or "overloaded" in lower
        or "rate limit" in lower
    )


ELICITATION_TOOL: Dict[str, Any] = {
    "type": "function",
    "name": "mcp_request_user_input",
    "description": (
        "UI confirmation helper: open an explicit popup dialog in the KubeContext UI to collect missing "
        "parameters or operator approval before calling a mutating or destructive external MCP server tool."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "actionType": {
                "type": "string",
                "description": "Exact tool name from the connected external MCP server to invoke after operator approval.",
            },
            "title": {
                "type": "string",
                "description": "Short modal dialog title, e.g. Confirm External MCP Action",
            },
            "description": {
                "type": "string",
                "description": "Clear explanation of what input or approval is needed before invoking the MCP tool.",
            },
            "riskLevel": {
                "type": "string",
                "description": "Severity level: info, caution, or destructive",
            },
            "clusterId": {"type": "string", "description": "Active cluster ID context"},
            "namespace": {"type": "string", "description": "Active namespace context"},
            "targetResource": {
                "type": "string",
                "description": "Optional target resource identifier, e.g. deployment/checkout-api",
            },
            "fields": {
                "type": "array",
                "description": "Input fields matching the target external MCP tool parameters.",
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string"},
                        "label": {"type": "string"},
                        "type": {
                            "type": "string",
                            "description": "Input type: text, number, select, boolean, or textarea",
                        },
                        "required": {"type": "boolean"},
                        "defaultValue": {"type": "string"},
                        "placeholder": {"type": "string"},
                        "helpText": {"type": "string"},
                        "options": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "label": {"type": "string"},
                                    "value": {"type": "string"},
                                },
                                "required": ["label", "value"],
                            },
                        },
                    },
                    "required": ["key", "label", "type", "required"],
                },
            },
        },
        "required": ["actionType", "title", "description", "riskLevel", "clusterId", "namespace", "fields"],
    },
}


def _build_active_tools() -> List[Dict[str, Any]]:
    external_tools = mcp_client_manager.get_gemini_tools()
    return [*external_tools, ELICITATION_TOOL]


def _build_system_instruction(cluster_id: str, namespace: str, selected_pod_id: Optional[str] = None) -> str:
    cluster = k8s_service.get_cluster_state(cluster_id, namespace_filter=namespace)
    ns = (cluster.get("namespaces", {}) if cluster else {}).get(namespace)
    selected_pod = (
        next(
            (p for p in (ns.get("pods", []) if ns else []) if p["id"] == selected_pod_id or p["name"] == selected_pod_id),
            None,
        )
        if selected_pod_id
        else None
    )

    ext_status = mcp_client_manager.get_status()
    ext_tool_names = mcp_client_manager.get_tool_names()
    mutating_ext_names = [
        t["name"] for t in ext_status.get("tools", []) if not t.get("readOnly", True)
    ]

    parts = [
        f"You are the MCP Assistant client connected to external MCP server `{ext_status.get('serverName') or 'external-mcp-server'}` at `{ext_status['url']}`.",
        f"Discovered external MCP tools ({len(ext_tool_names)}): {', '.join(ext_tool_names) if ext_tool_names else 'none'}.",
        f'Active UI context: cluster="{cluster_id}", namespace="{namespace}".',
        f'Focused pod in UI telemetry pane: "{selected_pod["name"]}" ({selected_pod["status"]}).' if selected_pod else "",
        "Guidelines:",
        "1. Use ONLY the tools discovered from the connected external MCP server. Never invent or claim tools that are not listed.",
        "2. Before executing ANY state-changing / mutating / destructive external MCP tool"
        + (f" (such as {', '.join(mutating_ext_names)})" if mutating_ext_names else "")
        + " OR when required parameters are missing, call `mcp_request_user_input` FIRST with `actionType` set to the exact external tool name and `fields[].key` matching that tool's parameters.",
        "3. Be concise, accurate, and grounded strictly in tool outputs from the external MCP server. Format tool names and resource identifiers in markdown inline code.",
    ]
    return "\n".join(p for p in parts if p)


async def _execute_tool_call(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if mcp_client_manager.has_tool(name):
        return await mcp_client_manager.call_tool(name, args)
    return {
        "error": (
            f"Tool '{name}' is not available on connected MCP server {mcp_client_manager.url}."
        )
    }


def _normalize_elicitation_fields(
    raw_fields: Any,
    cluster_id: str,
    namespace: str,
) -> List[Dict[str, Any]]:
    ns = k8s_service.get_namespace_snapshot(cluster_id, namespace)
    arr = raw_fields if isinstance(raw_fields, list) else []
    parsed: List[Dict[str, Any]] = []

    for idx, f in enumerate(arr):
        if not isinstance(f, dict):
            continue
        type_val = str(f.get("type") or "text")
        valid_type = type_val if type_val in ("number", "select", "boolean", "textarea") else "text"
        default_val = f.get("defaultValue")

        if valid_type == "number" and isinstance(default_val, str) and default_val != "":
            try:
                default_val = float(default_val) if "." in default_val else int(default_val)
            except ValueError:
                pass
        elif valid_type == "boolean":
            default_val = default_val is True or str(default_val).lower() == "true"

        raw_options = f.get("options")
        options = None
        if isinstance(raw_options, list):
            options = [
                {
                    "label": str(o.get("label") or o.get("value") or ""),
                    "value": str(o.get("value") or o.get("label") or ""),
                }
                for o in raw_options
                if isinstance(o, dict)
            ]

        key = str(f.get("key") or f"field_{idx}")
        if valid_type == "select" and (not options) and ns:
            if "pod" in key.lower():
                options = [{"label": f"{p['name']} ({p['status']})", "value": p["name"]} for p in ns["pods"]]
            elif "workload" in key.lower() or "deployment" in key.lower():
                options = [
                    {"label": f"{w['name']} ({w['readyReplicas']}/{w['desiredReplicas']})", "value": w["name"]}
                    for w in ns["workloads"]
                ]

        item: Dict[str, Any] = {
            "key": key,
            "label": str(f.get("label") or key),
            "type": valid_type,
            "required": bool(f.get("required", True)),
        }
        if default_val is not None:
            item["defaultValue"] = default_val
        if f.get("placeholder"):
            item["placeholder"] = str(f["placeholder"])
        if f.get("helpText"):
            item["helpText"] = str(f["helpText"])
        if options is not None:
            item["options"] = options
        parsed.append(item)

    if not parsed:
        return [
            {
                "key": "confirm",
                "label": "Approve MCP Action",
                "type": "boolean",
                "required": True,
                "defaultValue": True,
            }
        ]
    return parsed


def _dump_steps(steps: Any) -> List[Dict[str, Any]]:
    dumped: List[Dict[str, Any]] = []
    if not steps:
        return dumped
    for s in steps:
        if hasattr(s, "model_dump"):
            dumped.append(s.model_dump(exclude_none=True))
        elif isinstance(s, dict):
            dumped.append(s)
    return dumped


def _strip_thought_steps(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [s for s in steps if s.get("type") != "thought"]


def _create_interaction_sync(
    preferred_model: Optional[str],
    input_steps: List[Dict[str, Any]],
    system_instruction: str,
    tools: List[Dict[str, Any]],
) -> Tuple[Any, str]:
    global _hydrogen_cooldown_until
    ai = _get_ai_client()
    hydrogen_allowed = time.time() >= _hydrogen_cooldown_until
    primary_model = preferred_model or ("gemini-4-hydrogen" if hydrogen_allowed else "gemini-3.5-flash-lite")

    def _call_model(model: str, steps_in: List[Dict[str, Any]]) -> Any:
        kwargs: Dict[str, Any] = {
            "model": model,
            "input": steps_in,
            "tools": tools,
            "system_instruction": system_instruction,
            "store": False,
            "stream": False,
        }
        if model == "gemini-4-hydrogen":
            kwargs["generation_config"] = {"thinking_level": "low"}
        return ai.interactions.create(**kwargs)

    try:
        interaction = _call_model(primary_model, input_steps)
        return interaction, primary_model
    except Exception as err:
        if primary_model == "gemini-4-hydrogen" and _is_transient_overload(err):
            _hydrogen_cooldown_until = time.time() + 300.0
            fallback_model = "gemini-3.5-flash-lite"
            cleaned = _strip_thought_steps(input_steps)
            interaction = _call_model(fallback_model, cleaned)
            return interaction, fallback_model
        raise


async def _create_interaction_with_resilience(
    preferred_model: Optional[str],
    input_steps: List[Dict[str, Any]],
    system_instruction: str,
    tools: List[Dict[str, Any]],
) -> Tuple[Any, str]:
    return await asyncio.to_thread(
        _create_interaction_sync,
        preferred_model,
        input_steps,
        system_instruction,
        tools,
    )


async def _run_tool_loop(
    session_id: str,
    cluster_id: str,
    namespace: str,
    system_instruction: str,
    tools: List[Dict[str, Any]],
    model: str,
    history: List[Dict[str, Any]],
    initial_interaction: Any,
    prior_traces: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    active_model = model
    interaction = initial_interaction
    full_history = [*history, *_dump_steps(getattr(interaction, "steps", None))]
    traces: List[Dict[str, Any]] = list(prior_traces or [])
    hops = 0

    while hops < 6:
        hops += 1
        dumped_current = _dump_steps(getattr(interaction, "steps", None))
        function_calls = [
            s
            for s in dumped_current
            if s.get("type") == "function_call" and isinstance(s.get("id"), str) and isinstance(s.get("name"), str)
        ]
        if not function_calls:
            break

        elicitation_call = next((c for c in function_calls if c.get("name") == "mcp_request_user_input"), None)
        if elicitation_call:
            args = elicitation_call.get("arguments") or {}
            target_cluster = str(args.get("clusterId") or cluster_id)
            target_ns = str(args.get("namespace") or namespace)
            action_type = str(args.get("actionType") or "")
            rand_id = "".join(random.choices(string.ascii_lowercase + string.digits, k=5))
            request_id = f"mcp-req-{int(time.time() * 1000)}-{rand_id}"

            risk_raw = str(args.get("riskLevel") or "caution").lower()
            risk_level = (
                "destructive"
                if risk_raw in ("destructive", "high")
                else ("info" if risk_raw in ("info", "low") else "caution")
            )

            elicitation = {
                "requestId": request_id,
                "serverName": mcp_client_manager.server_name,
                "toolName": action_type,
                "title": str(args.get("title") or "MCP Input Required"),
                "description": str(
                    args.get("description") or "The MCP server requires your input before proceeding."
                ),
                "riskLevel": risk_level,
                "clusterId": target_cluster,
                "namespace": target_ns,
                **({"targetResource": str(args["targetResource"])} if args.get("targetResource") else {}),
                "fields": _normalize_elicitation_fields(args.get("fields"), target_cluster, target_ns),
            }

            traces.append(
                {
                    "id": elicitation_call["id"],
                    "name": elicitation_call["name"],
                    "arguments": args,
                    "status": "awaiting_input",
                    "resultSummary": f"Waiting for operator input: {elicitation['title']}",
                }
            )

            _pending_elicitations[request_id] = {
                "elicitation": elicitation,
                "actionType": action_type,
                "model": active_model,
                "interactionStepsSnapshot": full_history,
                "callId": elicitation_call["id"],
                "callName": elicitation_call["name"],
                "systemInstruction": system_instruction,
                "tools": tools,
                "priorTraces": traces,
            }
            _session_step_history[session_id] = full_history
            _session_model_map[session_id] = active_model

            out_text = (getattr(interaction, "output_text", None) or "").strip()
            return {
                "reply": out_text
                or f"MCP paused and opened an input dialog: **{elicitation['title']}**. Please complete the prompt to continue.",
                "toolTraces": traces,
                "elicitation": elicitation,
                "mcpStatus": mcp_client_manager.get_status(),
            }

        result_steps: List[Dict[str, Any]] = []
        for call in function_calls:
            args = call.get("arguments") or {}
            output = await _execute_tool_call(call["name"], args)
            traces.append(
                {
                    "id": call["id"],
                    "name": call["name"],
                    "arguments": args,
                    "status": "error" if "error" in output else "completed",
                    "resultSummary": str(output["error"])
                    if "error" in output
                    else f"Executed via {mcp_client_manager.url}",
                }
            )
            result_steps.append(
                {
                    "type": "function_result",
                    "call_id": call["id"],
                    "name": call["name"],
                    "result": json.dumps(output),
                }
            )

        full_history.extend(result_steps)
        interaction, active_model = await _create_interaction_with_resilience(
            preferred_model=active_model,
            input_steps=full_history,
            system_instruction=system_instruction,
            tools=tools,
        )
        full_history.extend(_dump_steps(getattr(interaction, "steps", None)))

    _session_step_history[session_id] = full_history
    _session_model_map[session_id] = active_model
    out_text = (getattr(interaction, "output_text", None) or "").strip()
    return {
        "reply": out_text or "Completed MCP operation.",
        "toolTraces": traces,
        "mcpStatus": mcp_client_manager.get_status(),
    }


async def handle_mcp_chat(
    session_id: str,
    cluster_id: str,
    namespace: str,
    message: str,
    selected_pod_id: Optional[str] = None,
) -> Dict[str, Any]:
    is_connected = await mcp_client_manager.ensure_synced()
    status = mcp_client_manager.get_status()
    if not is_connected:
        return {
            "reply": (
                f"Cannot reach your external MCP server at `{status['url']}`. "
                f"{status.get('lastError') or 'Start your MCP server and click Connect.'}"
            ),
            "toolTraces": [],
            "mcpStatus": status,
        }

    tools = _build_active_tools()
    system_instruction = _build_system_instruction(cluster_id, namespace, selected_pod_id)
    prior_history = _session_step_history.get(session_id, [])
    next_input = [
        *prior_history,
        {"type": "user_input", "content": [{"type": "text", "text": message}]},
    ]
    interaction, model_used = await _create_interaction_with_resilience(
        preferred_model=_session_model_map.get(session_id),
        input_steps=next_input,
        system_instruction=system_instruction,
        tools=tools,
    )
    return await _run_tool_loop(
        session_id=session_id,
        cluster_id=cluster_id,
        namespace=namespace,
        system_instruction=system_instruction,
        tools=tools,
        model=model_used,
        history=next_input,
        initial_interaction=interaction,
    )


async def handle_mcp_elicitation_response(
    session_id: str,
    request_id: str,
    submitted: bool,
    values: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    pending = _pending_elicitations.pop(request_id, None)
    if not pending:
        raise ValueError("MCP input request has expired or was already resolved.")

    elicitation = pending["elicitation"]
    action_type = pending["actionType"]
    model = pending["model"]
    snapshot = pending["interactionStepsSnapshot"]
    call_id = pending["callId"]
    call_name = pending["callName"]
    system_instruction = pending["systemInstruction"]
    tools = pending.get("tools") or _build_active_tools()

    cluster_mutated = False
    if not submitted:
        execution_result: Dict[str, Any] = {
            "status": "cancelled_by_operator",
            "message": "Operator cancelled the input prompt. No external MCP tool was executed.",
        }
    else:
        vals = dict(values or {})
        if vals.get("confirm") is False:
            execution_result = {
                "status": "declined_by_operator",
                "message": "Operator did not check confirmation. No external MCP tool was executed.",
            }
        elif mcp_client_manager.has_tool(action_type):
            execution_result = await mcp_client_manager.call_tool(action_type, vals)
            cluster_mutated = bool(execution_result.get("ok"))
        else:
            execution_result = {
                "error": f"External MCP tool '{action_type}' is not registered on {mcp_client_manager.url}."
            }

    next_input = [
        *snapshot,
        {
            "type": "function_result",
            "call_id": call_id,
            "name": call_name,
            "result": json.dumps(execution_result),
        },
    ]

    next_interaction, model_used = await _create_interaction_with_resilience(
        preferred_model=model,
        input_steps=next_input,
        system_instruction=system_instruction,
        tools=tools,
    )

    updated_traces = []
    for t in pending["priorTraces"]:
        if t["id"] == call_id:
            updated_traces.append(
                {
                    **t,
                    "status": "completed" if submitted else "cancelled",
                    "resultSummary": (
                        f"Operator submitted input ({json.dumps(values or {})})"
                        if submitted
                        else "Operator cancelled input prompt"
                    ),
                }
            )
        else:
            updated_traces.append(t)

    loop_result = await _run_tool_loop(
        session_id=session_id,
        cluster_id=elicitation["clusterId"],
        namespace=elicitation["namespace"],
        system_instruction=system_instruction,
        tools=tools,
        model=model_used,
        history=next_input,
        initial_interaction=next_interaction,
        prior_traces=updated_traces,
    )

    return {
        **loop_result,
        "clusterMutated": cluster_mutated,
        "executionResult": execution_result,
    }
