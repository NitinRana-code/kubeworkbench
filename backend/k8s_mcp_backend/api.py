from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import socket
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from kubernetes.client.rest import ApiException
from pydantic import BaseModel
from starlette.websockets import WebSocketDisconnected, WebSocketState

load_dotenv()

from k8s_mcp_backend.k8s_client import parse_k8s_log_line
from k8s_mcp_backend.k8s_service import k8s_service
from k8s_mcp_backend.k8s_utils import iso_now
from k8s_mcp_backend.k8s_watch_manager import is_timeout_error, is_transient_k8s_error
from mcp_module import mcp_client_manager, mcp_router

_SAFE_K8S_NAME_RE = re.compile(r"^[a-zA-Z0-9._:@-]{1,253}$")


def _validate_k8s_identifier(value: Any, allow_none: bool = True) -> Optional[str]:
    if value is None:
        return None if allow_none else ""
    if not isinstance(value, str):
        raise ValueError("Identifier must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None if allow_none else ""
    if ".." in cleaned or not _SAFE_K8S_NAME_RE.match(cleaned):
        raise ValueError("Invalid Kubernetes resource identifier.")
    return cleaned


def _force_shutdown_stream_resp(resp: Any) -> None:
    """Shut down the underlying OS socket without acquiring BufferedReader's I/O lock.

    Calling resp.close() directly on the asyncio event loop while a worker thread is
    blocked inside resp.readline() deadlocks on io.BufferedReader's C lock and freezes
    uvicorn across UI reloads. Shutting down the raw socket immediately unblocks
    readline() so the worker thread can close and release the response itself.
    """
    if resp is None:
        return

    sock = None
    try:
        fp = getattr(resp, "_fp", None)
        if fp is not None:
            inner_fp = getattr(fp, "fp", None) or fp
            raw = getattr(inner_fp, "raw", None)
            if raw is not None:
                sock = getattr(raw, "_sock", None)
            if sock is None:
                sock = getattr(inner_fp, "_sock", None)
        if sock is None:
            conn = getattr(resp, "_connection", None) or getattr(resp, "connection", None)
            if conn is not None:
                sock = getattr(conn, "sock", None)
    except Exception:
        sock = None

    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass
        return

    # Fallback when raw socket handle could not be extracted: close off-loop safely
    try:
        resp.close()
    except Exception:
        pass


@dataclass(eq=False)
class ClientSubscription:
    websocket: WebSocket
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cluster_id: Optional[str] = None
    namespace: Optional[str] = None
    pod_id: Optional[str] = None
    log_task: Optional[asyncio.Task[None]] = None
    log_stop_event: Optional[threading.Event] = None
    log_resp: Any = None
    known_log_ids: Set[str] = field(default_factory=set)

    @property
    def is_connected(self) -> bool:
        return (
            self.websocket.application_state == WebSocketState.CONNECTED
            and self.websocket.client_state == WebSocketState.CONNECTED
        )

    async def send_json(self, payload: Dict[str, Any]) -> bool:
        async with self.send_lock:
            if not self.is_connected:
                return False
            try:
                await self.websocket.send_text(json.dumps(payload))
                return True
            except (WebSocketDisconnect, WebSocketDisconnected, RuntimeError, OSError):
                return False
            except Exception:
                return False

    async def stop_log_stream(self) -> None:
        if self.log_stop_event is not None:
            self.log_stop_event.set()
            self.log_stop_event = None
        if self.log_resp is not None:
            resp = self.log_resp
            self.log_resp = None
            threading.Thread(
                target=_force_shutdown_stream_resp,
                args=(resp,),
                daemon=True,
                name="k8s-log-unblock",
            ).start()
        if self.log_task is not None:
            task = self.log_task
            self.log_task = None
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
                    await asyncio.wait_for(task, timeout=0.5)
        self.known_log_ids.clear()


class WebSocketHub:
    """Manages active WebSocket clients, debounced Kubernetes Watch broadcasts, and pod log streams."""

    def __init__(self) -> None:
        self.clients: Set[ClientSubscription] = set()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._summary_task: Optional[asyncio.Task[None]] = None
        self._cluster_tasks: Dict[Tuple[str, Optional[str]], asyncio.Task[None]] = {}

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    def detach_loop(self) -> None:
        if self._summary_task and not self._summary_task.done():
            self._summary_task.cancel()
        self._summary_task = None
        for task in list(self._cluster_tasks.values()):
            if not task.done():
                task.cancel()
        self._cluster_tasks.clear()
        self.loop = None

    def register(self, ws: WebSocket) -> ClientSubscription:
        sub = ClientSubscription(websocket=ws)
        self.clients.add(sub)
        return sub

    async def unregister(self, sub: ClientSubscription) -> None:
        self.clients.discard(sub)
        await sub.stop_log_stream()

    def notify_change_threadsafe(self, cluster_id: str, namespace: Optional[str]) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._schedule_broadcast, cluster_id, namespace)
        except RuntimeError:
            pass

    def _schedule_broadcast(self, cluster_id: str, namespace: Optional[str]) -> None:
        if not self.clients:
            return

        if cluster_id == "__all__":
            self._schedule_summary_broadcast()
            active_cids = {c.cluster_id for c in self.clients if c.cluster_id}
            for cid in active_cids:
                self._schedule_cluster_broadcast(cid, None)
            return

        if namespace and namespace.startswith("__quiet__:"):
            quiet_ns = namespace[len("__quiet__:"):] or None
            self._schedule_cluster_broadcast(cluster_id, quiet_ns)
            return

        if namespace != "__metrics__":
            self._schedule_summary_broadcast()

        target_ns = None if namespace in (None, "__metrics__") else namespace
        self._schedule_cluster_broadcast(cluster_id, target_ns)

    def _schedule_summary_broadcast(self) -> None:
        if self._summary_task and not self._summary_task.done():
            return
        self._summary_task = asyncio.create_task(self._debounced_summary_broadcast())

    async def _debounced_summary_broadcast(self) -> None:
        try:
            await asyncio.sleep(0.6)
            if not self.clients:
                return
            clusters = await asyncio.to_thread(k8s_service.get_cluster_summaries)
            payload = {"type": "clusters:update", "clusters": clusters, "k8sMode": k8s_service.mode}
            await asyncio.gather(
                *(client.send_json(payload) for client in list(self.clients) if client.is_connected),
                return_exceptions=True,
            )
        except asyncio.CancelledError:
            pass
        finally:
            self._summary_task = None

    def _schedule_cluster_broadcast(self, cluster_id: str, namespace: Optional[str]) -> None:
        key = (cluster_id, namespace)
        existing = self._cluster_tasks.get(key)
        if existing and not existing.done():
            return
        self._cluster_tasks[key] = asyncio.create_task(self._debounced_cluster_broadcast(cluster_id, namespace))

    async def _debounced_cluster_broadcast(self, cluster_id: str, namespace: Optional[str]) -> None:
        key = (cluster_id, namespace)
        try:
            await asyncio.sleep(0.2)
            matching = [
                c
                for c in list(self.clients)
                if c.is_connected
                and c.cluster_id == cluster_id
                and (namespace is None or c.namespace == namespace)
            ]
            if not matching:
                return

            # Group by each client's active namespace so cluster_state is computed once per (cluster, ns)
            by_ns: Dict[Optional[str], List[ClientSubscription]] = {}
            for client in matching:
                by_ns.setdefault(client.namespace, []).append(client)

            for ns_filter, subs in by_ns.items():
                cluster_state = await asyncio.to_thread(
                    k8s_service.get_cluster_state,
                    cluster_id,
                    ns_filter,
                )
                if not cluster_state:
                    continue
                payload = {
                    "type": "cluster:state",
                    "cluster": cluster_state,
                    "namespace": ns_filter,
                    "k8sMode": k8s_service.mode,
                }
                await asyncio.gather(
                    *(sub.send_json(payload) for sub in subs),
                    return_exceptions=True,
                )

                # In fallback mode, push newly generated log lines alongside tick updates
                if not k8s_service.use_live:
                    for sub in subs:
                        if sub.pod_id and sub.namespace:
                            logs = await asyncio.to_thread(
                                k8s_service.get_pod_logs,
                                cluster_id,
                                sub.namespace,
                                sub.pod_id,
                            )
                            new_entries = [entry for entry in logs if entry["id"] not in sub.known_log_ids]
                            if new_entries:
                                for entry in new_entries:
                                    sub.known_log_ids.add(entry["id"])
                                await sub.send_json(
                                    {
                                        "type": "pod:logs:append",
                                        "clusterId": cluster_id,
                                        "namespace": sub.namespace,
                                        "podId": sub.pod_id,
                                        "logs": new_entries,
                                    }
                                )
        except asyncio.CancelledError:
            pass
        finally:
            self._cluster_tasks.pop(key, None)

    async def start_pod_log_stream(
        self,
        sub: ClientSubscription,
        cluster_id: str,
        namespace: str,
        pod_id: str,
    ) -> None:
        await sub.stop_log_stream()
        sub.log_stop_event = threading.Event()
        sub.log_task = asyncio.create_task(
            self._run_pod_log_stream(sub, cluster_id, namespace, pod_id, sub.log_stop_event)
        )

    async def _run_pod_log_stream(
        self,
        sub: ClientSubscription,
        cluster_id: str,
        namespace: str,
        pod_id: str,
        stop_event: threading.Event,
    ) -> None:
        if not k8s_service.use_live:
            logs = await asyncio.to_thread(k8s_service.get_pod_logs, cluster_id, namespace, pod_id)
            sub.known_log_ids = {entry["id"] for entry in logs}
            await sub.send_json(
                {
                    "type": "pod:logs:init",
                    "clusterId": cluster_id,
                    "namespace": namespace,
                    "podId": pod_id,
                    "logs": logs,
                }
            )
            return

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue()

        def _safe_put(item: Optional[Dict[str, Any]]) -> None:
            if loop.is_closed():
                return
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                pass

        def _worker() -> None:
            seq = 0
            transient_retries = 0
            max_transient_retries = 3
            while not stop_event.is_set():
                opened = None
                try:
                    opened = k8s_service.open_pod_log_stream(
                        cluster_id,
                        namespace,
                        pod_id,
                        tail_lines=80,
                    )
                    if opened is None:
                        break
                    resp, container_name = opened
                    sub.log_resp = resp
                    if stop_event.is_set():
                        sub.log_resp = None
                        _force_shutdown_stream_resp(resp)
                        break
                    transient_retries = 0
                    _safe_put({"_kind": "connected"})

                    while not stop_event.is_set():
                        raw_line = resp.readline()
                        if not raw_line:
                            break
                        if isinstance(raw_line, bytes):
                            text = raw_line.decode("utf-8", errors="replace")
                        else:
                            text = str(raw_line)
                        entry = parse_k8s_log_line(text, container_name, seq)
                        if entry is not None:
                            seq += 1
                            _safe_put({"_kind": "entry", "entry": entry})
                    break
                except ApiException as err:
                    msg = f"Kubernetes log stream unavailable ({err.status}): {err.reason}"
                    err_entry = {
                        "id": f"k8s-log-err-{seq}",
                        "timestamp": iso_now(),
                        "level": "WARN",
                        "container": "kubelet",
                        "message": msg,
                    }
                    _safe_put({"_kind": "error", "entry": err_entry})
                    if (err.status == 400 or is_transient_k8s_error(err)) and transient_retries < max_transient_retries and not stop_event.is_set():
                        transient_retries += 1
                        stop_event.wait(min(8.0, 2.0 * transient_retries))
                        continue
                    break
                except Exception as err:
                    if is_transient_k8s_error(err) and not stop_event.is_set():
                        reason = (
                            "Log stream timed out — cluster responded slowly."
                            if is_timeout_error(err)
                            else "Log stream interrupted."
                        )
                        if transient_retries < max_transient_retries:
                            transient_retries += 1
                            _safe_put(
                                {
                                    "_kind": "error",
                                    "entry": {
                                        "id": f"k8s-log-retry-{seq}-{transient_retries}",
                                        "timestamp": iso_now(),
                                        "level": "WARN",
                                        "container": "kubelet",
                                        "message": f"{reason} Retrying ({transient_retries}/{max_transient_retries})...",
                                    },
                                }
                            )
                            stop_event.wait(min(8.0, 2.0 * transient_retries))
                            continue
                        _safe_put(
                            {
                                "_kind": "error",
                                "entry": {
                                    "id": f"k8s-log-timeout-{seq}",
                                    "timestamp": iso_now(),
                                    "level": "WARN",
                                    "container": "kubelet",
                                    "message": f"{reason} Switch pods or retry once the cluster responds.",
                                },
                            }
                        )
                    break
                finally:
                    sub.log_resp = None
                    if opened is not None:
                        opened_resp = opened[0]
                        try:
                            opened_resp.close()
                        except Exception:
                            pass
                        try:
                            opened_resp.release_conn()
                        except Exception:
                            pass

            _safe_put(None)

        threading.Thread(
            target=_worker,
            daemon=True,
            name=f"k8s-logs-{cluster_id}-{namespace}-{pod_id}",
        ).start()

        stream_connected = False
        init_sent = False
        init_buffer: List[Dict[str, Any]] = []
        append_buffer: List[Dict[str, Any]] = []

        try:
            while not stop_event.is_set():
                if not stream_connected:
                    timeout = 5.0
                elif not init_sent:
                    timeout = 0.16
                else:
                    timeout = 0.05
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=timeout)
                except asyncio.TimeoutError:
                    if not stream_connected:
                        continue
                    if not init_sent:
                        init_sent = True
                        await sub.send_json(
                            {
                                "type": "pod:logs:init",
                                "clusterId": cluster_id,
                                "namespace": namespace,
                                "podId": pod_id,
                                "logs": init_buffer,
                            }
                        )
                        init_buffer = []
                    elif append_buffer:
                        await sub.send_json(
                            {
                                "type": "pod:logs:append",
                                "clusterId": cluster_id,
                                "namespace": namespace,
                                "podId": pod_id,
                                "logs": append_buffer,
                            }
                        )
                        append_buffer = []
                    continue

                if item is None:
                    break
                kind = item.get("_kind")
                if kind == "connected":
                    stream_connected = True
                    continue
                if kind == "error":
                    stream_connected = True
                    init_sent = True
                    await sub.send_json(
                        {
                            "type": "pod:logs:init",
                            "clusterId": cluster_id,
                            "namespace": namespace,
                            "podId": pod_id,
                            "logs": [item["entry"]],
                        }
                    )
                    init_buffer = []
                    continue
                if kind == "entry":
                    entry = item["entry"]
                    if not init_sent:
                        init_buffer.append(entry)
                        if len(init_buffer) >= 80:
                            init_sent = True
                            await sub.send_json(
                                {
                                    "type": "pod:logs:init",
                                    "clusterId": cluster_id,
                                    "namespace": namespace,
                                    "podId": pod_id,
                                    "logs": init_buffer,
                                }
                            )
                            init_buffer = []
                    else:
                        append_buffer.append(entry)
                        if len(append_buffer) >= 5:
                            await sub.send_json(
                                {
                                    "type": "pod:logs:append",
                                    "clusterId": cluster_id,
                                    "namespace": namespace,
                                    "podId": pod_id,
                                    "logs": append_buffer,
                                }
                            )
                            append_buffer = []

            if not stop_event.is_set():
                if not init_sent:
                    await sub.send_json(
                        {
                            "type": "pod:logs:init",
                            "clusterId": cluster_id,
                            "namespace": namespace,
                            "podId": pod_id,
                            "logs": init_buffer,
                        }
                    )
                elif append_buffer:
                    await sub.send_json(
                        {
                            "type": "pod:logs:append",
                            "clusterId": cluster_id,
                            "namespace": namespace,
                            "podId": pod_id,
                            "logs": append_buffer,
                        }
                    )
        except asyncio.CancelledError:
            stop_event.set()
            raise


ws_hub = WebSocketHub()


async def _telemetry_tick_loop() -> None:
    while True:
        await asyncio.sleep(0.75)
        await asyncio.to_thread(k8s_service.tick)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    loop = asyncio.get_running_loop()
    ws_hub.attach_loop(loop)
    k8s_service.set_change_listener(ws_hub.notify_change_threadsafe)
    await asyncio.to_thread(k8s_service.start_watchers)
    tick_task = asyncio.create_task(_telemetry_tick_loop())
    mcp_sync_task = asyncio.create_task(mcp_client_manager.connect_and_sync())
    try:
        yield
    finally:
        tick_task.cancel()
        mcp_sync_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await tick_task
        with contextlib.suppress(asyncio.CancelledError):
            await mcp_sync_task
        ws_hub.detach_loop()
        k8s_service.set_change_listener(None)
        await asyncio.to_thread(k8s_service.stop_watchers)


app = FastAPI(
    title="KubeContext K8s Client API & MCP Server",
    version="1.0.0",
    lifespan=lifespan,
)

cors_origins = [
    origin.strip()
    for origin in os.environ.get("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins or ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(mcp_router)


@app.websocket("/api/ws")
async def cluster_websocket(websocket: WebSocket) -> None:
    sub: Optional[ClientSubscription] = None
    try:
        await websocket.accept()
        sub = ws_hub.register(websocket)

        clusters = await asyncio.to_thread(k8s_service.get_cluster_summaries)
        sent_init = await sub.send_json(
            {
                "type": "clusters:update",
                "clusters": clusters,
                "k8sMode": k8s_service.mode,
            }
        )
        if not sent_init:
            return

        while sub.is_connected:
            raw_text = await websocket.receive_text()
            try:
                msg = json.loads(raw_text)
            except ValueError:
                if not await sub.send_json({"type": "error", "error": "Invalid JSON WebSocket frame."}):
                    break
                continue

            if not isinstance(msg, dict):
                continue

            msg_type = msg.get("type")
            if msg_type == "ping":
                if not await sub.send_json({"type": "pong"}):
                    break
                continue

            if msg_type != "subscribe":
                continue

            try:
                cluster_id = _validate_k8s_identifier(msg.get("clusterId"), allow_none=False)
                namespace = _validate_k8s_identifier(msg.get("namespace"), allow_none=True) or "default"
                pod_id = _validate_k8s_identifier(msg.get("podId"), allow_none=True)
            except ValueError as val_err:
                if not await sub.send_json({"type": "error", "error": str(val_err)}):
                    break
                continue

            if not cluster_id:
                continue

            prev_cluster = sub.cluster_id
            prev_ns = sub.namespace
            prev_pod = sub.pod_id

            sub.cluster_id = cluster_id
            sub.namespace = namespace
            sub.pod_id = pod_id

            if prev_cluster != cluster_id or prev_ns != namespace:
                if prev_cluster != cluster_id:
                    await asyncio.to_thread(k8s_service.set_active_cluster, cluster_id)
                cluster_state = await asyncio.to_thread(
                    k8s_service.get_cluster_state,
                    cluster_id,
                    namespace,
                )
                if cluster_state:
                    ok = await sub.send_json(
                        {
                            "type": "cluster:state",
                            "cluster": cluster_state,
                            "namespace": namespace,
                            "k8sMode": k8s_service.mode,
                        }
                    )
                    if not ok:
                        break
                if prev_cluster != cluster_id:
                    clusters = await asyncio.to_thread(k8s_service.get_cluster_summaries)
                    await sub.send_json(
                        {
                            "type": "clusters:update",
                            "clusters": clusters,
                            "k8sMode": k8s_service.mode,
                        }
                    )

            if prev_cluster != cluster_id or prev_ns != namespace or prev_pod != pod_id:
                if pod_id:
                    await ws_hub.start_pod_log_stream(sub, cluster_id, namespace, pod_id)
                else:
                    await sub.stop_log_stream()
                    ok = await sub.send_json(
                        {
                            "type": "pod:logs:init",
                            "clusterId": cluster_id,
                            "namespace": namespace,
                            "podId": None,
                            "logs": [],
                        }
                    )
                    if not ok:
                        break
    except (WebSocketDisconnect, WebSocketDisconnected):
        pass
    except RuntimeError as err:
        if "accept" not in str(err).lower() and "disconnect" not in str(err).lower():
            print(f"[k8s-ws] WebSocket connection closed with error: {err}")
    except Exception as err:
        print(f"[k8s-ws] WebSocket connection closed with error: {err}")
    finally:
        if sub is not None:
            await ws_hub.unregister(sub)


@app.get("/api/health")
async def health() -> Dict[str, Any]:
    return {
        "ok": True,
        "backend": "k8s-mcp-backend",
        "k8sMode": k8s_service.mode,
        "mcpStatus": mcp_client_manager.get_status(),
    }


@app.post("/api/clusters/reload")
async def reload_kubeconfig() -> Dict[str, Any]:
    mode = await asyncio.to_thread(k8s_service.reload_kubeconfig)
    return {"ok": True, "k8sMode": mode}


@app.get("/api/clusters")
async def list_clusters() -> Dict[str, Any]:
    clusters = await asyncio.to_thread(k8s_service.get_cluster_summaries)
    return {"clusters": clusters, "k8sMode": k8s_service.mode}


@app.get("/api/clusters/{cluster_id}")
async def get_cluster(cluster_id: str, namespace: Optional[str] = Query(default=None)) -> Dict[str, Any]:
    cluster = await asyncio.to_thread(k8s_service.get_cluster_state, cluster_id, namespace)
    if not cluster:
        raise HTTPException(status_code=404, detail=f'Cluster "{cluster_id}" not found.')
    return {"cluster": cluster, "k8sMode": k8s_service.mode}


@app.get("/api/clusters/{cluster_id}/namespaces")
async def list_cluster_namespaces(
    cluster_id: str,
    q: str = Query(default=""),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    hide_empty: bool = Query(default=False, alias="hideEmpty"),
) -> Dict[str, Any]:
    page = await asyncio.to_thread(
        k8s_service.get_cluster_namespaces,
        cluster_id,
        q,
        offset,
        limit,
        hide_empty,
    )
    if page is None:
        raise HTTPException(status_code=404, detail=f'Cluster "{cluster_id}" not found.')
    return {"clusterId": cluster_id, **page, "k8sMode": k8s_service.mode}


@app.post("/api/clusters/{cluster_id}/activate")
async def activate_cluster(cluster_id: str) -> Dict[str, Any]:
    await asyncio.to_thread(k8s_service.set_active_cluster, cluster_id)
    clusters = await asyncio.to_thread(k8s_service.get_cluster_summaries)
    return {"ok": True, "clusterId": cluster_id, "clusters": clusters, "k8sMode": k8s_service.mode}


@app.post("/api/clusters/{cluster_id}/retry")
async def retry_cluster(cluster_id: str, namespace: Optional[str] = Query(default=None)) -> Dict[str, Any]:
    await asyncio.to_thread(k8s_service.retry_cluster_sync, cluster_id, namespace)
    clusters = await asyncio.to_thread(k8s_service.get_cluster_summaries)
    return {"ok": True, "clusterId": cluster_id, "clusters": clusters, "k8sMode": k8s_service.mode}


@app.get("/api/clusters/{cluster_id}/namespaces/{namespace}/pods/{pod_id}/telemetry")
async def get_pod_telemetry(cluster_id: str, namespace: str, pod_id: str) -> Dict[str, Any]:
    pod = await asyncio.to_thread(k8s_service.get_pod_by_id, cluster_id, namespace, pod_id)
    if not pod:
        raise HTTPException(status_code=404, detail=f'Pod "{pod_id}" not found in {cluster_id}/{namespace}.')
    logs = await asyncio.to_thread(k8s_service.get_pod_logs, cluster_id, namespace, pod["id"])
    return {"pod": pod, "logs": logs, "k8sMode": k8s_service.mode}


def run() -> None:
    port = int(os.environ.get("PORT", "8001"))
    uvicorn.run("k8s_mcp_backend.api:app", host="0.0.0.0", port=port, reload=False)


if __name__ == "__main__":
    run()
