from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from kubernetes import client, config
from kubernetes.client.rest import ApiException

from k8s_mcp_backend.k8s_utils import (
    build_namespace_quota_usage,
    detect_log_level,
    extract_workload_refs,
    infer_provider,
    iso_now,
    match_pod_workload,
    parse_cpu_millicores,
    parse_memory_mib,
    sanitize_cluster_id,
)
from k8s_mcp_backend.k8s_watch_manager import (
    ClusterWatchCache,
    is_timeout_error,
    is_transient_k8s_error,
)


def parse_k8s_log_line(line: str, container_name: str, seq: int = 0) -> Optional[Dict[str, Any]]:
    cleaned = line.rstrip("\r\n")
    if not cleaned.strip():
        return None
    parts = cleaned.split(" ", 1)
    ts = iso_now()
    msg = cleaned
    if len(parts) == 2 and re.match(r"^\d{4}-\d{2}-\d{2}T", parts[0]):
        ts = parts[0]
        msg = parts[1]
    digest = hashlib.sha1(f"{seq}:{ts}:{container_name}:{msg}".encode("utf-8", errors="replace")).hexdigest()[:10]
    return {
        "id": f"k8s-log-{seq}-{digest}",
        "timestamp": ts,
        "level": detect_log_level(msg),
        "container": container_name or "app",
        "message": msg,
    }


class LiveKubernetesClientProvider:
    """Queries and mutates real Kubernetes clusters via shared Watch informer caches and official client APIs."""

    def __init__(self) -> None:
        self.contexts: Dict[str, str] = {}  # cluster_id -> kube context_name (or '__incluster__')
        self.context_servers: Dict[str, str] = {}
        self.kubeconfig_path: Optional[str] = None
        self.incluster: bool = False
        self.metrics_history: Dict[str, List[Dict[str, Any]]] = {}
        self._watch_lock = threading.RLock()
        self._watch_caches: Dict[str, ClusterWatchCache] = {}
        self._config_cache: Dict[str, Tuple[client.Configuration, float]] = {}
        self._config_locks: Dict[str, threading.Lock] = {}
        self._active_cluster_id: Optional[str] = None
        self._change_listener: Optional[Callable[[str, Optional[str]], None]] = None
        self.available: bool = self._discover_contexts()

    def _resolve_kubeconfig_path(self) -> Optional[str]:
        env_kc = os.environ.get("KUBECONFIG")
        if env_kc:
            first = env_kc.split(os.pathsep)[0]
            if os.path.isfile(first):
                return first

        local_candidates = [
            os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "k8s-config.yml")),
            os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "k8s-config.yaml")),
            os.path.expanduser("~/.kube/config"),
        ]
        for candidate in local_candidates:
            if os.path.isfile(candidate):
                return candidate
        return None

    def _discover_contexts(self) -> bool:
        self.contexts.clear()
        self.context_servers.clear()
        self.kubeconfig_path = None
        self.incluster = False

        # 1. Try kubeconfig (KUBECONFIG, k8s-config.yml, or ~/.kube/config)
        kc_path = self._resolve_kubeconfig_path()
        if kc_path:
            try:
                contexts, _active_ctx = config.list_kube_config_contexts(config_file=kc_path)
                if contexts:
                    self.kubeconfig_path = kc_path
                    for ctx in contexts:
                        ctx_name = ctx.get("name") or "default"
                        cid = sanitize_cluster_id(ctx_name)
                        if cid in self.contexts:
                            cid = f"{cid}-{len(self.contexts)}"
                        self.contexts[cid] = ctx_name
                        cluster_ref = (ctx.get("context") or {}).get("cluster") or ctx_name
                        self.context_servers[cid] = str(cluster_ref)
                    return True
            except Exception as err:
                print(f"[k8s-client] Failed to load kubeconfig {kc_path}: {err}")

        # 2. Try in-cluster ServiceAccount
        try:
            config.load_incluster_config()
            self.incluster = True
            self.contexts["in-cluster"] = "__incluster__"
            host = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
            port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
            self.context_servers["in-cluster"] = f"https://{host}:{port}"
            return True
        except Exception:
            pass

        return False

    def set_change_listener(self, cb: Optional[Callable[[str, Optional[str]], None]]) -> None:
        with self._watch_lock:
            self._change_listener = cb
            for cache in self._watch_caches.values():
                cache.set_change_listener(cb)

    def _get_or_create_watch_cache(self, cluster_id: str, start: bool = True) -> ClusterWatchCache:
        if cluster_id not in self.contexts:
            raise KeyError(f'Cluster "{cluster_id}" not found in kubeconfig.')
        with self._watch_lock:
            cache = self._watch_caches.get(cluster_id)
            if cache is None:
                ctx_name = self.contexts[cluster_id]
                cache = ClusterWatchCache(
                    cluster_id=cluster_id,
                    context_name=ctx_name,
                    server_hint=self.context_servers.get(cluster_id, ""),
                    api_client_factory=lambda cid=cluster_id: self._get_api_client(cid),
                    on_change=self._change_listener,
                )
                cache.set_active_cluster(cluster_id == self._active_cluster_id)
                self._watch_caches[cluster_id] = cache
            if start:
                cache.start()
            return cache

    def set_active_cluster(self, cluster_id: str) -> None:
        if cluster_id not in self.contexts:
            return
        with self._watch_lock:
            self._active_cluster_id = cluster_id
            for cid, cache in self._watch_caches.items():
                cache.set_active_cluster(cid == cluster_id)
        try:
            self._get_or_create_watch_cache(cluster_id, start=True)
        except Exception as err:
            print(f"[k8s-client] Failed activating watch cache for {cluster_id}: {err}")

    def retry_cluster_sync(self, cluster_id: str, namespace: Optional[str] = None) -> None:
        if cluster_id not in self.contexts:
            return
        with self._watch_lock:
            self._config_cache.pop(cluster_id, None)
        cache = self._get_or_create_watch_cache(cluster_id, start=True)
        cache.wake_retry(namespace=namespace)

    def start_watchers(self) -> None:
        if not self.available:
            return
        cids = list(self.contexts.keys())
        if not cids:
            return
        eager_all = os.environ.get("K8S_EAGER_ALL_CLUSTERS", "").lower() in ("1", "true", "yes")
        target_cids = cids if eager_all else [self._active_cluster_id if self._active_cluster_id in self.contexts else cids[0]]
        if not self._active_cluster_id or self._active_cluster_id not in self.contexts:
            self._active_cluster_id = target_cids[0]
        for cid in target_cids:
            try:
                cache = self._get_or_create_watch_cache(cid, start=True)
                cache.set_active_cluster(cid == self._active_cluster_id)
            except Exception as err:
                print(f"[k8s-client] Failed starting watch cache for {cid}: {err}")

    def stop_watchers(self) -> None:
        with self._watch_lock:
            for cache in self._watch_caches.values():
                try:
                    cache.stop()
                except Exception:
                    pass
            self._watch_caches.clear()

    def reload(self) -> bool:
        self.stop_watchers()
        with self._watch_lock:
            self._config_cache.clear()
        self._active_cluster_id = None
        self.available = self._discover_contexts()
        if self.available:
            self.start_watchers()
        return self.available

    def _get_api_client(self, cluster_id: str) -> client.ApiClient:
        if cluster_id not in self.contexts:
            raise KeyError(f'Cluster "{cluster_id}" not found in kubeconfig.')
        ctx_name = self.contexts[cluster_id]
        if self.incluster or ctx_name == "__incluster__":
            config.load_incluster_config()
            return client.ApiClient()

        with self._watch_lock:
            cfg_lock = self._config_locks.setdefault(cluster_id, threading.Lock())

        now = time.monotonic()
        with self._watch_lock:
            cached = self._config_cache.get(cluster_id)
        if cached and (now - cached[1]) < 300.0:
            return client.ApiClient(cached[0])

        with cfg_lock:
            with self._watch_lock:
                cached = self._config_cache.get(cluster_id)
            if cached and (time.monotonic() - cached[1]) < 300.0:
                return client.ApiClient(cached[0])
            # Build once per cluster (avoids 18x parallel kubeconfig parses & AKS kubelogin execs)
            temp_client = config.new_client_from_config(config_file=self.kubeconfig_path, context=ctx_name)
            cfg = temp_client.configuration
            cfg.connection_pool_maxsize = 24
            with self._watch_lock:
                self._config_cache[cluster_id] = (cfg, time.monotonic())
            return temp_client

    def _build_lazy_summary(self, cluster_id: str) -> Dict[str, Any]:
        ctx_name = self.contexts[cluster_id]
        server_hint = self.context_servers.get(cluster_id, "")
        provider, region = infer_provider(ctx_name, server_hint)
        return {
            "id": cluster_id,
            "name": cluster_id,
            "contextName": ctx_name if ctx_name != "__incluster__" else "in-cluster",
            "provider": provider,
            "region": region,
            "k8sVersion": "pending",
            "status": "Healthy",
            "namespaces": [],
            "namespaceCount": 0,
            "namespacePodCounts": {},
            "nodeCount": 0,
            "podCount": 0,
            "watcherState": "idle",
            "syncing": False,
        }

    def get_cluster_summaries(self) -> List[Dict[str, Any]]:
        cids = list(self.contexts.keys())
        if not cids:
            return []

        # Ensure at least the primary/active cluster is started lazily
        with self._watch_lock:
            has_started = any(c.is_started for c in self._watch_caches.values())
        if not has_started:
            self.start_watchers()

        started_caches: List[ClusterWatchCache] = []
        with self._watch_lock:
            for cid in cids:
                cache = self._watch_caches.get(cid)
                if cache and cache.is_started:
                    started_caches.append(cache)

        pending = [c for c in started_caches if not c.is_core_synced()]
        if pending:
            with ThreadPoolExecutor(max_workers=len(pending)) as pool:
                futures = [pool.submit(c.wait_initial_sync, 2.5) for c in pending]
                for f in futures:
                    try:
                        f.result()
                    except Exception:
                        pass

        summaries: List[Dict[str, Any]] = []
        for cid in cids:
            with self._watch_lock:
                cache = self._watch_caches.get(cid)
            if cache and cache.is_started:
                summaries.append(cache.get_summary())
            else:
                summaries.append(self._build_lazy_summary(cid))
        return summaries

    def get_cluster_namespaces(
        self,
        cluster_id: str,
        query: str = "",
        offset: int = 0,
        limit: int = 100,
        hide_empty: bool = False,
    ) -> Optional[Dict[str, Any]]:
        if cluster_id not in self.contexts:
            return None
        cache = self._get_or_create_watch_cache(cluster_id, start=True)
        cache.wait_initial_sync(timeout=2.5)
        return cache.get_namespaces_page(
            query=query,
            offset=offset,
            limit=limit,
            hide_empty=hide_empty,
        )

    def _fetch_pod_metrics_map(self, custom_api: client.CustomObjectsApi, namespace: str) -> Dict[str, Tuple[int, int]]:
        metrics_map: Dict[str, Tuple[int, int]] = {}
        try:
            res = custom_api.list_namespaced_custom_object(
                group="metrics.k8s.io",
                version="v1beta1",
                namespace=namespace,
                plural="pods",
            )
            for item in res.get("items", []):
                pod_name = item.get("metadata", {}).get("name")
                if not pod_name:
                    continue
                cpu_total = 0
                mem_total = 0
                for c in item.get("containers", []):
                    usage = c.get("usage", {})
                    cpu_total += parse_cpu_millicores(usage.get("cpu"))
                    mem_total += parse_memory_mib(usage.get("memory"))
                metrics_map[pod_name] = (cpu_total, mem_total)
        except ApiException:
            # metrics-server may not be installed on the cluster
            pass
        except Exception:
            pass
        return metrics_map

    def _fetch_node_metrics_map(self, custom_api: client.CustomObjectsApi) -> Dict[str, Tuple[int, int]]:
        metrics_map: Dict[str, Tuple[int, int]] = {}
        try:
            res = custom_api.list_cluster_custom_object(
                group="metrics.k8s.io",
                version="v1beta1",
                plural="nodes",
            )
            for item in res.get("items", []):
                node_name = item.get("metadata", {}).get("name")
                usage = item.get("usage", {})
                if node_name:
                    metrics_map[node_name] = (
                        parse_cpu_millicores(usage.get("cpu")),
                        parse_memory_mib(usage.get("memory")),
                    )
        except Exception:
            pass
        return metrics_map

    def get_namespace_snapshot(self, cluster_id: str, namespace: str) -> Optional[Dict[str, Any]]:
        if cluster_id not in self.contexts:
            return None
        cache = self._get_or_create_watch_cache(cluster_id, start=True)
        if cache.needs_namespace_hydration(namespace):
            cache.ensure_namespace_hydrated(namespace, wait_timeout=1.5)
        cache.wait_initial_sync(timeout=1.5)
        return cache.get_namespace_snapshot(namespace)

    def get_cluster_state(self, cluster_id: str, namespace_filter: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if cluster_id not in self.contexts:
            return None
        self.set_active_cluster(cluster_id)
        cache = self._get_or_create_watch_cache(cluster_id, start=True)
        # Kick off fast single-namespace hydration immediately in parallel with cluster-wide sync
        # when cluster-wide pods are still paginating or returned 403 Forbidden.
        if namespace_filter and cache.needs_namespace_hydration(namespace_filter):
            cache.ensure_namespace_hydrated(namespace_filter, wait_timeout=0.0)
        # Wait briefly so healthy clusters render immediately while slow clusters return partial
        # state + syncStatus quickly instead of freezing the UI.
        cache.wait_initial_sync(timeout=2.0)
        if namespace_filter and cache.needs_namespace_hydration(namespace_filter):
            with cache._lock:
                has_ns_pods = bool(cache._by_ns["pods"].get(namespace_filter))
            if not has_ns_pods:
                cache.ensure_namespace_hydrated(namespace_filter, wait_timeout=1.5)
        return cache.get_cluster_state(namespace_filter=namespace_filter)

    def get_pod_by_id(self, cluster_id: str, namespace: str, pod_name_or_id: str) -> Optional[Dict[str, Any]]:
        snap = self.get_namespace_snapshot(cluster_id, namespace)
        if not snap:
            return None
        return next((p for p in snap["pods"] if p["id"] == pod_name_or_id or p["name"] == pod_name_or_id), None)

    def get_pod_logs(self, cluster_id: str, namespace: str, pod_name: str, container: Optional[str] = None, tail_lines: int = 80) -> List[Dict[str, Any]]:
        api_client = self._get_api_client(cluster_id)
        core_v1 = client.CoreV1Api(api_client)
        try:
            target_container = container or self._resolve_pod_container(cluster_id, namespace, pod_name, core_v1)
            raw_logs = core_v1.read_namespaced_pod_log(
                name=pod_name,
                namespace=namespace,
                container=target_container,
                tail_lines=tail_lines,
                timestamps=True,
                _request_timeout=(10, 25),
            )
            entries: List[Dict[str, Any]] = []
            for idx, line in enumerate(raw_logs.splitlines()):
                parsed = parse_k8s_log_line(line, target_container or "app", idx)
                if parsed:
                    entries.append(parsed)
            return entries
        except ApiException as e:
            return [
                {
                    "id": "k8s-log-err",
                    "timestamp": iso_now(),
                    "level": "WARN",
                    "container": container or "kubelet",
                    "message": f"Kubernetes log stream unavailable ({e.status}): {e.reason}",
                }
            ]
        except Exception as e:
            msg = (
                "Pod log request timed out — cluster is responding slowly. Retry shortly."
                if is_timeout_error(e)
                else (
                    "Temporary connection error while reading pod logs. Retry shortly."
                    if is_transient_k8s_error(e)
                    else f"Unable to read pod logs: {e}"
                )
            )
            return [
                {
                    "id": "k8s-log-timeout",
                    "timestamp": iso_now(),
                    "level": "WARN",
                    "container": container or "kubelet",
                    "message": msg,
                }
            ]

    def _resolve_pod_container(
        self,
        cluster_id: str,
        namespace: str,
        pod_name: str,
        core_v1: Optional[client.CoreV1Api] = None,
    ) -> Optional[str]:
        with self._watch_lock:
            cache = self._watch_caches.get(cluster_id)
        if cache is not None:
            with cache._lock:
                pod_obj = cache.pods.get((namespace, pod_name))
                if pod_obj and pod_obj.spec and pod_obj.spec.containers:
                    return pod_obj.spec.containers[0].name
        if core_v1 is None:
            core_v1 = client.CoreV1Api(self._get_api_client(cluster_id))
        pod_obj = core_v1.read_namespaced_pod(name=pod_name, namespace=namespace, _request_timeout=(8, 20))
        if pod_obj and pod_obj.spec and pod_obj.spec.containers:
            return pod_obj.spec.containers[0].name
        return None

    def open_pod_log_stream(
        self,
        cluster_id: str,
        namespace: str,
        pod_name: str,
        container: Optional[str] = None,
        tail_lines: int = 80,
    ) -> Tuple[Any, str]:
        api_client = self._get_api_client(cluster_id)
        core_v1 = client.CoreV1Api(api_client)
        target_container = container or self._resolve_pod_container(cluster_id, namespace, pod_name, core_v1)
        resp = core_v1.read_namespaced_pod_log(
            name=pod_name,
            namespace=namespace,
            container=target_container,
            tail_lines=tail_lines,
            timestamps=True,
            follow=True,
            _preload_content=False,
            _request_timeout=(10, 75),
        )
        return resp, (target_container or "app")

    def scale_workload(self, cluster_id: str, namespace: str, workload_name: str, replicas: int) -> Dict[str, Any]:
        api_client = self._get_api_client(cluster_id)
        apps_v1 = client.AppsV1Api(api_client)
        target_replicas = max(0, min(50, int(round(replicas))))
        body = {"spec": {"replicas": target_replicas}}
        try:
            dep = apps_v1.patch_namespaced_deployment_scale(
                name=workload_name,
                namespace=namespace,
                body=body,
            )
            return {
                "ok": True,
                "workload": workload_name,
                "kind": "Deployment",
                "desiredReplicas": dep.spec.replicas,
                "readyReplicas": dep.status.replicas if dep.status else 0,
            }
        except ApiException as dep_err:
            if dep_err.status != 404:
                return {"ok": False, "error": f"Deployment scale failed: {dep_err.reason}"}
            try:
                sts = apps_v1.patch_namespaced_stateful_set_scale(
                    name=workload_name,
                    namespace=namespace,
                    body=body,
                )
                return {
                    "ok": True,
                    "workload": workload_name,
                    "kind": "StatefulSet",
                    "desiredReplicas": sts.spec.replicas,
                    "readyReplicas": sts.status.replicas if sts.status else 0,
                }
            except ApiException as sts_err:
                return {"ok": False, "error": f"Workload {workload_name} scale failed: {sts_err.reason}"}

    def restart_pod(self, cluster_id: str, namespace: str, pod_name: str, reason: Optional[str] = None) -> Dict[str, Any]:
        api_client = self._get_api_client(cluster_id)
        core_v1 = client.CoreV1Api(api_client)
        try:
            core_v1.delete_namespaced_pod(name=pod_name, namespace=namespace)
            return {
                "ok": True,
                "podName": pod_name,
                "action": "deleted_for_controller_restart",
                "reason": reason or "operator request",
            }
        except ApiException as e:
            return {"ok": False, "error": f"Failed to restart pod {pod_name}: {e.reason}"}

    def delete_pod(self, cluster_id: str, namespace: str, pod_name: str, force_replace: bool = True) -> Dict[str, Any]:
        api_client = self._get_api_client(cluster_id)
        core_v1 = client.CoreV1Api(api_client)
        try:
            kwargs: Dict[str, Any] = {"name": pod_name, "namespace": namespace}
            if not force_replace:
                kwargs["grace_period_seconds"] = 30
            core_v1.delete_namespaced_pod(**kwargs)
            return {
                "ok": True,
                "deletedPod": pod_name,
            }
        except ApiException as e:
            return {"ok": False, "error": f"Failed to delete pod {pod_name}: {e.reason}"}

    def update_workload_image(self, cluster_id: str, namespace: str, workload_name: str, new_image: str) -> Dict[str, Any]:
        api_client = self._get_api_client(cluster_id)
        apps_v1 = client.AppsV1Api(api_client)
        try:
            dep = apps_v1.read_namespaced_deployment(name=workload_name, namespace=namespace)
            containers = dep.spec.template.spec.containers if dep.spec and dep.spec.template and dep.spec.template.spec else []
            if not containers:
                return {"ok": False, "error": f"No containers found in Deployment {workload_name}"}
            prev_image = containers[0].image
            patch_body = {
                "spec": {
                    "template": {
                        "spec": {
                            "containers": [{"name": containers[0].name, "image": new_image}]
                        }
                    }
                }
            }
            apps_v1.patch_namespaced_deployment(name=workload_name, namespace=namespace, body=patch_body)
            return {"ok": True, "workload": workload_name, "previousImage": prev_image, "newImage": new_image}
        except ApiException as dep_err:
            if dep_err.status != 404:
                return {"ok": False, "error": f"Image update failed: {dep_err.reason}"}
            try:
                sts = apps_v1.read_namespaced_stateful_set(name=workload_name, namespace=namespace)
                containers = sts.spec.template.spec.containers if sts.spec and sts.spec.template and sts.spec.template.spec else []
                if not containers:
                    return {"ok": False, "error": f"No containers found in StatefulSet {workload_name}"}
                prev_image = containers[0].image
                patch_body = {
                    "spec": {
                        "template": {
                            "spec": {
                                "containers": [{"name": containers[0].name, "image": new_image}]
                            }
                        }
                    }
                }
                apps_v1.patch_namespaced_stateful_set(name=workload_name, namespace=namespace, body=patch_body)
                return {"ok": True, "workload": workload_name, "previousImage": prev_image, "newImage": new_image}
            except ApiException as sts_err:
                return {"ok": False, "error": f"Workload {workload_name} image update failed: {sts_err.reason}"}

    @staticmethod
    def _extract_workload_refs(containers: List[Any], volumes: List[Any]) -> Tuple[List[str], List[str], List[str]]:
        return extract_workload_refs(containers, volumes)

    @staticmethod
    def _match_pod_workload(pod: Any, workloads: List[Dict[str, Any]], app_label: str) -> str:
        return match_pod_workload(pod, workloads, app_label)
