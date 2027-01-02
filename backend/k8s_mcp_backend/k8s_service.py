from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional, Tuple

from k8s_mcp_backend.fallback_store import FallbackClusterStore
from k8s_mcp_backend.k8s_client import LiveKubernetesClientProvider


class K8sService:
    """Unified Kubernetes service backed by shared Watch informer caches and official client APIs,
    with automatic fallback when no kubeconfig or in-cluster ServiceAccount is present."""

    def __init__(self) -> None:
        self.live_provider = LiveKubernetesClientProvider()
        self.fallback_store = FallbackClusterStore()
        force_fallback = os.environ.get("K8S_MODE", "").lower() == "fallback"
        self.use_live = (not force_fallback) and self.live_provider.available
        self._change_listener: Optional[Callable[[str, Optional[str]], None]] = None

    @property
    def mode(self) -> str:
        return "kubernetes-client" if self.use_live else "fallback"

    def set_change_listener(self, cb: Optional[Callable[[str, Optional[str]], None]]) -> None:
        self._change_listener = cb
        self.live_provider.set_change_listener(cb)

    def _emit_change(self, cluster_id: str, namespace: Optional[str]) -> None:
        cb = self._change_listener
        if cb:
            try:
                cb(cluster_id, namespace)
            except Exception:
                pass

    def start_watchers(self) -> None:
        if self.use_live:
            self.live_provider.start_watchers()

    def stop_watchers(self) -> None:
        self.live_provider.stop_watchers()

    def reload_kubeconfig(self) -> str:
        self.live_provider.stop_watchers()
        force_fallback = os.environ.get("K8S_MODE", "").lower() == "fallback"
        if not force_fallback and self.live_provider.reload():
            self.use_live = True
            self.live_provider.set_change_listener(self._change_listener)
            self.live_provider.start_watchers()
        else:
            self.use_live = False
        self._emit_change("__all__", None)
        return self.mode

    def tick(self) -> None:
        if not self.use_live:
            self.fallback_store.tick()
            for cid in self.fallback_store.get_cluster_ids():
                self._emit_change(cid, "__metrics__")

    def set_active_cluster(self, cluster_id: str) -> None:
        if self.use_live:
            self.live_provider.set_active_cluster(cluster_id)

    def retry_cluster_sync(self, cluster_id: str, namespace: Optional[str] = None) -> None:
        if self.use_live:
            self.live_provider.retry_cluster_sync(cluster_id, namespace=namespace)

    def get_cluster_summaries(self) -> List[Dict[str, Any]]:
        if self.use_live:
            return self.live_provider.get_cluster_summaries()
        return self.fallback_store.get_cluster_summaries()

    def get_cluster_namespaces(
        self,
        cluster_id: str,
        query: str = "",
        offset: int = 0,
        limit: int = 100,
        hide_empty: bool = False,
    ) -> Optional[Dict[str, Any]]:
        if self.use_live:
            return self.live_provider.get_cluster_namespaces(
                cluster_id,
                query=query,
                offset=offset,
                limit=limit,
                hide_empty=hide_empty,
            )
        state = self.fallback_store.get_cluster_state(cluster_id)
        if not state:
            return None
        all_ns = sorted(state.get("namespaces", {}).keys())
        pod_counts = {
            ns: len(state["namespaces"][ns].get("pods", []))
            for ns in all_ns
        }
        q = query.strip().lower()
        filtered = [
            (ns, pod_counts[ns])
            for ns in all_ns
            if (not hide_empty or pod_counts[ns] > 0) and (not q or q in ns.lower())
        ]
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

    def get_cluster_state(self, cluster_id: str, namespace_filter: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if self.use_live:
            return self.live_provider.get_cluster_state(cluster_id, namespace_filter=namespace_filter)
        return self.fallback_store.get_cluster_state(cluster_id)

    def get_namespace_snapshot(self, cluster_id: str, namespace: str) -> Optional[Dict[str, Any]]:
        if self.use_live:
            return self.live_provider.get_namespace_snapshot(cluster_id, namespace)
        return self.fallback_store.get_namespace_snapshot(cluster_id, namespace)

    def get_pod_by_id(self, cluster_id: str, namespace: str, pod_name_or_id: str) -> Optional[Dict[str, Any]]:
        if self.use_live:
            return self.live_provider.get_pod_by_id(cluster_id, namespace, pod_name_or_id)
        return self.fallback_store.get_pod_by_id(cluster_id, namespace, pod_name_or_id)

    def get_pod_logs(
        self, cluster_id: str, namespace: str, pod_id_or_name: str, tail_lines: int = 80
    ) -> List[Dict[str, Any]]:
        if self.use_live:
            return self.live_provider.get_pod_logs(cluster_id, namespace, pod_id_or_name, tail_lines=tail_lines)
        return self.fallback_store.get_pod_logs(pod_id_or_name)

    def open_pod_log_stream(
        self,
        cluster_id: str,
        namespace: str,
        pod_name: str,
        tail_lines: int = 80,
    ) -> Optional[Tuple[Any, str]]:
        if self.use_live:
            return self.live_provider.open_pod_log_stream(
                cluster_id, namespace, pod_name, tail_lines=tail_lines
            )
        return None

    def scale_workload(self, cluster_id: str, namespace: str, workload_name: str, replicas: int) -> Dict[str, Any]:
        if self.use_live:
            return self.live_provider.scale_workload(cluster_id, namespace, workload_name, replicas)
        res = self.fallback_store.scale_workload(cluster_id, namespace, workload_name, replicas)
        if res.get("ok"):
            self._emit_change(cluster_id, namespace)
        return res

    def restart_pod(self, cluster_id: str, namespace: str, pod_name: str, reason: Optional[str] = None) -> Dict[str, Any]:
        if self.use_live:
            return self.live_provider.restart_pod(cluster_id, namespace, pod_name, reason=reason)
        res = self.fallback_store.restart_pod(cluster_id, namespace, pod_name, reason=reason)
        if res.get("ok"):
            self._emit_change(cluster_id, namespace)
        return res

    def delete_pod(self, cluster_id: str, namespace: str, pod_name: str, force_replace: bool = True) -> Dict[str, Any]:
        if self.use_live:
            return self.live_provider.delete_pod(cluster_id, namespace, pod_name, force_replace=force_replace)
        res = self.fallback_store.delete_pod(cluster_id, namespace, pod_name, force_replace=force_replace)
        if res.get("ok"):
            self._emit_change(cluster_id, namespace)
        return res

    def update_workload_image(self, cluster_id: str, namespace: str, workload_name: str, new_image: str) -> Dict[str, Any]:
        if self.use_live:
            return self.live_provider.update_workload_image(cluster_id, namespace, workload_name, new_image)
        res = self.fallback_store.update_workload_image(cluster_id, namespace, workload_name, new_image)
        if res.get("ok"):
            self._emit_change(cluster_id, namespace)
        return res


k8s_service = K8sService()
