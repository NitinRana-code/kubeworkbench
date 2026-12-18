from __future__ import annotations

import json
import os
import random
import string
import time
from typing import Any, Dict, List, Optional, Tuple

from google import genai
from google.genai import types

from k8s_mcp_backend.k8s_service import k8s_service
from k8s_mcp_backend.mcp_server import (
    mcp_delete_pod,
    mcp_get_cluster_resources,
    mcp_get_pod_logs,
    mcp_restart_pod,
    mcp_scale_workload,
    mcp_update_workload_image,
)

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
    msg = getattr(err, "message", None) or str(err) or "Failed to communicate with Kubernetes MCP server."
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


MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "name": "mcp_get_cluster_resources",
        "description": (
            "Inspect Kubernetes resources (nodes, ingresses, services, deployments, statefulsets, pods, "
            "configmaps, secrets, pvcs) in a cluster and namespace via the Python Kubernetes client."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "clusterId": {
                    "type": "string",
                    "description": "Cluster ID / context identifier",
                },
                "namespace": {
                    "type": "string",
                    "description": "Kubernetes namespace name",
                },
                "resourceKind": {
                    "type": "string",
                    "description": "Optional filter: all, pods, workloads, services, ingresses, nodes, configs",
                },
            },
            "required": ["clusterId", "namespace"],
        },
    },
    {
        "type": "function",
        "name": "mcp_get_pod_logs",
        "description": "Fetch recent container logs and current CPU/memory metrics for a specific pod in the cluster.",
        "parameters": {
            "type": "object",
            "properties": {
                "clusterId": {"type": "string", "description": "Cluster ID"},
                "namespace": {"type": "string", "description": "Namespace name"},
                "podNameOrId": {"type": "string", "description": "Exact pod name or pod ID"},
                "tailLines": {"type": "number", "description": "Number of recent log lines to return (default 15)"},
            },
            "required": ["clusterId", "namespace", "podNameOrId"],
        },
    },
    {
        "type": "function",
        "name": "mcp_request_user_input",
        "description": (
            "Open an explicit popup dialog in the UI to request structured user input, missing parameters, or human "
            "confirmation from the operator before performing any cluster mutation (scaling deployments, restarting pods, "
            "deleting pods, rolling out a new image) or when clarification is required."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "actionType": {
                    "type": "string",
                    "description": "Action category: scale_workload, restart_pod, delete_pod, update_image, or custom_input",
                },
                "title": {
                    "type": "string",
                    "description": "Short modal dialog title, e.g. Confirm Deployment Scale",
                },
                "description": {
                    "type": "string",
                    "description": "Clear explanation of what input or approval the MCP server needs and its operational impact.",
                },
                "riskLevel": {
                    "type": "string",
                    "description": "Severity level: info, caution, or destructive",
                },
                "clusterId": {"type": "string", "description": "Target cluster ID"},
                "namespace": {"type": "string", "description": "Target namespace"},
                "targetResource": {
                    "type": "string",
                    "description": "Target resource identifier, e.g. deployment/checkout-api",
                },
                "fields": {
                    "type": "array",
                    "description": "Structured input fields to display in the popup dialog.",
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
    },
]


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

    workloads = ns.get("workloads", []) if ns else []
    workload_summary = (
        "; ".join(
            f"{w['kind']}/{w['name']} ({w['readyReplicas']}/{w['desiredReplicas']} ready, image={w['image']}, status={w['status']})"
            for w in workloads
        )
        or "none"
    )

    pods = ns.get("pods", []) if ns else []
    pod_summary = (
        "; ".join(
            f"{p['name']} [status={p['status']}, restarts={p['restarts']}, cpu={p['cpuCurrentMillicores']}m/{p['cpuLimitMillicores']}m, mem={p['memCurrentMiB']}Mi/{p['memLimitMiB']}Mi]"
            for p in pods
        )
        or "none"
    )

    parts = [
        f"You are the Kubernetes MCP Server Assistant embedded in KubeContext (backend mode: {k8s_service.mode}).",
        f'Active context: cluster="{cluster_id}" ({cluster.get("provider", "k8s") if cluster else "k8s"} {cluster.get("region", "") if cluster else ""}), namespace="{namespace}".',
        f'Currently focused pod in telemetry pane: "{selected_pod["name"]}" ({selected_pod["status"]}).' if selected_pod else "",
        f"Known workloads in {namespace}: {workload_summary}.",
        f"Known pods in {namespace}: {pod_summary}.",
        "Guidelines:",
        "1. Always use mcp_get_cluster_resources or mcp_get_pod_logs to inspect live state and logs when diagnosing issues or answering questions.",
        "2. CRITICAL MCP RULE: Whenever the user asks to perform ANY state-changing / mutating operation (scaling a deployment/statefulset, restarting a pod, deleting a pod, updating an image, or applying changes) OR when any required parameter is ambiguous or missing, you MUST invoke `mcp_request_user_input` FIRST to open the explicit confirmation/input popup dialog for the operator.",
        "3. When calling `mcp_request_user_input`, provide clean, accurate `fields` matching the action:",
        "   - For `scale_workload`: include `workloadName` (select of workloads or prefilled defaultValue), `replicas` (number), and `reason` (text).",
        "   - For `restart_pod`: include `podName` (select of pods or prefilled defaultValue), `reason` (text), and `confirm` (boolean).",
        "   - For `delete_pod`: include `podName` (select of pods or prefilled defaultValue), `forceReplace` (boolean), and `confirm` (boolean).",
        "   - For `update_image`: include `workloadName` (select or text), `newImage` (text), and `confirm` (boolean).",
        "4. Be concise, accurate, and grounded strictly in the tool outputs. Format resource names and commands in markdown inline code.",
    ]
    return "\n".join(p for p in parts if p)


def _execute_read_tool(name: str, args: Dict[str, Any], fallback_cluster: str, fallback_ns: str) -> Dict[str, Any]:
    cluster_id = str(args.get("clusterId") or fallback_cluster)
    namespace = str(args.get("namespace") or fallback_ns)

    if name == "mcp_get_cluster_resources":
        return mcp_get_cluster_resources(
            cluster_id=cluster_id,
            namespace=namespace,
            resource_kind=str(args.get("resourceKind") or "all"),
        )

    if name == "mcp_get_pod_logs":
        return mcp_get_pod_logs(
            cluster_id=cluster_id,
            namespace=namespace,
            pod_name_or_id=str(args.get("podNameOrId") or ""),
            tail_lines=int(args.get("tailLines") or 15),
        )

    return {"error": f"Unknown tool: {name}"}


def _normalize_elicitation_fields(
    raw_fields: Any,
    cluster_id: str,
    namespace: str,
    action_type: str,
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
        if "scale" in action_type and ns and ns["workloads"]:
            w0 = ns["workloads"][0]
            return [
                {
                    "key": "workloadName",
                    "label": "Target Workload",
                    "type": "select",
                    "required": True,
                    "defaultValue": w0["name"],
                    "options": [
                        {"label": f"{w['name']} ({w['readyReplicas']}/{w['desiredReplicas']})", "value": w["name"]}
                        for w in ns["workloads"]
                    ],
                },
                {
                    "key": "replicas",
                    "label": "Desired Replicas",
                    "type": "number",
                    "required": True,
                    "defaultValue": w0["desiredReplicas"],
                },
            ]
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


def _create_interaction_with_resilience(
    preferred_model: Optional[str],
    input_steps: List[Dict[str, Any]],
    system_instruction: str,
) -> Tuple[Any, str]:
    global _hydrogen_cooldown_until
    ai = _get_ai_client()
    hydrogen_allowed = time.time() >= _hydrogen_cooldown_until
    primary_model = preferred_model or ("gemini-4-hydrogen" if hydrogen_allowed else "gemini-3.5-flash-lite")

    def _call_model(model: str, steps_in: List[Dict[str, Any]]) -> Any:
        kwargs: Dict[str, Any] = {
            "model": model,
            "input": steps_in,
            "tools": MCP_TOOLS,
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


def _run_tool_loop(
    session_id: str,
    cluster_id: str,
    namespace: str,
    system_instruction: str,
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

    while hops < 5:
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
            action_type = str(args.get("actionType") or "custom_input")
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
                "serverName": "kubernetes-mcp-server",
                "toolName": action_type,
                "title": str(args.get("title") or "MCP Input Required"),
                "description": str(
                    args.get("description") or "The Kubernetes MCP server requires your input before proceeding."
                ),
                "riskLevel": risk_level,
                "clusterId": target_cluster,
                "namespace": target_ns,
                **({"targetResource": str(args["targetResource"])} if args.get("targetResource") else {}),
                "fields": _normalize_elicitation_fields(args.get("fields"), target_cluster, target_ns, action_type),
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
                "priorTraces": traces,
            }
            _session_step_history[session_id] = full_history
            _session_model_map[session_id] = active_model

            out_text = (getattr(interaction, "output_text", None) or "").strip()
            return {
                "reply": out_text
                or f"MCP server paused and opened an input dialog: **{elicitation['title']}**. Please complete the prompt to continue.",
                "toolTraces": traces,
                "elicitation": elicitation,
            }

        result_steps: List[Dict[str, Any]] = []
        for call in function_calls:
            args = call.get("arguments") or {}
            output = _execute_read_tool(call["name"], args, cluster_id, namespace)
            traces.append(
                {
                    "id": call["id"],
                    "name": call["name"],
                    "arguments": args,
                    "status": "error" if "error" in output else "completed",
                    "resultSummary": str(output["error"])
                    if "error" in output
                    else f"Inspected {args.get('namespace') or namespace} resources",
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
        interaction, active_model = _create_interaction_with_resilience(
            preferred_model=active_model,
            input_steps=full_history,
            system_instruction=system_instruction,
        )
        full_history.extend(_dump_steps(getattr(interaction, "steps", None)))

    _session_step_history[session_id] = full_history
    _session_model_map[session_id] = active_model
    out_text = (getattr(interaction, "output_text", None) or "").strip()
    return {
        "reply": out_text or "Completed Kubernetes MCP operation.",
        "toolTraces": traces,
    }


def handle_mcp_chat(
    session_id: str,
    cluster_id: str,
    namespace: str,
    message: str,
    selected_pod_id: Optional[str] = None,
) -> Dict[str, Any]:
    system_instruction = _build_system_instruction(cluster_id, namespace, selected_pod_id)
    prior_history = _session_step_history.get(session_id, [])
    next_input = [
        *prior_history,
        {"type": "user_input", "content": [{"type": "text", "text": message}]},
    ]
    interaction, model_used = _create_interaction_with_resilience(
        preferred_model=_session_model_map.get(session_id),
        input_steps=next_input,
        system_instruction=system_instruction,
    )
    return _run_tool_loop(
        session_id=session_id,
        cluster_id=cluster_id,
        namespace=namespace,
        system_instruction=system_instruction,
        model=model_used,
        history=next_input,
        initial_interaction=interaction,
    )


def handle_mcp_elicitation_response(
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

    cluster_mutated = False
    if not submitted:
        execution_result: Dict[str, Any] = {
            "status": "cancelled_by_operator",
            "message": "Operator cancelled the input prompt. No cluster resources were modified.",
        }
    else:
        vals = values or {}
        lower_action = action_type.lower()
        target_res = elicitation.get("targetResource") or ""
        target_tail = target_res.split("/")[-1] if target_res else ""

        if vals.get("confirm") is False:
            execution_result = {
                "status": "declined_by_operator",
                "message": "Operator did not check confirmation. No cluster resources were modified.",
            }
        elif "scale" in lower_action:
            workload_name = str(vals.get("workloadName") or vals.get("deployment") or vals.get("name") or target_tail)
            replicas = int(float(vals.get("replicas") or vals.get("replicaCount") or 2))
            execution_result = mcp_scale_workload(
                elicitation["clusterId"], elicitation["namespace"], workload_name, replicas
            )
            cluster_mutated = bool(execution_result.get("ok"))
        elif "restart" in lower_action:
            pod_name = str(vals.get("podName") or vals.get("pod") or target_tail)
            reason = str(vals["reason"]) if vals.get("reason") else "operator request"
            execution_result = mcp_restart_pod(
                elicitation["clusterId"], elicitation["namespace"], pod_name, reason=reason
            )
            cluster_mutated = bool(execution_result.get("ok"))
        elif "delete" in lower_action:
            pod_name = str(vals.get("podName") or vals.get("pod") or target_tail)
            force_replace = vals.get("forceReplace") is not False
            execution_result = mcp_delete_pod(
                elicitation["clusterId"], elicitation["namespace"], pod_name, force_replace=force_replace
            )
            cluster_mutated = bool(execution_result.get("ok"))
        elif "image" in lower_action or "rollout" in lower_action:
            workload_name = str(vals.get("workloadName") or vals.get("deployment") or target_tail)
            new_image = str(vals.get("newImage") or vals.get("image") or "")
            execution_result = mcp_update_workload_image(
                elicitation["clusterId"], elicitation["namespace"], workload_name, new_image
            )
            cluster_mutated = bool(execution_result.get("ok"))
        else:
            execution_result = {"status": "input_received", "operatorInput": vals}

    next_input = [
        *snapshot,
        {
            "type": "function_result",
            "call_id": call_id,
            "name": call_name,
            "result": json.dumps(execution_result),
        },
    ]

    next_interaction, model_used = _create_interaction_with_resilience(
        preferred_model=model,
        input_steps=next_input,
        system_instruction=system_instruction,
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

    loop_result = _run_tool_loop(
        session_id=session_id,
        cluster_id=elicitation["clusterId"],
        namespace=elicitation["namespace"],
        system_instruction=system_instruction,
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
