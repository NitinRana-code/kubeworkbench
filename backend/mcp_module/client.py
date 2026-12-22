from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

DEFAULT_MCP_SERVER_URL = "http://localhost:8000/mcp"

_MUTATING_NAME_RE = re.compile(
    r"(^|_|-)(delete|remove|kill|destroy|drain|cordon|uncordon|taint|scale|restart|rollout|update|patch|apply|create|exec|edit|set|put|post|write|reset|terminate)(_|-|$)",
    re.IGNORECASE,
)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _format_exc_message(err: BaseException) -> str:
    if isinstance(err, BaseExceptionGroup) and err.exceptions:
        parts = [_format_exc_message(sub) for sub in err.exceptions]
        unique = list(dict.fromkeys(p for p in parts if p))
        return "; ".join(unique) or str(err)
    cause = getattr(err, "__cause__", None) or getattr(err, "__context__", None)
    text = str(err).strip()
    if not text and cause is not None:
        return _format_exc_message(cause)
    return text or type(err).__name__


def normalize_mcp_url(raw_url: Optional[str]) -> str:
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return DEFAULT_MCP_SERVER_URL
    if not re.match(r"^https?://", cleaned, re.IGNORECASE):
        cleaned = f"http://{cleaned}"
    return cleaned


def _resolve_refs(schema: Any, defs: Dict[str, Any], depth: int = 0) -> Any:
    if depth > 8 or not isinstance(schema, dict):
        return schema
    if "$ref" in schema and isinstance(schema["$ref"], str):
        ref_name = schema["$ref"].split("/")[-1]
        target = defs.get(ref_name)
        if isinstance(target, dict):
            merged = {**target, **{k: v for k, v in schema.items() if k != "$ref"}}
            return _resolve_refs(merged, defs, depth + 1)
    return {k: _resolve_refs(v, defs, depth + 1) if isinstance(v, (dict, list)) else v for k, v in schema.items()}


def sanitize_schema_for_gemini(raw_schema: Any) -> Dict[str, Any]:
    """Convert an arbitrary MCP JSON Schema into a Gemini-compatible function parameter schema."""
    if not isinstance(raw_schema, dict):
        return {"type": "object", "properties": {}}

    defs: Dict[str, Any] = {}
    if isinstance(raw_schema.get("$defs"), dict):
        defs.update(raw_schema["$defs"])
    if isinstance(raw_schema.get("definitions"), dict):
        defs.update(raw_schema["definitions"])

    resolved = _resolve_refs(raw_schema, defs) if defs else dict(raw_schema)

    def _clean(node: Any) -> Any:
        if isinstance(node, list):
            return [_clean(item) for item in node]
        if not isinstance(node, dict):
            return node

        # Handle simple anyOf / oneOf nullable types from Pydantic (e.g. Optional[str])
        for union_key in ("anyOf", "oneOf"):
            variants = node.get(union_key)
            if isinstance(variants, list):
                non_null = [v for v in variants if isinstance(v, dict) and v.get("type") != "null"]
                if non_null:
                    chosen = dict(non_null[0])
                    if "description" in node and "description" not in chosen:
                        chosen["description"] = node["description"]
                    return _clean(chosen)

        allowed_keys = {
            "type",
            "description",
            "properties",
            "required",
            "items",
            "enum",
            "default",
            "format",
        }
        cleaned: Dict[str, Any] = {}
        for k, v in node.items():
            if k not in allowed_keys:
                continue
            if k == "properties" and isinstance(v, dict):
                cleaned["properties"] = {
                    str(pk): _clean(pv) for pk, pv in v.items() if isinstance(pv, dict)
                }
            elif k == "items" and isinstance(v, dict):
                cleaned["items"] = _clean(v)
            elif k == "required" and isinstance(v, list):
                cleaned["required"] = [str(r) for r in v if isinstance(r, str)]
            else:
                cleaned[k] = v

        if "type" not in cleaned and "properties" in cleaned:
            cleaned["type"] = "object"
        if cleaned.get("type") == "array" and "items" not in cleaned:
            cleaned["items"] = {"type": "string"}
        return cleaned

    out = _clean(resolved)
    if not isinstance(out, dict):
        return {"type": "object", "properties": {}}
    if out.get("type") != "object":
        out["type"] = "object"
    if not isinstance(out.get("properties"), dict):
        out["properties"] = {}
    return out


def _infer_is_mutating(tool_name: str, annotations: Optional[Dict[str, Any]]) -> bool:
    if annotations:
        if annotations.get("readOnlyHint") is True:
            return False
        if annotations.get("destructiveHint") is True:
            return True
        if annotations.get("readOnlyHint") is False:
            return True
    return bool(_MUTATING_NAME_RE.search(tool_name))


def _serialize_tool_result(result: Any) -> Dict[str, Any]:
    is_error = bool(getattr(result, "is_error", False))
    structured = getattr(result, "structured_content", None)
    blocks = getattr(result, "content", None) or []

    text_parts: List[str] = []
    parsed_json: List[Any] = []
    for block in blocks:
        text_val = getattr(block, "text", None)
        if isinstance(text_val, str) and text_val.strip():
            text_parts.append(text_val)
            stripped = text_val.strip()
            if (stripped.startswith("{") and stripped.endswith("}")) or (
                stripped.startswith("[") and stripped.endswith("]")
            ):
                try:
                    parsed_json.append(json.loads(stripped))
                except ValueError:
                    pass
        elif hasattr(block, "model_dump"):
            text_parts.append(json.dumps(block.model_dump(exclude_none=True)))

    if is_error:
        err_msg = "\n".join(text_parts).strip() or "External MCP tool returned an error."
        return {"error": err_msg, **({"data": structured} if structured is not None else {})}

    if structured is not None:
        return {"ok": True, "result": structured}
    if len(parsed_json) == 1:
        return {"ok": True, "result": parsed_json[0]}
    if parsed_json:
        return {"ok": True, "result": parsed_json}
    if text_parts:
        return {"ok": True, "result": "\n".join(text_parts)}
    return {"ok": True, "result": "Tool completed with empty output."}


@dataclass
class ExternalMcpTool:
    name: str
    title: Optional[str]
    description: str
    input_schema: Dict[str, Any]
    gemini_schema: Dict[str, Any]
    read_only: bool
    destructive: bool
    annotations: Dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title or self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "readOnly": self.read_only,
            "destructive": self.destructive,
        }

    def to_gemini_tool(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "name": self.name,
            "description": self.description or f"Execute MCP tool {self.name}",
            "parameters": self.gemini_schema,
        }


class ExternalMcpClientManager:
    """Streamable HTTP MCP Client managing discovery & tool execution against an external MCP server."""

    def __init__(self, initial_url: Optional[str] = None) -> None:
        env_url = os.environ.get("MCP_SERVER_URL")
        self._url: str = normalize_mcp_url(initial_url or env_url or DEFAULT_MCP_SERVER_URL)
        self._connected: bool = False
        self._connecting: bool = False
        self._server_name: str = "external-mcp-server"
        self._server_version: str = ""
        self._tools: Dict[str, ExternalMcpTool] = {}
        self._last_error: Optional[str] = None
        self._last_synced_at: Optional[str] = None
        self._sync_lock = asyncio.Lock()

    @property
    def url(self) -> str:
        return self._url

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def server_name(self) -> str:
        return self._server_name if self._connected else "external-mcp-server"

    def has_tool(self, name: str) -> bool:
        return name in self._tools

    def get_tool(self, name: str) -> Optional[ExternalMcpTool]:
        return self._tools.get(name)

    def get_gemini_tools(self) -> List[Dict[str, Any]]:
        return [t.to_gemini_tool() for t in self._tools.values()]

    def get_tool_names(self) -> List[str]:
        return list(self._tools.keys())

    def get_status(self) -> Dict[str, Any]:
        return {
            "connected": self._connected,
            "connecting": self._connecting,
            "url": self._url,
            "serverName": self._server_name if self._connected else None,
            "serverVersion": self._server_version if self._connected else None,
            "toolCount": len(self._tools),
            "tools": [t.to_public_dict() for t in self._tools.values()],
            "lastError": self._last_error,
            "lastSyncedAt": self._last_synced_at,
        }

    async def ensure_synced(self) -> bool:
        if self._connected and self._tools:
            return True
        status = await self.connect_and_sync()
        return bool(status.get("connected"))

    async def connect_and_sync(self, url: Optional[str] = None) -> Dict[str, Any]:
        async with self._sync_lock:
            if url is not None:
                self._url = normalize_mcp_url(url)
            target_url = self._url
            self._connecting = True
            try:
                timeout = httpx2.Timeout(connect=4.0, read=20.0, write=10.0, pool=5.0)
                async with create_mcp_http_client(timeout=timeout) as http_client:
                    async with streamable_http_client(target_url, http_client=http_client) as (
                        read_stream,
                        write_stream,
                    ):
                        async with ClientSession(read_stream, write_stream) as session:
                            init_res = await session.initialize()
                            tools_res = await session.list_tools()

                server_info = getattr(init_res, "server_info", None) or getattr(
                    init_res, "serverInfo", None
                )
                s_name = getattr(server_info, "name", None) or "external-mcp-server"
                s_ver = getattr(server_info, "version", None) or ""

                discovered: Dict[str, ExternalMcpTool] = {}
                for t in getattr(tools_res, "tools", None) or []:
                    t_name = str(getattr(t, "name", "") or "").strip()
                    if not t_name:
                        continue
                    raw_schema = (
                        getattr(t, "input_schema", None)
                        or getattr(t, "inputSchema", None)
                        or {"type": "object", "properties": {}}
                    )
                    if hasattr(raw_schema, "model_dump"):
                        raw_schema = raw_schema.model_dump(exclude_none=True)
                    elif not isinstance(raw_schema, dict):
                        raw_schema = {"type": "object", "properties": {}}

                    raw_ann = getattr(t, "annotations", None)
                    ann_dict: Dict[str, Any] = (
                        raw_ann.model_dump(exclude_none=True)
                        if hasattr(raw_ann, "model_dump")
                        else (dict(raw_ann) if isinstance(raw_ann, dict) else {})
                    )

                    is_mut = _infer_is_mutating(t_name, ann_dict)
                    discovered[t_name] = ExternalMcpTool(
                        name=t_name,
                        title=getattr(t, "title", None),
                        description=str(getattr(t, "description", "") or ""),
                        input_schema=raw_schema,
                        gemini_schema=sanitize_schema_for_gemini(raw_schema),
                        read_only=not is_mut,
                        destructive=bool(ann_dict.get("destructiveHint")) or is_mut,
                        annotations=ann_dict,
                    )

                self._tools = discovered
                self._connected = True
                self._server_name = str(s_name)
                self._server_version = str(s_ver)
                self._last_error = None
                self._last_synced_at = _iso_now()
            except Exception as err:
                self._connected = False
                self._tools = {}
                self._last_error = f"Unable to connect to MCP server at {target_url}: {_format_exc_message(err)}"
            finally:
                self._connecting = False

            return self.get_status()

    async def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        target_url = self._url
        tool_def = self._tools.get(name)
        call_args = dict(arguments or {})

        # Strip UI-only helper fields (like confirmation checkbox) not declared by the MCP tool schema
        if tool_def is not None:
            props = tool_def.input_schema.get("properties")
            if isinstance(props, dict) and props:
                call_args = {k: v for k, v in call_args.items() if k in props}
            elif isinstance(props, dict) and len(props) == 0:
                call_args = {}

        try:
            timeout = httpx2.Timeout(connect=5.0, read=45.0, write=15.0, pool=5.0)
            async with create_mcp_http_client(timeout=timeout) as http_client:
                async with streamable_http_client(target_url, http_client=http_client) as (
                    read_stream,
                    write_stream,
                ):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        result = await session.call_tool(name, arguments=call_args or None)
                        self._connected = True
                        self._last_error = None
                        return _serialize_tool_result(result)
        except Exception as err:
            self._connected = False
            self._last_error = f"MCP tool call '{name}' failed at {target_url}: {_format_exc_message(err)}"
            return {"error": self._last_error}


mcp_client_manager = ExternalMcpClientManager()
