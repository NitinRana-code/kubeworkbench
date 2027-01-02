from __future__ import annotations

import json
import random
import socket
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from kubernetes import client, watch
from kubernetes.client.rest import ApiException

from k8s_mcp_backend.k8s_utils import (
    build_namespace_quota_usage,
    extract_workload_refs,
    infer_provider,
    iso_now,
    match_pod_workload,
    parse_cpu_millicores,
    parse_memory_mib,
)

CORE_REQUIRED_KINDS = (
    "namespaces",
    "nodes",
    "pods",
    "services",
    "endpoints",
    "deployments",
    "statefulsets",
)

NAMESPACED_KINDS = (
    "pods",
    "services",
    "endpoints",
    "deployments",
    "statefulsets",
    "daemonsets",
    "jobs",
    "cronjobs",
    "ingresses",
    "configmaps",
    "secrets",
    "pvcs",
    "serviceaccounts",
    "resource_quotas",
)

SUMMARY_IMPACT_KINDS = frozenset({"namespaces", "nodes", "pods"})

# Keep metrics history compact to bound memory on clusters with thousands of pods.
MAX_METRICS_HISTORY_POINTS = 36
DEFAULT_LIST_PAGE_LIMIT = 500
MIN_LIST_PAGE_LIMIT = 50
TRANSIENT_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})


def is_timeout_error(err: BaseException) -> bool:
    """Detect socket/urllib3/API-server timeouts including wrapped MaxRetryError."""
    if isinstance(err, (TimeoutError, socket.timeout)):
        return True
    if isinstance(err, ApiException):
        return err.status in (408, 504)
    name = type(err).__name__.lower()
    if "timeout" in name:
        return True
    msg = str(err).lower()
    return "timed out" in msg or "read timeout" in msg or "connect timeout" in msg


def is_transient_k8s_error(err: BaseException) -> bool:
    """Return True for timeouts, network drops, throttling, and temporary 5xx API responses."""
    if is_timeout_error(err):
        return True
    if isinstance(err, ApiException):
        return err.status in TRANSIENT_HTTP_STATUSES
    name = type(err).__name__.lower()
    if any(tok in name for tok in ("protocolerror", "connectionerror", "maxretryerror", "chunkedencoding")):
        return True
    msg = str(err).lower()
    return any(tok in msg for tok in ("connection reset", "connection aborted", "broken pipe", "temporarily unavailable"))


def _is_validation_error(err: BaseException) -> bool:
    """Detect Pydantic v2 ValidationError raised by kubernetes 34+/37+ clients on quirky cluster JSON."""
    name = type(err).__name__.lower()
    if "validationerror" in name:
        return True
    mod = getattr(type(err), "__module__", "") or ""
    return "pydantic" in mod and hasattr(err, "errors")


def format_sync_error(err: BaseException) -> str:
    if _is_validation_error(err):
        return "API response had unexpected fields — loading in tolerant mode"
    if is_timeout_error(err):
        return "API server timed out — retrying with smaller pages"
    if isinstance(err, ApiException):
        if err.status == 429:
            return "API server rate-limited requests (429) — backing off"
        if err.status in (502, 503, 504):
            return f"API server temporarily unavailable ({err.status}) — retrying"
        return f"API error ({err.status}): {err.reason or 'request failed'}"
    return "Temporary connection issue — retrying"


_RAW_MAP_KEYS = frozenset({
    "labels",
    "annotations",
    "data",
    "binaryData",
    "stringData",
    "capacity",
    "allocatable",
    "selector",
    "matchLabels",
    "requests",
    "limits",
    "usage",
    "hard",
    "used",
    "nodeSelector",
})

_TIMESTAMP_KEYS = frozenset({
    "creationTimestamp",
    "startTime",
    "deletionTimestamp",
    "lastTransitionTime",
    "lastHeartbeatTime",
    "completionTime",
    "finishedAt",
    "startedAt",
})


def _snake_to_camel(name: str) -> str:
    if name in ("_continue", "var_continue"):
        return "continue"
    if name == "var_type":
        return "type"
    if name == "pod_ip":
        return "podIP"
    if name == "cluster_ip":
        return "clusterIP"
    if name == "host_ip":
        return "hostIP"
    if name == "image_id":
        return "imageID"
    if name == "container_id":
        return "containerID"
    if name == "api_version":
        return "apiVersion"
    parts = name.split("_")
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])


def _parse_iso_ts(val: Any) -> Any:
    if not isinstance(val, str):
        return val
    try:
        return datetime.fromisoformat(val.replace("Z", "+00:00"))
    except Exception:
        return val


class _RawK8sObject:
    """Lightweight attribute wrapper around raw K8s JSON dicts.

    Used when kubernetes-client's strict Pydantic v2 models reject a page due to a single
    missing or null field (e.g., V1ContainerStatus.image=None on pending/evicted pods).
    """

    __slots__ = ("_raw",)

    def __init__(self, raw: Dict[str, Any]) -> None:
        object.__setattr__(self, "_raw", raw)

    def __getattr__(self, name: str) -> Any:
        raw = object.__getattribute__(self, "_raw")
        if name in raw:
            key = name
        else:
            key = _snake_to_camel(name)
            if key not in raw:
                return None
        val = raw.get(key)
        if val is None:
            return None
        if key in _RAW_MAP_KEYS:
            return val if isinstance(val, dict) else None
        if key in _TIMESTAMP_KEYS:
            return _parse_iso_ts(val)
        if isinstance(val, dict):
            return _RawK8sObject(val)
        if isinstance(val, list):
            return [_RawK8sObject(x) if isinstance(x, dict) else x for x in val]
        return val

    def get(self, key: str, default: Any = None) -> Any:
        return object.__getattribute__(self, "_raw").get(key, default)


def _fetch_raw_json_page(list_fn: Callable[..., Any], kwargs: Dict[str, Any]) -> _RawK8sObject:
    raw_kwargs = dict(kwargs)
    raw_kwargs["_preload_content"] = False
    resp = list_fn(**raw_kwargs)
    try:
        payload = getattr(resp, "data", None)
        if payload is None and hasattr(resp, "read"):
            payload = resp.read()
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8", errors="replace")
        parsed = json.loads(payload) if isinstance(payload, str) else payload
        return _RawK8sObject(parsed if isinstance(parsed, dict) else {})
    finally:
        for closer in ("close", "release_conn"):
            fn = getattr(resp, closer, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass


def _pod_is_degraded(pod_obj: Any) -> bool:
    status = getattr(pod_obj, "status", None)
    if not status:
        return False
    phase = status.phase or "Pending"
    if phase not in ("Running", "Succeeded"):
        return True
    for cs in (status.container_statuses or []):
        state = getattr(cs, "state", None)
        waiting = getattr(state, "waiting", None) if state else None
        if waiting and getattr(waiting, "reason", None):
            return True
    return False


def _extract_pod_requests(pod_obj: Any) -> Tuple[int, int]:
    cpu_req = 0
    mem_req = 0
    spec = getattr(pod_obj, "spec", None)
    containers = getattr(spec, "containers", None) if spec else None
    if containers:
        for c in containers:
            res = getattr(c, "resources", None)
            reqs = getattr(res, "requests", None) if res else None
            if reqs:
                cpu_req += parse_cpu_millicores(reqs.get("cpu"))
                mem_req += parse_memory_mib(reqs.get("memory"))
    return cpu_req, mem_req


def _list_all_paginated(
    list_fn: Callable[..., Any],
    stop_event: Optional[threading.Event] = None,
    limit: int = DEFAULT_LIST_PAGE_LIMIT,
    request_timeout: Any = (10, 45),
    max_pages: int = 250,
    max_page_retries: int = 3,
    on_retry: Optional[Callable[[int, int, BaseException], None]] = None,
    on_page: Optional[Callable[[List[Any]], None]] = None,
) -> Tuple[List[Any], Optional[str]]:
    """Fetch all items from a Kubernetes LIST endpoint using limit + _continue chunking.

    On slow clusters experiencing timeouts or 5xx responses:
    - Retries the failing page with jittered exponential backoff.
    - Dynamically halves page size (500 -> 250 -> 100 -> 50) on timeout so large pages recover.
    - Invokes on_page after each fetched chunk so pods and counts appear progressively.
    - Falls back cleanly to a single unpaginated LIST if a wrapper/mock rejects pagination kwargs.
    """
    items: List[Any] = []
    rv: Optional[str] = None
    continue_token: Optional[str] = None
    current_limit = max(MIN_LIST_PAGE_LIMIT, limit)
    timeout_arg: Any = request_timeout

    page_idx = 0
    restarted_expired = False
    use_raw_json = False
    while page_idx < max_pages:
        if stop_event is not None and stop_event.is_set():
            break

        resp = None
        for attempt in range(max_page_retries + 1):
            if stop_event is not None and stop_event.is_set():
                return items, rv
            try:
                kwargs: Dict[str, Any] = {
                    "limit": current_limit,
                    "_request_timeout": timeout_arg,
                }
                if continue_token:
                    kwargs["_continue"] = continue_token
                if use_raw_json:
                    resp = _fetch_raw_json_page(list_fn, kwargs)
                else:
                    resp = list_fn(**kwargs)
                break
            except TypeError:
                # Compatibility fallback for wrappers rejecting tuple timeouts or pagination kwargs
                if isinstance(timeout_arg, tuple):
                    timeout_arg = timeout_arg[1]
                    continue
                scalar_timeout = timeout_arg if isinstance(timeout_arg, (int, float)) else 45
                if use_raw_json:
                    resp = _fetch_raw_json_page(list_fn, {"_request_timeout": scalar_timeout})
                else:
                    try:
                        resp = list_fn(_request_timeout=scalar_timeout)
                    except Exception as inner_err:
                        if _is_validation_error(inner_err):
                            use_raw_json = True
                            resp = _fetch_raw_json_page(list_fn, {"_request_timeout": scalar_timeout})
                        else:
                            raise
                page_items = list(getattr(resp, "items", []) or [])
                if page_items and on_page is not None:
                    try:
                        on_page(page_items)
                    except Exception:
                        pass
                meta = getattr(resp, "metadata", None)
                return page_items, getattr(meta, "resource_version", None)
            except ApiException as err:
                # Expired continue token (410) -> restart pagination once from the beginning
                if err.status == 410 and continue_token is not None and not restarted_expired:
                    restarted_expired = True
                    items.clear()
                    rv = None
                    continue_token = None
                    page_idx = 0
                    resp = None
                    break
                if attempt < max_page_retries and is_transient_k8s_error(err):
                    if is_timeout_error(err) and current_limit > MIN_LIST_PAGE_LIMIT:
                        current_limit = max(MIN_LIST_PAGE_LIMIT, current_limit // 2)
                    if on_retry:
                        on_retry(attempt + 1, current_limit, err)
                    delay = min(12.0, (1.5 ** attempt) + random.uniform(0.1, 0.6))
                    if stop_event is not None:
                        stop_event.wait(delay)
                    continue
                raise
            except Exception as err:
                # Tolerate strict Pydantic v2 ValidationError from kubernetes 34+/37+ clients
                # by parsing that page directly from JSON so valid pods are never dropped.
                if _is_validation_error(err) and not use_raw_json:
                    use_raw_json = True
                    try:
                        kwargs = {
                            "limit": current_limit,
                            "_request_timeout": timeout_arg,
                        }
                        if continue_token:
                            kwargs["_continue"] = continue_token
                        resp = _fetch_raw_json_page(list_fn, kwargs)
                        break
                    except Exception as raw_err:
                        if attempt < max_page_retries and is_transient_k8s_error(raw_err):
                            delay = min(12.0, (1.5 ** attempt) + random.uniform(0.1, 0.6))
                            if stop_event is not None:
                                stop_event.wait(delay)
                            continue
                        raise
                if attempt < max_page_retries and is_transient_k8s_error(err):
                    if is_timeout_error(err) and current_limit > MIN_LIST_PAGE_LIMIT:
                        current_limit = max(MIN_LIST_PAGE_LIMIT, current_limit // 2)
                    if on_retry:
                        on_retry(attempt + 1, current_limit, err)
                    delay = min(12.0, (1.5 ** attempt) + random.uniform(0.1, 0.6))
                    if stop_event is not None:
                        stop_event.wait(delay)
                    continue
                raise

        if resp is None:
            # Restarted due to expired 410 token
            continue

        page_items = list(getattr(resp, "items", []) or [])
        items.extend(page_items)

        if page_items and on_page is not None:
            try:
                on_page(page_items)
            except Exception:
                pass

        meta = getattr(resp, "metadata", None)
        page_rv = getattr(meta, "resource_version", None) if meta else None
        if page_rv:
            rv = page_rv

        next_token = (getattr(meta, "_continue", None) or getattr(meta, "var_continue", None)) if meta else None
        if not next_token:
            break
        continue_token = next_token
        page_idx += 1

    return items, rv


class ClusterWatchCache:
    """Shared cluster-wide Kubernetes Watch informer cache for a single cluster context.

    Optimized for large multi-cluster kubeconfigs (500+ namespaces, thousands of pods):
    - Paginated initial LIST requests (limit=500 + _continue tokens).
    - Per-namespace secondary indices for O(objects in namespace) snapshot reads.
    - O(1) maintained degraded-pod set, node-pod counts, and cluster capacity totals.
    - Automatic memory cleanup on pod deletion and full re-sync.
    - Adaptive metrics polling cadence based on active-cluster priority and pod count.
    """

    def __init__(
        self,
        cluster_id: str,
        context_name: str,
        server_hint: str,
        api_client_factory: Callable[[], client.ApiClient],
        on_change: Optional[Callable[[str, Optional[str]], None]] = None,
    ) -> None:
        self.cluster_id = cluster_id
        self.context_name = context_name
        self.server_hint = server_hint
        self._api_client_factory = api_client_factory
        self._on_change = on_change

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._core_synced_event = threading.Event()
        self._started = False
        self._is_active_cluster = False
        self._synced_kinds: Set[str] = set()
        self._retrying_kinds: Dict[str, str] = {}
        self._timed_out_kinds: Set[str] = set()
        self._cluster_wide_denied: Set[str] = set()
        self._hydrated_ns_at: Dict[str, float] = {}
        self._hydrating_ns: Set[str] = set()
        self._ns_hydrate_events: Dict[str, threading.Event] = {}
        self._last_sync_error: Optional[str] = None
        self._last_sync_at: Optional[str] = None
        self._threads: List[threading.Thread] = []
        self._active_watches: List[watch.Watch] = []

        self.k8s_version: str = "v1.x"
        self.server_url: str = server_hint

        # Flat resource stores (preserved for backwards compatibility)
        self.namespaces: Dict[str, Any] = {}
        self.nodes: Dict[str, Any] = {}
        self.pods: Dict[Tuple[str, str], Any] = {}
        self.services: Dict[Tuple[str, str], Any] = {}
        self.endpoints: Dict[Tuple[str, str], Any] = {}
        self.deployments: Dict[Tuple[str, str], Any] = {}
        self.statefulsets: Dict[Tuple[str, str], Any] = {}
        self.daemonsets: Dict[Tuple[str, str], Any] = {}
        self.jobs: Dict[Tuple[str, str], Any] = {}
        self.cronjobs: Dict[Tuple[str, str], Any] = {}
        self.ingresses: Dict[Tuple[str, str], Any] = {}
        self.configmaps: Dict[Tuple[str, str], Any] = {}
        self.secrets: Dict[Tuple[str, str], Any] = {}
        self.pvcs: Dict[Tuple[str, str], Any] = {}
        self.serviceaccounts: Dict[Tuple[str, str], Any] = {}
        self.resource_quotas: Dict[Tuple[str, str], Any] = {}

        # Per-namespace secondary indices: kind -> namespace -> {name: obj}
        self._by_ns: Dict[str, Dict[str, Dict[str, Any]]] = {k: {} for k in NAMESPACED_KINDS}

        # O(1) maintained aggregate indices
        self._degraded_pods: Set[Tuple[str, str]] = set()
        self._node_pod_counts: Dict[str, int] = {}
        self._pod_node_map: Dict[Tuple[str, str], str] = {}
        self._pod_request_cache: Dict[Tuple[str, str], Tuple[int, int]] = {}
        self._sorted_namespaces_cache: Optional[List[str]] = None
        self._cluster_cpu_cap: int = 0
        self._cluster_mem_cap: int = 0

        # Metrics cache: (namespace, pod_name) -> (cpu_m, mem_mib), node_name -> (cpu_m, mem_mib)
        self.pod_metrics: Dict[Tuple[str, str], Tuple[int, int]] = {}
        self.node_metrics: Dict[str, Tuple[int, int]] = {}
        self.metrics_history: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}

    def set_change_listener(self, cb: Optional[Callable[[str, Optional[str]], None]]) -> None:
        self._on_change = cb

    def set_active_cluster(self, active: bool) -> None:
        with self._lock:
            self._is_active_cluster = active

    @property
    def is_started(self) -> bool:
        return self._started

    def wake_retry(self, namespace: Optional[str] = None) -> None:
        """Immediately wake any watch/metrics loops sleeping in timeout backoff."""
        with self._lock:
            self._last_sync_error = None
            if namespace:
                self._hydrated_ns_at.pop(namespace, None)
            else:
                self._hydrated_ns_at.clear()
        self._wake_event.set()
        if namespace and self.needs_namespace_hydration(namespace):
            self.ensure_namespace_hydrated(namespace, force=True)
        self._emit_change(namespace)

    def _wait_backoff(self, seconds: float) -> None:
        end_wait = self._wake_event.wait(timeout=seconds)
        if end_wait:
            self._wake_event.clear()

    def _emit_change(self, namespace: Optional[str]) -> None:
        cb = self._on_change
        if cb:
            try:
                cb(self.cluster_id, namespace)
            except Exception:
                pass

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._stop_event.clear()

            try:
                api_client = self._api_client_factory()
                self.server_url = api_client.configuration.host or self.server_hint
            except Exception:
                self.server_url = self.server_hint

            # Version check in background so start() is non-blocking
            t_ver = threading.Thread(
                target=self._fetch_version_once,
                daemon=True,
                name=f"k8s-ver-{self.cluster_id}",
            )
            t_ver.start()
            self._threads.append(t_ver)

            specs: List[Tuple[str, bool, Callable[[client.ApiClient], Callable[..., Any]]]] = [
                ("namespaces", False, lambda ac: client.CoreV1Api(ac).list_namespace),
                ("nodes", False, lambda ac: client.CoreV1Api(ac).list_node),
                ("pods", True, lambda ac: client.CoreV1Api(ac).list_pod_for_all_namespaces),
                ("services", True, lambda ac: client.CoreV1Api(ac).list_service_for_all_namespaces),
                ("endpoints", True, lambda ac: client.CoreV1Api(ac).list_endpoints_for_all_namespaces),
                ("deployments", True, lambda ac: client.AppsV1Api(ac).list_deployment_for_all_namespaces),
                ("statefulsets", True, lambda ac: client.AppsV1Api(ac).list_stateful_set_for_all_namespaces),
                ("daemonsets", True, lambda ac: client.AppsV1Api(ac).list_daemon_set_for_all_namespaces),
                ("jobs", True, lambda ac: client.BatchV1Api(ac).list_job_for_all_namespaces),
                ("cronjobs", True, lambda ac: client.BatchV1Api(ac).list_cron_job_for_all_namespaces),
                ("ingresses", True, lambda ac: client.NetworkingV1Api(ac).list_ingress_for_all_namespaces),
                ("configmaps", True, lambda ac: client.CoreV1Api(ac).list_config_map_for_all_namespaces),
                ("secrets", True, lambda ac: client.CoreV1Api(ac).list_secret_for_all_namespaces),
                ("pvcs", True, lambda ac: client.CoreV1Api(ac).list_persistent_volume_claim_for_all_namespaces),
                ("serviceaccounts", True, lambda ac: client.CoreV1Api(ac).list_service_account_for_all_namespaces),
                ("resource_quotas", True, lambda ac: client.CoreV1Api(ac).list_resource_quota_for_all_namespaces),
            ]

            for idx, (kind, namespaced, fn_builder) in enumerate(specs):
                is_core = kind in CORE_REQUIRED_KINDS
                t = threading.Thread(
                    target=self._watch_resource_loop,
                    args=(kind, namespaced, fn_builder, is_core, 0.0 if is_core else (idx - len(CORE_REQUIRED_KINDS)) * 0.25),
                    daemon=True,
                    name=f"k8s-watch-{self.cluster_id}-{kind}",
                )
                t.start()
                self._threads.append(t)

            t_metrics = threading.Thread(
                target=self._metrics_loop,
                daemon=True,
                name=f"k8s-metrics-{self.cluster_id}",
            )
            t_metrics.start()
            self._threads.append(t_metrics)

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        with self._lock:
            for w in list(self._active_watches):
                try:
                    w.stop()
                except Exception:
                    pass
            self._active_watches.clear()

    def is_core_synced(self) -> bool:
        return self._core_synced_event.is_set()

    def wait_initial_sync(self, timeout: float = 8.0) -> bool:
        self.start()
        return self._core_synced_event.wait(timeout=timeout)

    def _get_store(self, kind: str) -> Dict[Any, Any]:
        return getattr(self, kind)

    def _recompute_node_capacity_locked(self) -> None:
        cpu_cap_total = 0
        mem_cap_total = 0
        for n in self.nodes.values():
            status = getattr(n, "status", None)
            cap = getattr(status, "capacity", None) if status else None
            cap_dict = cap or {}
            cpu_cap_total += parse_cpu_millicores(cap_dict.get("cpu")) or 4000
            mem_cap_total += parse_memory_mib(cap_dict.get("memory")) or 8192
        self._cluster_cpu_cap = cpu_cap_total
        self._cluster_mem_cap = mem_cap_total

    def _get_sorted_namespaces_locked(self) -> List[str]:
        if self._sorted_namespaces_cache is None:
            self._sorted_namespaces_cache = sorted(self.namespaces.keys())
        return self._sorted_namespaces_cache

    def _set_pod_indices_locked(self, key: Tuple[str, str], obj: Any) -> None:
        if _pod_is_degraded(obj):
            self._degraded_pods.add(key)
        else:
            self._degraded_pods.discard(key)

        prev_node = self._pod_node_map.get(key)
        spec = getattr(obj, "spec", None)
        new_node = getattr(spec, "node_name", None) if spec else None
        if prev_node != new_node:
            if prev_node:
                prev_count = self._node_pod_counts.get(prev_node, 0) - 1
                if prev_count <= 0:
                    self._node_pod_counts.pop(prev_node, None)
                else:
                    self._node_pod_counts[prev_node] = prev_count
            if new_node:
                self._node_pod_counts[new_node] = self._node_pod_counts.get(new_node, 0) + 1
                self._pod_node_map[key] = new_node
            else:
                self._pod_node_map.pop(key, None)

        self._pod_request_cache[key] = _extract_pod_requests(obj)

    def _delete_pod_indices_locked(self, key: Tuple[str, str]) -> None:
        self._degraded_pods.discard(key)
        prev_node = self._pod_node_map.pop(key, None)
        if prev_node:
            prev_count = self._node_pod_counts.get(prev_node, 0) - 1
            if prev_count <= 0:
                self._node_pod_counts.pop(prev_node, None)
            else:
                self._node_pod_counts[prev_node] = prev_count
        self._pod_request_cache.pop(key, None)
        self.pod_metrics.pop(key, None)
        self.metrics_history.pop(key, None)

    def _replace_store_locked(self, kind: str, namespaced: bool, items: List[Any]) -> None:
        store = self._get_store(kind)
        store.clear()

        if namespaced:
            ns_index = self._by_ns[kind]
            ns_index.clear()
            if kind == "pods":
                self._degraded_pods.clear()
                self._node_pod_counts.clear()
                self._pod_node_map.clear()
                self._pod_request_cache.clear()
                alive_keys: Set[Tuple[str, str]] = set()
            else:
                alive_keys = set()

            for obj in items:
                meta = getattr(obj, "metadata", None)
                name = getattr(meta, "name", None)
                if not name:
                    continue
                ns = getattr(meta, "namespace", "default") or "default"
                key = (ns, name)
                store[key] = obj
                bucket = ns_index.get(ns)
                if bucket is None:
                    bucket = {}
                    ns_index[ns] = bucket
                bucket[name] = obj

                if kind == "pods":
                    alive_keys.add(key)
                    self._set_pod_indices_locked(key, obj)

            if kind == "pods":
                for stale_key in list(self.metrics_history.keys()):
                    if stale_key not in alive_keys:
                        self.metrics_history.pop(stale_key, None)
                for stale_key in list(self.pod_metrics.keys()):
                    if stale_key not in alive_keys:
                        self.pod_metrics.pop(stale_key, None)
        else:
            for obj in items:
                meta = getattr(obj, "metadata", None)
                name = getattr(meta, "name", None)
                if not name:
                    continue
                store[name] = obj
            if kind == "namespaces":
                self._sorted_namespaces_cache = None
            elif kind == "nodes":
                self._recompute_node_capacity_locked()

    def _upsert_object_locked(self, kind: str, namespaced: bool, name: str, obj: Any, ns: str = "default") -> None:
        store = self._get_store(kind)
        if namespaced:
            key: Any = (ns, name)
            store[key] = obj
            ns_index = self._by_ns[kind]
            bucket = ns_index.get(ns)
            if bucket is None:
                bucket = {}
                ns_index[ns] = bucket
            bucket[name] = obj
            if kind == "pods":
                self._set_pod_indices_locked(key, obj)
        else:
            store[name] = obj
            if kind == "namespaces":
                self._sorted_namespaces_cache = None
            elif kind == "nodes":
                self._recompute_node_capacity_locked()

    def _delete_object_locked(self, kind: str, namespaced: bool, name: str, ns: str = "default") -> None:
        store = self._get_store(kind)
        if namespaced:
            key: Any = (ns, name)
            store.pop(key, None)
            bucket = self._by_ns[kind].get(ns)
            if bucket is not None:
                bucket.pop(name, None)
                if not bucket:
                    self._by_ns[kind].pop(ns, None)
            if kind == "pods":
                self._delete_pod_indices_locked(key)
        else:
            store.pop(name, None)
            if kind == "namespaces":
                self._sorted_namespaces_cache = None
            elif kind == "nodes":
                self._recompute_node_capacity_locked()

    def _merge_batch_locked(self, kind: str, namespaced: bool, items: List[Any]) -> Set[str]:
        """Incrementally merge a fetched page without clearing items from other pages or namespaces."""
        affected_ns: Set[str] = set()
        store = self._get_store(kind)
        if namespaced:
            ns_index = self._by_ns[kind]
            for obj in items:
                meta = getattr(obj, "metadata", None)
                name = getattr(meta, "name", None)
                if not name:
                    continue
                ns = getattr(meta, "namespace", "default") or "default"
                key = (ns, name)
                store[key] = obj
                bucket = ns_index.get(ns)
                if bucket is None:
                    bucket = {}
                    ns_index[ns] = bucket
                bucket[name] = obj
                affected_ns.add(ns)
                if kind == "pods":
                    self._set_pod_indices_locked(key, obj)
        else:
            for obj in items:
                meta = getattr(obj, "metadata", None)
                name = getattr(meta, "name", None)
                if not name:
                    continue
                store[name] = obj
            if kind == "namespaces":
                self._sorted_namespaces_cache = None
            elif kind == "nodes":
                self._recompute_node_capacity_locked()
        return affected_ns

    def _reconcile_namespace_locked(self, kind: str, namespace: str, items: List[Any]) -> None:
        """Atomically replace cached objects for a single namespace (leaves other namespaces untouched)."""
        store = self._get_store(kind)
        ns_index = self._by_ns[kind]
        prev_bucket = ns_index.get(namespace, {})
        alive_names: Set[str] = set()
        new_bucket: Dict[str, Any] = {}

        for obj in items:
            meta = getattr(obj, "metadata", None)
            name = getattr(meta, "name", None)
            if not name:
                continue
            ns = getattr(meta, "namespace", None) or namespace
            key = (ns, name)
            store[key] = obj
            new_bucket[name] = obj
            alive_names.add(name)
            if kind == "pods":
                self._set_pod_indices_locked(key, obj)

        for stale_name in list(prev_bucket.keys()):
            if stale_name not in alive_names:
                stale_key = (namespace, stale_name)
                store.pop(stale_key, None)
                if kind == "pods":
                    self._delete_pod_indices_locked(stale_key)

        if new_bucket:
            ns_index[namespace] = new_bucket
        else:
            ns_index.pop(namespace, None)

    def needs_namespace_hydration(self, namespace: str) -> bool:
        if not namespace:
            return False
        with self._lock:
            for kind in ("pods", "secrets", "configmaps", "pvcs", "serviceaccounts"):
                if kind in self._cluster_wide_denied or kind not in self._synced_kinds:
                    return True
            return False

    def ensure_namespace_hydrated(
        self,
        namespace: str,
        force: bool = False,
        wait_timeout: float = 0.0,
    ) -> None:
        """Fetch resources directly for one namespace when cluster-wide sync is slow or 403-denied."""
        if not namespace:
            return
        with self._lock:
            if not force and not self.needs_namespace_hydration(namespace):
                return
            now = time.monotonic()
            if namespace in self._hydrating_ns:
                event = self._ns_hydrate_events.get(namespace)
                should_start = False
            else:
                last_at = self._hydrated_ns_at.get(namespace)
                if not force and last_at is not None and (now - last_at) < 8.0:
                    event = self._ns_hydrate_events.get(namespace)
                    should_start = False
                else:
                    event = threading.Event()
                    self._ns_hydrate_events[namespace] = event
                    self._hydrating_ns.add(namespace)
                    should_start = True

        if should_start:
            t = threading.Thread(
                target=self._hydrate_namespace_worker,
                args=(namespace, event),
                daemon=True,
                name=f"k8s-hydrate-{self.cluster_id}-{namespace}",
            )
            t.start()

        if wait_timeout > 0 and event is not None and not event.is_set():
            event.wait(timeout=wait_timeout)

    def _hydrate_namespace_worker(self, namespace: str, done_event: threading.Event) -> None:
        try:
            api_client = self._api_client_factory()
            core_v1 = client.CoreV1Api(api_client)
            apps_v1 = client.AppsV1Api(api_client)
            net_v1 = client.NetworkingV1Api(api_client)

            # Fetch pods FIRST so pod counts and nodes populate immediately before secondary kinds.
            ns_specs: List[Tuple[str, Callable[..., Any]]] = [
                ("pods", lambda **kw: core_v1.list_namespaced_pod(namespace, **kw)),
                ("services", lambda **kw: core_v1.list_namespaced_service(namespace, **kw)),
                ("deployments", lambda **kw: apps_v1.list_namespaced_deployment(namespace, **kw)),
                ("statefulsets", lambda **kw: apps_v1.list_namespaced_stateful_set(namespace, **kw)),
                ("endpoints", lambda **kw: core_v1.list_namespaced_endpoints(namespace, **kw)),
                ("ingresses", lambda **kw: net_v1.list_namespaced_ingress(namespace, **kw)),
                ("secrets", lambda **kw: core_v1.list_namespaced_secret(namespace, **kw)),
                ("configmaps", lambda **kw: core_v1.list_namespaced_config_map(namespace, **kw)),
                ("pvcs", lambda **kw: core_v1.list_namespaced_persistent_volume_claim(namespace, **kw)),
                ("serviceaccounts", lambda **kw: core_v1.list_namespaced_service_account(namespace, **kw)),
            ]

            for kind, list_fn in ns_specs:
                if self._stop_event.is_set():
                    return

                with self._lock:
                    # Skip kinds already synced cluster-wide (unless cluster-wide RBAC denied them)
                    if kind in self._synced_kinds and kind not in self._cluster_wide_denied:
                        continue

                def _on_ns_page(page_items: List[Any], _kind: str = kind) -> None:
                    with self._lock:
                        self._merge_batch_locked(_kind, True, page_items)
                        self._last_sync_at = iso_now()
                    if _kind == "pods":
                        self._emit_change(namespace)

                try:
                    items, _rv = _list_all_paginated(
                        list_fn,
                        stop_event=self._stop_event,
                        limit=DEFAULT_LIST_PAGE_LIMIT,
                        request_timeout=(10, 20),
                        max_pages=20,
                        max_page_retries=2,
                        on_page=_on_ns_page,
                    )
                    if self._stop_event.is_set():
                        return
                    with self._lock:
                        if kind not in self._synced_kinds or kind in self._cluster_wide_denied:
                            self._reconcile_namespace_locked(kind, namespace, items)
                            self._last_sync_at = iso_now()
                    if kind == "pods":
                        self._emit_change(namespace)
                        # Unblock wait_timeout callers as soon as pods are ready
                        done_event.set()
                    else:
                        self._emit_change(f"__quiet__:{namespace}")
                except ApiException as err:
                    print(f"[k8s-watch] {self.cluster_id}/ns={namespace}/{kind}: API error ({err.status}): {err.reason}")
                except Exception as err:
                    print(f"[k8s-watch] {self.cluster_id}/ns={namespace}/{kind}: {format_sync_error(err)}")
        finally:
            done_event.set()
            with self._lock:
                self._hydrating_ns.discard(namespace)
                self._hydrated_ns_at[namespace] = time.monotonic()

    def _fetch_version_once(self) -> None:
        backoff = 2.0
        for _ in range(4):
            if self._stop_event.is_set():
                return
            try:
                ac = self._api_client_factory()
                ver = client.VersionApi(ac).get_code(_request_timeout=(10, 20))
                with self._lock:
                    self.k8s_version = getattr(ver, "git_version", "v1.x")
                self._emit_change(None)
                return
            except Exception:
                self._wait_backoff(backoff)
                backoff = min(15.0, backoff * 2.0)

    def _mark_synced(self, kind: str) -> None:
        with self._lock:
            self._synced_kinds.add(kind)
            self._retrying_kinds.pop(kind, None)
            self._timed_out_kinds.discard(kind)
            self._last_sync_at = iso_now()
            if not self._retrying_kinds:
                self._last_sync_error = None
            if all(k in self._synced_kinds for k in CORE_REQUIRED_KINDS):
                self._core_synced_event.set()

    def _record_kind_error(self, kind: str, err: BaseException) -> None:
        reason = format_sync_error(err)
        timed_out = is_timeout_error(err)
        should_log = False
        with self._lock:
            if self._retrying_kinds.get(kind) != reason:
                should_log = True
            self._retrying_kinds[kind] = reason
            if timed_out:
                self._timed_out_kinds.add(kind)
            self._last_sync_error = reason
        if should_log:
            print(f"[k8s-watch] {self.cluster_id}/{kind}: {reason} ({err})")
        self._emit_change(None if kind in SUMMARY_IMPACT_KINDS else "__quiet__:")

    def _build_sync_status_locked(self) -> Dict[str, Any]:
        all_kind_names = ("namespaces", "nodes") + NAMESPACED_KINDS
        total_kinds = len(all_kind_names)
        pending_core = sorted(k for k in CORE_REQUIRED_KINDS if k not in self._synced_kinds)
        pending_all = sorted(k for k in all_kind_names if k not in self._synced_kinds)
        core_synced = len(CORE_REQUIRED_KINDS) - len(pending_core)
        all_synced = len(pending_all) == 0
        pods_denied = "pods" in self._cluster_wide_denied
        last_error = self._last_sync_error
        if not last_error and pods_denied:
            last_error = "Cluster-wide pods list denied (403) — showing active namespace only"
        return {
            "syncedCore": core_synced,
            "totalCore": len(CORE_REQUIRED_KINDS),
            "pendingCoreKinds": pending_core,
            "syncedKinds": len(self._synced_kinds),
            "totalKinds": total_kinds,
            "pendingKinds": pending_all,
            "allSynced": all_synced,
            "slow": bool(self._timed_out_kinds or self._retrying_kinds),
            "retryingKinds": sorted(self._retrying_kinds.keys()),
            "timedOutKinds": sorted(self._timed_out_kinds),
            "namespacedFallback": pods_denied,
            "clusterWideDeniedKinds": sorted(self._cluster_wide_denied),
            "lastError": last_error,
            "lastSyncedAt": self._last_sync_at,
        }

    def _watch_resource_loop(
        self,
        kind: str,
        namespaced: bool,
        fn_builder: Callable[[client.ApiClient], Callable[..., Any]],
        is_core: bool = True,
        secondary_delay: float = 0.0,
    ) -> None:
        # Gate heavy non-core kinds (configmaps, secrets, etc.) until core kinds sync or 15s elapses,
        # preventing AKS/EKS API server throttling from stalling core cluster readiness.
        if not is_core and not self._stop_event.is_set():
            self._core_synced_event.wait(timeout=15.0)
            if self._stop_event.is_set():
                return
            if secondary_delay > 0:
                self._stop_event.wait(timeout=secondary_delay)
                if self._stop_event.is_set():
                    return

        backoff = 1.5
        logged_initial_sync = False
        # Heavy cluster-wide and core kinds get longer read timeouts with adaptive page shrinking
        page_timeout: Tuple[int, int] = (
            (10, 60) if (is_core or kind in ("configmaps", "secrets", "endpoints")) else (10, 40)
        )

        def _on_page_retry(_attempt: int, _limit: int, err: BaseException) -> None:
            self._record_kind_error(kind, err)

        while not self._stop_event.is_set():
            api_client = self._api_client_factory()
            list_fn = fn_builder(api_client)
            rv: Optional[str] = None
            saw_partial = False
            sync_started = time.monotonic()

            def _on_page(page_items: List[Any]) -> None:
                nonlocal saw_partial
                saw_partial = True
                with self._lock:
                    self._merge_batch_locked(kind, namespaced, page_items)
                    self._last_sync_at = iso_now()
                self._emit_change(None if kind in SUMMARY_IMPACT_KINDS else "__quiet__:")

            try:
                items, rv = _list_all_paginated(
                    list_fn,
                    stop_event=self._stop_event,
                    limit=DEFAULT_LIST_PAGE_LIMIT,
                    request_timeout=page_timeout,
                    max_page_retries=3,
                    on_retry=_on_page_retry,
                    on_page=_on_page,
                )
                if self._stop_event.is_set():
                    return

                with self._lock:
                    self._cluster_wide_denied.discard(kind)
                    self._replace_store_locked(kind, namespaced, items)

                self._mark_synced(kind)
                if not logged_initial_sync:
                    logged_initial_sync = True
                    print(
                        f"[k8s-watch] {self.cluster_id}/{kind}: synced {len(items)} items "
                        f"in {time.monotonic() - sync_started:.1f}s"
                    )
                # Always emit a summary update when any kind finishes initial sync so syncedKinds/totalKinds stays live
                self._emit_change(None)
                backoff = 1.5
            except ApiException as err:
                if err.status in (403, 404):
                    if err.status == 403:
                        with self._lock:
                            first_deny = kind not in self._cluster_wide_denied
                            self._cluster_wide_denied.add(kind)
                        if first_deny:
                            print(
                                f"[k8s-watch] {self.cluster_id}/{kind}: cluster-wide list denied (403); "
                                "using active namespace hydration fallback."
                            )
                    elif err.status == 404:
                        print(f"[k8s-watch] {self.cluster_id}/{kind}: endpoint not found (404).")
                    self._mark_synced(kind)
                    self._emit_change(None)
                    self._wait_backoff(60.0)
                    continue
                if saw_partial:
                    print(
                        f"[k8s-watch] {self.cluster_id}/{kind}: keeping partial pages after mid-list error ({err.status})."
                    )
                self._record_kind_error(kind, err)
                jitter = random.uniform(0.1, 0.7)
                self._wait_backoff(backoff + jitter)
                backoff = min(30.0, backoff * 1.6)
                continue
            except Exception as err:
                if saw_partial:
                    print(
                        f"[k8s-watch] {self.cluster_id}/{kind}: keeping partial pages after mid-list error ({format_sync_error(err)})."
                    )
                self._record_kind_error(kind, err)
                jitter = random.uniform(0.1, 0.7)
                self._wait_backoff(backoff + jitter)
                backoff = min(30.0, backoff * 1.6)
                continue

            # Enter long-lived Watch stream from resourceVersion (keeps cached data intact on timeout)
            while not self._stop_event.is_set():
                w = watch.Watch()
                with self._lock:
                    self._active_watches.append(w)
                try:
                    kwargs: Dict[str, Any] = {
                        "timeout_seconds": 60,
                        "_request_timeout": (10, 75),
                        "allow_watch_bookmarks": True,
                    }
                    if rv:
                        kwargs["resource_version"] = rv
                    try:
                        stream = w.stream(list_fn, **kwargs)
                    except TypeError:
                        kwargs.pop("allow_watch_bookmarks", None)
                        kwargs["_request_timeout"] = 75
                        stream = w.stream(list_fn, **kwargs)

                    for event in stream:
                        if self._stop_event.is_set():
                            break
                        ev_type = event.get("type")
                        obj = event.get("object")

                        if ev_type == "ERROR":
                            code = getattr(obj, "code", None) if not isinstance(obj, dict) else obj.get("code")
                            if code == 410:
                                rv = None
                                break
                            continue

                        meta = getattr(obj, "metadata", None)
                        new_rv = getattr(meta, "resource_version", None) if meta else None
                        if new_rv:
                            rv = new_rv

                        if ev_type == "BOOKMARK" or obj is None or not meta:
                            continue

                        name = getattr(meta, "name", None)
                        if not name:
                            continue

                        affected_ns: Optional[str] = None
                        with self._lock:
                            self._retrying_kinds.pop(kind, None)
                            self._timed_out_kinds.discard(kind)
                            if not self._retrying_kinds:
                                self._last_sync_error = None
                            if namespaced:
                                ns = getattr(meta, "namespace", "default") or "default"
                                affected_ns = ns
                                if ev_type == "DELETED":
                                    self._delete_object_locked(kind, True, name, ns)
                                elif ev_type in ("ADDED", "MODIFIED"):
                                    self._upsert_object_locked(kind, True, name, obj, ns)
                            else:
                                if ev_type == "DELETED":
                                    self._delete_object_locked(kind, False, name)
                                elif ev_type in ("ADDED", "MODIFIED"):
                                    self._upsert_object_locked(kind, False, name, obj)

                        if kind in SUMMARY_IMPACT_KINDS:
                            self._emit_change(affected_ns)
                        else:
                            self._emit_change(f"__quiet__:{affected_ns or ''}")
                    backoff = 1.5
                    if rv is None:
                        break
                except ApiException as err:
                    if err.status == 410:
                        rv = None
                        break
                    if err.status in (403, 404):
                        self._wait_backoff(60.0)
                        break
                    self._record_kind_error(kind, err)
                    jitter = random.uniform(0.1, 0.7)
                    self._wait_backoff(backoff + jitter)
                    backoff = min(30.0, backoff * 1.6)
                    break
                except Exception as err:
                    if not is_timeout_error(err):
                        self._record_kind_error(kind, err)
                    jitter = random.uniform(0.1, 0.7)
                    self._wait_backoff(backoff + jitter)
                    backoff = min(30.0, backoff * 1.6)
                    break
                finally:
                    with self._lock:
                        if w in self._active_watches:
                            self._active_watches.remove(w)

    def _compute_metrics_interval(self) -> float:
        with self._lock:
            is_active = self._is_active_cluster
            pod_count = len(self.pods)
        if not is_active:
            return 30.0
        if pod_count > 1000:
            return 20.0
        if pod_count > 250:
            return 10.0
        return 5.0

    def _metrics_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                ac = self._api_client_factory()
                custom_api = client.CustomObjectsApi(ac)

                new_pod_metrics: Dict[Tuple[str, str], Tuple[int, int]] = {}
                try:
                    res_pods = custom_api.list_cluster_custom_object(
                        group="metrics.k8s.io",
                        version="v1beta1",
                        plural="pods",
                        _request_timeout=(8, 25),
                    )
                    for item in res_pods.get("items", []):
                        meta = item.get("metadata", {})
                        p_name = meta.get("name")
                        p_ns = meta.get("namespace") or "default"
                        if not p_name:
                            continue
                        cpu_total = 0
                        mem_total = 0
                        for c in item.get("containers", []):
                            usage = c.get("usage", {})
                            cpu_total += parse_cpu_millicores(usage.get("cpu"))
                            mem_total += parse_memory_mib(usage.get("memory"))
                        new_pod_metrics[(p_ns, p_name)] = (cpu_total, mem_total)
                except Exception:
                    pass

                new_node_metrics: Dict[str, Tuple[int, int]] = {}
                try:
                    res_nodes = custom_api.list_cluster_custom_object(
                        group="metrics.k8s.io",
                        version="v1beta1",
                        plural="nodes",
                        _request_timeout=(8, 25),
                    )
                    for item in res_nodes.get("items", []):
                        n_name = item.get("metadata", {}).get("name")
                        usage = item.get("usage", {})
                        if n_name:
                            new_node_metrics[n_name] = (
                                parse_cpu_millicores(usage.get("cpu")),
                                parse_memory_mib(usage.get("memory")),
                            )
                except Exception:
                    pass

                now_iso = iso_now()
                with self._lock:
                    if new_pod_metrics:
                        self.pod_metrics = new_pod_metrics
                    if new_node_metrics:
                        self.node_metrics = new_node_metrics

                    # Record a fresh metric point for each cached pod using pre-parsed request cache
                    for key, pod_obj in list(self.pods.items()):
                        live = self.pod_metrics.get(key)
                        if live is None:
                            cpu_req, mem_req = self._pod_request_cache.get(key, (0, 0))
                            phase = pod_obj.status.phase if getattr(pod_obj, "status", None) else "Pending"
                            live = (cpu_req or 100, mem_req or 128) if phase == "Running" else (0, 0)

                        hist = self.metrics_history.setdefault(key, [])
                        hist.append(
                            {
                                "timestamp": now_iso,
                                "cpuMillicores": live[0],
                                "memMiB": live[1],
                                "networkRxKBps": 0,
                                "networkTxKBps": 0,
                            }
                        )
                        if len(hist) > MAX_METRICS_HISTORY_POINTS:
                            del hist[:-MAX_METRICS_HISTORY_POINTS]

                    should_emit = self._core_synced_event.is_set() and self._is_active_cluster

                if should_emit:
                    self._emit_change("__metrics__")
            except Exception:
                pass

            self._stop_event.wait(self._compute_metrics_interval())

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            provider, region = infer_provider(self.context_name, self.server_url)
            all_ns = self._get_sorted_namespaces_locked()
            pods_by_ns = self._by_ns["pods"]

            # Include namespaces discovered only via pods if namespace list is still syncing
            if all_ns:
                ns_list = all_ns
            elif pods_by_ns:
                ns_list = sorted(pods_by_ns.keys())
            else:
                ns_list = ["default"]

            ns_pod_counts: Dict[str, int] = {
                ns: len(pods_by_ns.get(ns, ()))
                for ns in ns_list
            }
            for pod_ns, bucket in pods_by_ns.items():
                if pod_ns not in ns_pod_counts:
                    ns_pod_counts[pod_ns] = len(bucket)

            degraded = bool(self._degraded_pods)
            synced = self.is_core_synced()
            sync_status = self._build_sync_status_locked()
            return {
                "id": self.cluster_id,
                "name": self.cluster_id,
                "contextName": self.context_name if self.context_name != "__incluster__" else "in-cluster",
                "provider": provider,
                "region": region,
                "k8sVersion": self.k8s_version,
                "status": "Degraded" if degraded else "Healthy",
                "namespaces": ns_list,
                "namespaceCount": len(ns_list),
                "namespacePodCounts": ns_pod_counts,
                "nodeCount": len(self.nodes),
                "podCount": len(self.pods),
                "watcherState": "synced" if synced else ("syncing" if self._started else "idle"),
                "syncing": self._started and not synced,
                "slow": sync_status["slow"],
                "lastError": sync_status["lastError"],
                "syncStatus": sync_status,
            }

    def get_namespaces_page(
        self,
        query: str = "",
        offset: int = 0,
        limit: int = 100,
        hide_empty: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            all_ns = self._get_sorted_namespaces_locked()
            pods_by_ns = self._by_ns["pods"]
            if not all_ns and pods_by_ns:
                all_ns = sorted(pods_by_ns.keys())

            q = query.strip().lower()
            filtered: List[Tuple[str, int]] = []
            for ns in all_ns:
                count = len(pods_by_ns.get(ns, ()))
                if hide_empty and count == 0:
                    continue
                if q and q not in ns.lower():
                    continue
                filtered.append((ns, count))

            # Sort active/non-empty namespaces ahead of empty ones, then alphabetically
            filtered.sort(key=lambda item: (0 if item[1] > 0 else 1, item[0]))
            total = len(filtered)
            safe_offset = max(0, offset)
            safe_limit = max(1, min(500, limit))
            page = filtered[safe_offset : safe_offset + safe_limit]

            return {
                "namespaces": [ns for ns, _ in page],
                "namespacePodCounts": {ns: cnt for ns, cnt in page},
                "total": total,
                "totalAll": len(all_ns),
                "offset": safe_offset,
                "limit": safe_limit,
                "hasMore": (safe_offset + len(page)) < total,
            }

    def get_namespace_snapshot(self, namespace: str) -> Dict[str, Any]:
        with self._lock:
            ns_endpoints = self._by_ns["endpoints"].get(namespace, {})
            ns_ingresses = self._by_ns["ingresses"].get(namespace, {})
            ns_services = self._by_ns["services"].get(namespace, {})
            ns_deployments = self._by_ns["deployments"].get(namespace, {})
            ns_statefulsets = self._by_ns["statefulsets"].get(namespace, {})
            ns_daemonsets = self._by_ns["daemonsets"].get(namespace, {})
            ns_jobs = self._by_ns["jobs"].get(namespace, {})
            ns_cronjobs = self._by_ns["cronjobs"].get(namespace, {})
            ns_pods = self._by_ns["pods"].get(namespace, {})
            ns_configmaps = self._by_ns["configmaps"].get(namespace, {})
            ns_secrets = self._by_ns["secrets"].get(namespace, {})
            ns_pvcs_map = self._by_ns["pvcs"].get(namespace, {})
            ns_serviceaccounts = self._by_ns["serviceaccounts"].get(namespace, {})
            ns_quotas_map = self._by_ns["resource_quotas"].get(namespace, {})

            # Endpoints lookup by service name
            endpoints_by_svc: Dict[str, List[str]] = {}
            for ep_name, ep in ns_endpoints.items():
                target_pods: List[str] = []
                for subset in ep.subsets or []:
                    for addr in (subset.addresses or []) + (subset.not_ready_addresses or []):
                        ref = getattr(addr, "target_ref", None)
                        if ref and getattr(ref, "kind", None) == "Pod" and getattr(ref, "name", None):
                            if ref.name not in target_pods:
                                target_pods.append(ref.name)
                if target_pods:
                    endpoints_by_svc[ep_name] = target_pods

            # Ingresses
            ingresses: List[Dict[str, Any]] = []
            for ing_name, ing in ns_ingresses.items():
                rules = ing.spec.rules if ing.spec and ing.spec.rules else []
                host = rules[0].host if rules and rules[0].host else "*"
                target_services: List[str] = []
                for rule in rules:
                    if rule.http and rule.http.paths:
                        for p in rule.http.paths:
                            svc_name = p.backend.service.name if p.backend and p.backend.service else None
                            if svc_name and svc_name not in target_services:
                                target_services.append(svc_name)
                ing_class = (ing.spec.ingress_class_name if ing.spec else None) or "nginx"
                has_tls = bool(ing.spec and ing.spec.tls)
                ingresses.append(
                    {
                        "id": f"ing-{ing_name}",
                        "name": ing_name,
                        "namespace": namespace,
                        "host": host,
                        "ingressClass": ing_class,
                        "tls": has_tls,
                        "targetServiceNames": target_services,
                        "status": "Healthy",
                    }
                )

            # Services
            services: List[Dict[str, Any]] = []
            for svc_name, svc in ns_services.items():
                spec = svc.spec
                selector = dict(spec.selector or {}) if spec else {}
                selector_app = (
                    selector.get("app")
                    or selector.get("app.kubernetes.io/name")
                    or selector.get("k8s-app")
                    or selector.get("run")
                    or (next(iter(selector.values())) if selector else svc_name)
                )
                ports = []
                if spec and spec.ports:
                    for sp in spec.ports:
                        ports.append(f"{sp.port}/{sp.protocol or 'TCP'} -> {sp.target_port}")
                svc_type = (
                    spec.type if spec and spec.type in ("ClusterIP", "LoadBalancer", "NodePort") else "ClusterIP"
                )
                services.append(
                    {
                        "id": f"svc-{svc_name}",
                        "name": svc_name,
                        "namespace": namespace,
                        "type": svc_type,
                        "clusterIp": (spec.cluster_ip if spec and spec.cluster_ip else "None"),
                        "ports": ports or ["80/TCP"],
                        "selectorApp": selector_app,
                        "selector": selector,
                        "endpointPodNames": endpoints_by_svc.get(svc_name, []),
                        "status": "Healthy",
                    }
                )

            # Workloads (Deployments + StatefulSets + DaemonSets + Jobs + CronJobs)
            workloads: List[Dict[str, Any]] = []
            for name, dep in ns_deployments.items():
                tpl = dep.spec.template if dep.spec else None
                tpl_meta = tpl.metadata if tpl else None
                tpl_spec = tpl.spec if tpl else None
                labels = dict((tpl_meta.labels if tpl_meta else None) or {})
                app_label = (
                    labels.get("app")
                    or labels.get("app.kubernetes.io/name")
                    or labels.get("k8s-app")
                    or labels.get("run")
                    or name
                )
                containers = tpl_spec.containers if tpl_spec else []
                volumes = (tpl_spec.volumes if tpl_spec else None) or []
                cfg_refs, sec_refs, pvc_refs = extract_workload_refs(containers, volumes, tpl_spec)
                sa_name = (
                    getattr(tpl_spec, "service_account_name", None)
                    or getattr(tpl_spec, "service_account", None)
                    or "default"
                )
                desired = dep.spec.replicas if dep.spec and dep.spec.replicas is not None else 1
                ready = dep.status.ready_replicas if dep.status and dep.status.ready_replicas is not None else 0
                status = (
                    "Healthy"
                    if ready >= desired and desired > 0
                    else ("Pending" if ready == 0 and desired > 0 else "Degraded")
                )
                workloads.append(
                    {
                        "id": f"dep-{name}",
                        "name": name,
                        "kind": "Deployment",
                        "namespace": namespace,
                        "appLabel": app_label,
                        "labels": labels,
                        "desiredReplicas": desired,
                        "readyReplicas": ready,
                        "image": containers[0].image if containers else "unknown",
                        "strategy": (
                            dep.spec.strategy.type
                            if dep.spec and dep.spec.strategy and dep.spec.strategy.type
                            else "RollingUpdate"
                        ),
                        "configRefs": cfg_refs,
                        "secretRefs": sec_refs,
                        "pvcRefs": pvc_refs,
                        "serviceAccountName": sa_name,
                        "status": status,
                    }
                )

            for name, sts in ns_statefulsets.items():
                tpl = sts.spec.template if sts.spec else None
                tpl_meta = tpl.metadata if tpl else None
                tpl_spec = tpl.spec if tpl else None
                labels = dict((tpl_meta.labels if tpl_meta else None) or {})
                app_label = (
                    labels.get("app")
                    or labels.get("app.kubernetes.io/name")
                    or labels.get("k8s-app")
                    or labels.get("run")
                    or name
                )
                containers = tpl_spec.containers if tpl_spec else []
                volumes = (tpl_spec.volumes if tpl_spec else None) or []
                cfg_refs, sec_refs, pvc_refs = extract_workload_refs(containers, volumes, tpl_spec)
                sa_name = (
                    getattr(tpl_spec, "service_account_name", None)
                    or getattr(tpl_spec, "service_account", None)
                    or "default"
                )
                if sts.spec and sts.spec.volume_claim_templates:
                    for vct in sts.spec.volume_claim_templates:
                        if vct.metadata and vct.metadata.name and vct.metadata.name not in pvc_refs:
                            pvc_refs.append(vct.metadata.name)
                desired = sts.spec.replicas if sts.spec and sts.spec.replicas is not None else 1
                ready = sts.status.ready_replicas if sts.status and sts.status.ready_replicas is not None else 0
                status = (
                    "Healthy"
                    if ready >= desired and desired > 0
                    else ("Pending" if ready == 0 and desired > 0 else "Degraded")
                )
                workloads.append(
                    {
                        "id": f"sts-{name}",
                        "name": name,
                        "kind": "StatefulSet",
                        "namespace": namespace,
                        "appLabel": app_label,
                        "labels": labels,
                        "desiredReplicas": desired,
                        "readyReplicas": ready,
                        "image": containers[0].image if containers else "unknown",
                        "strategy": "RollingUpdate",
                        "configRefs": cfg_refs,
                        "secretRefs": sec_refs,
                        "pvcRefs": pvc_refs,
                        "serviceAccountName": sa_name,
                        "status": status,
                    }
                )

            for name, ds in ns_daemonsets.items():
                tpl = ds.spec.template if ds.spec else None
                tpl_meta = tpl.metadata if tpl else None
                tpl_spec = tpl.spec if tpl else None
                labels = dict((tpl_meta.labels if tpl_meta else None) or {})
                app_label = (
                    labels.get("app")
                    or labels.get("app.kubernetes.io/name")
                    or labels.get("k8s-app")
                    or labels.get("run")
                    or name
                )
                containers = tpl_spec.containers if tpl_spec else []
                volumes = (tpl_spec.volumes if tpl_spec else None) or []
                cfg_refs, sec_refs, pvc_refs = extract_workload_refs(containers, volumes, tpl_spec)
                sa_name = (
                    getattr(tpl_spec, "service_account_name", None)
                    or getattr(tpl_spec, "service_account", None)
                    or "default"
                )
                desired = (
                    ds.status.desired_number_scheduled
                    if ds.status and ds.status.desired_number_scheduled is not None
                    else 0
                )
                ready = ds.status.number_ready if ds.status and ds.status.number_ready is not None else 0
                status = (
                    "Healthy"
                    if (desired == 0 or ready >= desired)
                    else ("Pending" if ready == 0 else "Degraded")
                )
                workloads.append(
                    {
                        "id": f"ds-{name}",
                        "name": name,
                        "kind": "DaemonSet",
                        "namespace": namespace,
                        "appLabel": app_label,
                        "labels": labels,
                        "desiredReplicas": desired,
                        "readyReplicas": ready,
                        "image": containers[0].image if containers else "unknown",
                        "strategy": (
                            ds.spec.update_strategy.type
                            if ds.spec and ds.spec.update_strategy and ds.spec.update_strategy.type
                            else "RollingUpdate"
                        ),
                        "configRefs": cfg_refs,
                        "secretRefs": sec_refs,
                        "pvcRefs": pvc_refs,
                        "serviceAccountName": sa_name,
                        "status": status,
                    }
                )

            for name, job in ns_jobs.items():
                tpl = job.spec.template if job.spec else None
                tpl_meta = tpl.metadata if tpl else None
                tpl_spec = tpl.spec if tpl else None
                labels = dict((tpl_meta.labels if tpl_meta else None) or {})
                app_label = (
                    labels.get("app")
                    or labels.get("app.kubernetes.io/name")
                    or labels.get("job-name")
                    or name
                )
                containers = tpl_spec.containers if tpl_spec else []
                volumes = (tpl_spec.volumes if tpl_spec else None) or []
                cfg_refs, sec_refs, pvc_refs = extract_workload_refs(containers, volumes, tpl_spec)
                sa_name = (
                    getattr(tpl_spec, "service_account_name", None)
                    or getattr(tpl_spec, "service_account", None)
                    or "default"
                )
                desired = job.spec.completions if job.spec and job.spec.completions is not None else 1
                succeeded = job.status.succeeded if job.status and job.status.succeeded is not None else 0
                failed = job.status.failed if job.status and job.status.failed is not None else 0
                status = "Healthy" if succeeded >= desired else ("Degraded" if failed > 0 else "Pending")
                workloads.append(
                    {
                        "id": f"job-{name}",
                        "name": name,
                        "kind": "Job",
                        "namespace": namespace,
                        "appLabel": app_label,
                        "labels": labels,
                        "desiredReplicas": desired,
                        "readyReplicas": succeeded,
                        "image": containers[0].image if containers else "unknown",
                        "strategy": "Batch",
                        "configRefs": cfg_refs,
                        "secretRefs": sec_refs,
                        "pvcRefs": pvc_refs,
                        "serviceAccountName": sa_name,
                        "status": status,
                    }
                )

            for name, cj in ns_cronjobs.items():
                tpl = (
                    cj.spec.job_template.spec.template
                    if cj.spec and cj.spec.job_template and cj.spec.job_template.spec
                    else None
                )
                tpl_meta = tpl.metadata if tpl else None
                tpl_spec = tpl.spec if tpl else None
                labels = dict((tpl_meta.labels if tpl_meta else None) or {})
                app_label = labels.get("app") or labels.get("app.kubernetes.io/name") or name
                containers = tpl_spec.containers if tpl_spec else []
                volumes = (tpl_spec.volumes if tpl_spec else None) or []
                cfg_refs, sec_refs, pvc_refs = extract_workload_refs(containers, volumes, tpl_spec)
                sa_name = (
                    getattr(tpl_spec, "service_account_name", None)
                    or getattr(tpl_spec, "service_account", None)
                    or "default"
                )
                suspended = bool(cj.spec and cj.spec.suspend)
                workloads.append(
                    {
                        "id": f"cj-{name}",
                        "name": name,
                        "kind": "CronJob",
                        "namespace": namespace,
                        "appLabel": app_label,
                        "labels": labels,
                        "desiredReplicas": 0 if suspended else 1,
                        "readyReplicas": len(cj.status.active or []) if cj.status else 0,
                        "image": containers[0].image if containers else "unknown",
                        "strategy": (cj.spec.schedule if cj.spec and cj.spec.schedule else "Schedule"),
                        "configRefs": cfg_refs,
                        "secretRefs": sec_refs,
                        "pvcRefs": pvc_refs,
                        "serviceAccountName": sa_name,
                        "status": "Pending" if suspended else "Healthy",
                    }
                )

            # Pods
            pods: List[Dict[str, Any]] = []
            now_dt = datetime.now(timezone.utc)
            now_iso = iso_now()
            referenced_sas: Set[str] = {
                w.get("serviceAccountName", "") for w in workloads if w.get("serviceAccountName")
            }
            for pod_name, p in ns_pods.items():
                key = (namespace, pod_name)
                labels = dict(p.metadata.labels or {})
                app_label = (
                    labels.get("app")
                    or labels.get("app.kubernetes.io/name")
                    or labels.get("k8s-app")
                    or labels.get("run")
                    or pod_name
                )
                workload_id = match_pod_workload(p, workloads, app_label)

                pod_status = "Running"
                restarts = 0
                last_event = None
                if p.metadata.deletion_timestamp:
                    pod_status = "Terminating"
                elif p.status:
                    phase = p.status.phase or "Pending"
                    c_statuses = p.status.container_statuses or []
                    for cs in c_statuses:
                        restarts += int(cs.restart_count or 0)
                        if cs.state and cs.state.waiting and cs.state.waiting.reason:
                            reason = cs.state.waiting.reason
                            if reason in ("CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull"):
                                pod_status = "CrashLoopBackOff"
                                last_event = cs.state.waiting.message or reason
                            elif pod_status == "Running":
                                pod_status = "Pending"
                                last_event = cs.state.waiting.message or reason
                    if pod_status == "Running" and phase != "Running":
                        pod_status = "Pending" if phase == "Pending" else "Degraded"

                raw_containers = (p.spec.containers if p.spec and p.spec.containers else []) or []
                raw_volumes = (p.spec.volumes if p.spec and p.spec.volumes else []) or []
                pod_cfg_refs, pod_sec_refs, pod_pvc_refs = extract_workload_refs(
                    raw_containers, raw_volumes, p.spec
                )
                pod_sa_name = (
                    (
                        getattr(p.spec, "service_account_name", None)
                        or getattr(p.spec, "service_account", None)
                        or "default"
                    )
                    if p.spec
                    else "default"
                )
                if pod_sa_name:
                    referenced_sas.add(pod_sa_name)

                containers = [c.name for c in raw_containers]
                cpu_req = 0
                cpu_lim = 0
                mem_req = 0
                mem_lim = 0
                for c in raw_containers:
                    res = c.resources
                    if res and res.requests:
                        cpu_req += parse_cpu_millicores(res.requests.get("cpu"))
                        mem_req += parse_memory_mib(res.requests.get("memory"))
                    if res and res.limits:
                        cpu_lim += parse_cpu_millicores(res.limits.get("cpu"))
                        mem_lim += parse_memory_mib(res.limits.get("memory"))

                cpu_req = cpu_req or 100
                cpu_lim = cpu_lim or max(500, cpu_req * 2)
                mem_req = mem_req or 128
                mem_lim = mem_lim or max(512, mem_req * 2)

                live_cpu, live_mem = self.pod_metrics.get(
                    key,
                    (cpu_req if pod_status == "Running" else 0, mem_req if pod_status == "Running" else 0),
                )

                created = p.metadata.creation_timestamp
                age_seconds = max(1, int((now_dt - created).total_seconds())) if created else 1

                hist = self.metrics_history.setdefault(key, [])
                if not hist:
                    hist.append(
                        {
                            "timestamp": now_iso,
                            "cpuMillicores": live_cpu,
                            "memMiB": live_mem,
                            "networkRxKBps": 0,
                            "networkTxKBps": 0,
                        }
                    )

                pods.append(
                    {
                        "id": pod_name,
                        "name": pod_name,
                        "namespace": namespace,
                        "appLabel": app_label,
                        "labels": labels,
                        "workloadId": workload_id,
                        "nodeName": (p.spec.node_name if p.spec and p.spec.node_name else "unscheduled"),
                        "ip": (p.status.pod_ip if p.status and p.status.pod_ip else "0.0.0.0"),
                        "status": pod_status,
                        "restarts": restarts,
                        "ageSeconds": age_seconds,
                        "containers": containers or ["app"],
                        "cpuRequestMillicores": cpu_req,
                        "cpuLimitMillicores": cpu_lim,
                        "cpuCurrentMillicores": live_cpu,
                        "memRequestMiB": mem_req,
                        "memLimitMiB": mem_lim,
                        "memCurrentMiB": live_mem,
                        "configRefs": pod_cfg_refs,
                        "secretRefs": pod_sec_refs,
                        "pvcRefs": pod_pvc_refs,
                        "serviceAccountName": pod_sa_name,
                        "metricsHistory": list(hist),
                        **({"lastEvent": last_event} if last_event else {}),
                    }
                )

            # ConfigMaps, Secrets, PVCs, ServiceAccounts
            configs: List[Dict[str, Any]] = []
            for cm_name, cm in ns_configmaps.items():
                if cm_name == "kube-root-ca.crt" and not pods and not workloads:
                    continue
                keys_len = len(cm.data or {})
                configs.append(
                    {
                        "id": f"cm-{cm_name}",
                        "name": cm_name,
                        "kind": "ConfigMap",
                        "namespace": namespace,
                        "summary": "CA root bundle" if cm_name == "kube-root-ca.crt" else f"{keys_len} keys",
                        "status": "Healthy",
                    }
                )
            for sec_name, sec in ns_secrets.items():
                sec_type = getattr(sec, "type", None) or "Opaque"
                if sec_type == "kubernetes.io/service-account-token":
                    continue
                configs.append(
                    {
                        "id": f"sec-{sec_name}",
                        "name": sec_name,
                        "kind": "Secret",
                        "namespace": namespace,
                        "summary": sec_type,
                        "status": "Healthy",
                    }
                )
            for pvc_name, pvc in ns_pvcs_map.items():
                storage = (
                    pvc.spec.resources.requests.get("storage")
                    if pvc.spec and pvc.spec.resources and pvc.spec.resources.requests
                    else "PVC"
                )
                phase = pvc.status.phase if pvc.status else "Bound"
                configs.append(
                    {
                        "id": f"pvc-{pvc_name}",
                        "name": pvc_name,
                        "kind": "PVC",
                        "namespace": namespace,
                        "summary": f"{storage} ({phase})",
                        "status": "Healthy" if phase == "Bound" else "Pending",
                    }
                )
            for sa_name, sa in ns_serviceaccounts.items():
                if sa_name == "default" and sa_name not in referenced_sas:
                    continue
                sec_count = len(getattr(sa, "secrets", None) or [])
                configs.append(
                    {
                        "id": f"sa-{sa_name}",
                        "name": sa_name,
                        "kind": "ServiceAccount",
                        "namespace": namespace,
                        "summary": f"{sec_count} tokens" if sec_count else "RBAC identity",
                        "status": "Healthy",
                    }
                )

            # Fast O(S + W + P) indexed service status resolution with selector fallback
            workloads_by_app: Dict[str, Dict[str, Any]] = {}
            for w in workloads:
                workloads_by_app.setdefault(w["appLabel"], w)
            pods_by_name: Dict[str, Dict[str, Any]] = {p["name"]: p for p in pods}
            pods_by_app: Dict[str, List[Dict[str, Any]]] = {}
            for p in pods:
                pods_by_app.setdefault(p["appLabel"], []).append(p)

            for svc in services:
                svc_selector = svc.get("selector") or {}
                svc_ep_pods = svc.get("endpointPodNames") or []
                matching_w: Optional[Dict[str, Any]] = None

                if svc_selector:
                    candidate = workloads_by_app.get(svc["selectorApp"])
                    if candidate and all(
                        (candidate.get("labels") or {}).get(k) == v for k, v in svc_selector.items()
                    ):
                        matching_w = candidate
                    else:
                        matching_w = next(
                            (
                                w
                                for w in workloads
                                if all((w.get("labels") or {}).get(k) == v for k, v in svc_selector.items())
                            ),
                            None,
                        )
                if matching_w is None:
                    matching_w = workloads_by_app.get(svc["selectorApp"])

                if matching_w:
                    svc["status"] = matching_w["status"]
                else:
                    matching_pods: List[Dict[str, Any]] = []
                    if svc_ep_pods:
                        matching_pods = [pods_by_name[pn] for pn in svc_ep_pods if pn in pods_by_name]
                    if not matching_pods and svc_selector:
                        candidate_pods = pods_by_app.get(svc["selectorApp"])
                        if candidate_pods:
                            matching_pods = [
                                p
                                for p in candidate_pods
                                if all((p.get("labels") or {}).get(k) == v for k, v in svc_selector.items())
                            ]
                        if not matching_pods:
                            matching_pods = [
                                p
                                for p in pods
                                if all((p.get("labels") or {}).get(k) == v for k, v in svc_selector.items())
                            ]
                    if matching_pods:
                        if any(p["status"] in ("CrashLoopBackOff", "Terminating") for p in matching_pods):
                            svc["status"] = "Degraded"
                        elif any(p["status"] in ("Pending", "Degraded") for p in matching_pods):
                            svc["status"] = "Pending"
                        else:
                            svc["status"] = "Healthy"

            services.sort(key=lambda x: x["name"])
            workloads.sort(key=lambda x: x["name"])
            pods.sort(key=lambda x: x["name"])
            ingresses.sort(key=lambda x: x["name"])
            configs.sort(key=lambda x: x["name"])

            quota_usage = build_namespace_quota_usage(
                pods=pods,
                workloads=workloads,
                services=services,
                configs=configs,
                cpu_capacity_millicores=self._cluster_cpu_cap,
                mem_capacity_mib=self._cluster_mem_cap,
                resource_quotas=list(ns_quotas_map.values()),
                pvc_objects=list(ns_pvcs_map.values()),
            )

            return {
                "name": namespace,
                "status": "Active",
                "ingresses": ingresses,
                "services": services,
                "workloads": workloads,
                "pods": pods,
                "configs": configs,
                "quotaUsage": quota_usage,
            }

    def get_cluster_state(self, namespace_filter: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            provider, region = infer_provider(self.context_name, self.server_url)

            nodes: List[Dict[str, Any]] = []
            for n_name, n in sorted(self.nodes.items()):
                labels = n.metadata.labels or {}
                role = (
                    "control-plane"
                    if (
                        "node-role.kubernetes.io/control-plane" in labels
                        or "node-role.kubernetes.io/master" in labels
                    )
                    else "worker"
                )
                instance_type = (
                    labels.get("node.kubernetes.io/instance-type")
                    or labels.get("beta.kubernetes.io/instance-type")
                    or "k8s-node"
                )
                zone = (
                    labels.get("topology.kubernetes.io/zone")
                    or labels.get("failure-domain.beta.kubernetes.io/zone")
                    or region
                )
                unschedulable = bool(n.spec and n.spec.unschedulable)
                ready_cond = any(
                    c.type == "Ready" and c.status == "True"
                    for c in (n.status.conditions if n.status and n.status.conditions else [])
                )
                status = "SchedulingDisabled" if (unschedulable or not ready_cond) else "Ready"
                cap = n.status.capacity if n.status and n.status.capacity else {}
                cpu_cap = parse_cpu_millicores(cap.get("cpu")) or 4000
                mem_cap = parse_memory_mib(cap.get("memory")) or 8192
                cpu_used, mem_used = self.node_metrics.get(n_name, (0, 0))
                kubelet_ver = (
                    n.status.node_info.kubelet_version if n.status and n.status.node_info else self.k8s_version
                )
                nodes.append(
                    {
                        "id": f"node-{n_name}",
                        "name": n_name,
                        "role": role,
                        "instanceType": instance_type,
                        "zone": zone,
                        "kubeletVersion": kubelet_ver,
                        "status": status,
                        "cpuCapacityMillicores": cpu_cap,
                        "cpuUsedMillicores": cpu_used,
                        "memCapacityMiB": mem_cap,
                        "memUsedMiB": mem_used,
                        "podCount": self._node_pod_counts.get(n_name, 0),
                    }
                )

            all_ns = self._get_sorted_namespaces_locked()
            pods_by_ns = self._by_ns["pods"]
            if not all_ns and pods_by_ns:
                all_ns = sorted(pods_by_ns.keys())

            namespace_pod_counts: Dict[str, int] = {
                ns_name: len(pods_by_ns.get(ns_name, ())) for ns_name in all_ns
            }
            for pod_ns, bucket in pods_by_ns.items():
                if pod_ns not in namespace_pod_counts:
                    namespace_pod_counts[pod_ns] = len(bucket)

            # Resolve the single target namespace to hydrate fully (avoid shipping 500 empty dicts).
            # Always honor namespace_filter while cluster-wide namespaces/pods are still syncing or 403-denied.
            selected_ns: Optional[str] = None
            if namespace_filter and (
                namespace_filter in self.namespaces
                or namespace_filter in pods_by_ns
                or not all_ns
                or not self.is_core_synced()
                or "pods" in self._cluster_wide_denied
            ):
                selected_ns = namespace_filter
            elif all_ns:
                non_sys_active = next(
                    (ns for ns in all_ns if not ns.startswith("kube-") and namespace_pod_counts.get(ns, 0) > 0),
                    None,
                )
                if non_sys_active:
                    selected_ns = non_sys_active
                elif "default" in self.namespaces:
                    selected_ns = "default"
                else:
                    selected_ns = all_ns[0]

            namespaces: Dict[str, Any] = {}
            if selected_ns:
                namespaces[selected_ns] = self.get_namespace_snapshot(selected_ns)

            synced = self.is_core_synced()
            sync_status = self._build_sync_status_locked()
            return {
                "id": self.cluster_id,
                "name": self.cluster_id,
                "contextName": self.context_name if self.context_name != "__incluster__" else "in-cluster",
                "provider": provider,
                "region": region,
                "k8sVersion": self.k8s_version,
                "apiServerEndpoint": self.server_url,
                "status": "Degraded" if self._degraded_pods else "Healthy",
                "nodes": nodes,
                "namespaces": namespaces,
                "namespaceNames": all_ns,
                "namespaceCount": len(all_ns),
                "namespacePodCounts": namespace_pod_counts,
                "syncing": self._started and not synced,
                "slow": sync_status["slow"],
                "lastError": sync_status["lastError"],
                "syncStatus": sync_status,
            }
