from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from mcp_module.client import mcp_client_manager
from mcp_module.orchestrator import (
    extract_api_error_info,
    handle_mcp_chat,
    handle_mcp_elicitation_response,
)

router = APIRouter(prefix="/api/mcp", tags=["mcp"])


class McpConnectRequest(BaseModel):
    url: Optional[str] = None


class McpChatRequest(BaseModel):
    sessionId: str
    clusterId: str
    namespace: str
    selectedPodId: Optional[str] = None
    message: str


class McpRespondRequest(BaseModel):
    sessionId: str
    requestId: str
    submitted: bool
    values: Optional[Dict[str, Any]] = None


@router.get("/status")
async def mcp_status() -> Dict[str, Any]:
    return mcp_client_manager.get_status()


@router.post("/connect")
async def mcp_connect(body: McpConnectRequest) -> Dict[str, Any]:
    return await mcp_client_manager.connect_and_sync(url=body.url)


@router.post("/refresh")
async def mcp_refresh() -> Dict[str, Any]:
    return await mcp_client_manager.connect_and_sync()


@router.post("/chat")
async def mcp_chat(body: McpChatRequest):
    if not body.sessionId or not body.clusterId or not body.namespace or not body.message:
        raise HTTPException(
            status_code=400,
            detail="Missing required fields: sessionId, clusterId, namespace, message.",
        )
    try:
        return await handle_mcp_chat(
            session_id=body.sessionId,
            cluster_id=body.clusterId,
            namespace=body.namespace,
            message=body.message,
            selected_pod_id=body.selectedPodId,
        )
    except Exception as err:
        status, message = extract_api_error_info(err)
        print(f"[mcp-module Chat Error] {status}: {message}")
        return JSONResponse(status_code=status, content={"error": message})


@router.post("/respond")
async def mcp_respond(body: McpRespondRequest):
    if not body.sessionId or not body.requestId:
        raise HTTPException(
            status_code=400,
            detail="Missing required fields: sessionId, requestId, submitted.",
        )
    try:
        return await handle_mcp_elicitation_response(
            session_id=body.sessionId,
            request_id=body.requestId,
            submitted=body.submitted,
            values=body.values,
        )
    except ValueError as err:
        return JSONResponse(status_code=400, content={"error": str(err)})
    except Exception as err:
        status, message = extract_api_error_info(err)
        print(f"[mcp-module Respond Error] {status}: {message}")
        return JSONResponse(status_code=status, content={"error": message})
