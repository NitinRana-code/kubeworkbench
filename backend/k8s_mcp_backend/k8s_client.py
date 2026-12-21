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
from k8s_mcp_backend.k8s_watch_manager import ClusterWatchCache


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

    def _get_or_create_watch_cache(self, cluster_id: str) -> ClusterWatchCache:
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
                self._watch_caches[cluster_id] = cache
            cache.start()
            return cache

    def start_watchers(self) -> None:
        if not self.available:
            return
        for cid in list(self.contexts.keys()):
            try:
                self._get_or_create_watch_cache(cid)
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
        return config.new_client_from_config(config_file=self.kubeconfig_path, context=ctx_name)

    def get_cluster_summaries(self) -> List[Dict[str, Any]]:
        cids = list(self.contexts.keys())
        if not cids:
            return []
        caches = [self._get_or_create_watch_cache(cid) for cid in cids]
        pending = [c for c in caches if not c.is_core_synced()]
        if pending:
            with ThreadPoolExecutor(max_workers=len(pending)) as pool:
                futures = [pool.submit(c.wait_initial_sync, 6.0) for c in pending]
                for f in futures:
                    try:
                        f.result()
                    except Exception:
                        pass
        return [c.get_summary() for c in caches]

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
        cache = self._get_or_create_watch_cache(cluster_id)
        if cache.wait_initial_sync(timeout=6.0):
            return cache.get_namespace_snapshot(namespace)

        api_client = self._get_api_client(cluster_id)
        core_v1 = client.CoreV1Api(api_client)
        apps_v1 = client.AppsV1Api(api_client)
        net_v1 = client.NetworkingV1Api(api_client)
        custom_api = client.CustomObjectsApi(api_client)

        def _safe_list_ingresses() -> List[Any]:
            try:
                return net_v1.list_namespaced_ingress(namespace, _request_timeout=8).items
            except ApiException:
                return []

        def _safe_list_endpoints() -> List[Any]:
            try:
                return core_v1.list_namespaced_endpoints(namespace, _request_timeout=8).items
            except ApiException:
                return []

        def _safe_list_resource_quotas() -> List[Any]:
            try:
                return core_v1.list_namespaced_resource_quota(namespace, _request_timeout=8).items
            except ApiException:
                return []

        def _safe_list_nodes() -> List[Any]:
            try:
                return core_v1.list_node(_request_timeout=8).items
            except ApiException:
                return []

        with ThreadPoolExecutor(max_workers=12) as pool:
            f_pod_metrics = pool.submit(self._fetch_pod_metrics_map, custom_api, namespace)
            f_ing = pool.submit(_safe_list_ingresses)
            f_ep = pool.submit(_safe_list_endpoints)
            f_rq = pool.submit(_safe_list_resource_quotas)
            f_nodes = pool.submit(_safe_list_nodes)
            f_svc = pool.submit(core_v1.list_namespaced_service, namespace, _request_timeout=8)
            f_dep = pool.submit(apps_v1.list_namespaced_deployment, namespace, _request_timeout=8)
            f_sts = pool.submit(apps_v1.list_namespaced_stateful_set, namespace, _request_timeout=8)
            f_pod = pool.submit(core_v1.list_namespaced_pod, namespace, _request_timeout=8)
            f_cm = pool.submit(core_v1.list_namespaced_config_map, namespace, _request_timeout=8)
            f_sec = pool.submit(core_v1.list_namespaced_secret, namespace, _request_timeout=8)
            f_pvc = pool.submit(core_v1.list_namespaced_persistent_volume_claim, namespace, _request_timeout=8)

            pod_metrics_map = f_pod_metrics.result()
            raw_ingresses = f_ing.result()
            raw_endpoints = f_ep.result()
            raw_quotas = f_rq.result()
            raw_cluster_nodes = f_nodes.result()
            raw_services = f_svc.result().items
            raw_deployments = f_dep.result().items
            raw_statefulsets = f_sts.result().items
            raw_pods = f_pod.result().items
            raw_configmaps = f_cm.result().items
            raw_secrets = f_sec.result().items
            raw_pvcs = f_pvc.result().items

        endpoints_by_svc: Dict[str, List[str]] = {}
        for ep in raw_endpoints:
            ep_name = ep.metadata.name if ep.metadata else None
            if not ep_name:
                continue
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
        for ing in raw_ingresses:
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
                    "id": f"ing-{ing.metadata.name}",
                    "name": ing.metadata.name,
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
        for svc in raw_services:
            spec = svc.spec
            selector = dict(spec.selector or {}) if spec else {}
            selector_app = (
                selector.get("app")
                or selector.get("app.kubernetes.io/name")
                or selector.get("k8s-app")
                or selector.get("run")
                or (next(iter(selector.values())) if selector else svc.metadata.name)
            )
            ports = []
            if spec and spec.ports:
                for sp in spec.ports:
                    ports.append(f"{sp.port}/{sp.protocol or 'TCP'} -> {sp.target_port}")
            svc_type = (spec.type if spec and spec.type in ("ClusterIP", "LoadBalancer", "NodePort") else "ClusterIP")
            services.append(
                {
                    "id": f"svc-{svc.metadata.name}",
                    "name": svc.metadata.name,
                    "namespace": namespace,
                    "type": svc_type,
                    "clusterIp": (spec.cluster_ip if spec and spec.cluster_ip else "None"),
                    "ports": ports or ["80/TCP"],
                    "selectorApp": selector_app,
                    "selector": selector,
                    "endpointPodNames": endpoints_by_svc.get(svc.metadata.name, []),
                    "status": "Healthy",
                }
            )

        # Workloads (Deployments + StatefulSets)
        workloads: List[Dict[str, Any]] = []
        for dep in raw_deployments:
            name = dep.metadata.name
            labels = dict((dep.spec.template.metadata.labels if dep.spec and dep.spec.template and dep.spec.template.metadata else None) or {})
            app_label = (
                labels.get("app")
                or labels.get("app.kubernetes.io/name")
                or labels.get("k8s-app")
                or labels.get("run")
                or name
            )
            containers = dep.spec.template.spec.containers if dep.spec and dep.spec.template and dep.spec.template.spec else []
            volumes = (dep.spec.template.spec.volumes if dep.spec and dep.spec.template and dep.spec.template.spec else None) or []
            cfg_refs, sec_refs, pvc_refs = self._extract_workload_refs(containers, volumes)
            desired = dep.spec.replicas if dep.spec and dep.spec.replicas is not None else 1
            ready = dep.status.ready_replicas if dep.status and dep.status.ready_replicas is not None else 0
            status = "Healthy" if ready >= desired and desired > 0 else ("Pending" if ready == 0 and desired > 0 else "Degraded")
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
                    "strategy": (dep.spec.strategy.type if dep.spec and dep.spec.strategy and dep.spec.strategy.type else "RollingUpdate"),
                    "configRefs": cfg_refs,
                    "secretRefs": sec_refs,
                    "pvcRefs": pvc_refs,
                    "status": status,
                }
            )

        for sts in raw_statefulsets:
            name = sts.metadata.name
            labels = dict((sts.spec.template.metadata.labels if sts.spec and sts.spec.template and sts.spec.template.metadata else None) or {})
            app_label = (
                labels.get("app")
                or labels.get("app.kubernetes.io/name")
                or labels.get("k8s-app")
                or labels.get("run")
                or name
            )
            containers = sts.spec.template.spec.containers if sts.spec and sts.spec.template and sts.spec.template.spec else []
            volumes = (sts.spec.template.spec.volumes if sts.spec and sts.spec.template and sts.spec.template.spec else None) or []
            cfg_refs, sec_refs, pvc_refs = self._extract_workload_refs(containers, volumes)
            if sts.spec and sts.spec.volume_claim_templates:
                for vct in sts.spec.volume_claim_templates:
                    if vct.metadata and vct.metadata.name and vct.metadata.name not in pvc_refs:
                        pvc_refs.append(vct.metadata.name)
            desired = sts.spec.replicas if sts.spec and sts.spec.replicas is not None else 1
            ready = sts.status.ready_replicas if sts.status and sts.status.ready_replicas is not None else 0
            status = "Healthy" if ready >= desired and desired > 0 else ("Pending" if ready == 0 and desired > 0 else "Degraded")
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
                    "status": status,
                }
            )

        # Pods
        pods: List[Dict[str, Any]] = []
        now_dt = datetime.now(timezone.utc)
        for p in raw_pods:
            pod_name = p.metadata.name
            labels = dict(p.metadata.labels or {})
            app_label = (
                labels.get("app")
                or labels.get("app.kubernetes.io/name")
                or labels.get("k8s-app")
                or labels.get("run")
                or pod_name
            )
            workload_id = self._match_pod_workload(p, workloads, app_label)

            # Status detection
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

            containers = [c.name for c in (p.spec.containers if p.spec and p.spec.containers else [])]
            cpu_req = 0
            cpu_lim = 0
            mem_req = 0
            mem_lim = 0
            if p.spec and p.spec.containers:
                for c in p.spec.containers:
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

            live_cpu, live_mem = pod_metrics_map.get(pod_name, (cpu_req if pod_status == "Running" else 0, mem_req if pod_status == "Running" else 0))

            created = p.metadata.creation_timestamp
            age_seconds = max(1, int((now_dt - created).total_seconds())) if created else 1

            history_key = f"{cluster_id}:{namespace}:{pod_name}"
            hist = self.metrics_history.setdefault(history_key, [])
            hist.append(
                {
                    "timestamp": iso_now(),
                    "cpuMillicores": live_cpu,
                    "memMiB": live_mem,
                    "networkRxKBps": 0,
                    "networkTxKBps": 0,
                }
            )
            if len(hist) > 36:
                del hist[:-36]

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
                    "metricsHistory": list(hist),
                    **({"lastEvent": last_event} if last_event else {}),
                }
            )

        # ConfigMaps, Secrets, PVCs
        configs: List[Dict[str, Any]] = []
        for cm in raw_configmaps:
            if cm.metadata.name == "kube-root-ca.crt":
                continue
            keys = list((cm.data or {}).keys())
            configs.append(
                {
                    "id": f"cm-{cm.metadata.name}",
                    "name": cm.metadata.name,
                    "kind": "ConfigMap",
                    "namespace": namespace,
                    "summary": f"{len(keys)} keys",
                    "status": "Healthy",
                }
            )
        for sec in raw_secrets:
            if sec.type == "kubernetes.io/service-account-token":
                continue
            configs.append(
                {
                    "id": f"sec-{sec.metadata.name}",
                    "name": sec.metadata.name,
                    "kind": "Secret",
                    "namespace": namespace,
                    "summary": sec.type or "Opaque",
                    "status": "Healthy",
                }
            )
        for pvc in raw_pvcs:
            storage = (
                pvc.spec.resources.requests.get("storage")
                if pvc.spec and pvc.spec.resources and pvc.spec.resources.requests
                else "PVC"
            )
            phase = pvc.status.phase if pvc.status else "Bound"
            configs.append(
                {
                    "id": f"pvc-{pvc.metadata.name}",
                    "name": pvc.metadata.name,
                    "kind": "PVC",
                    "namespace": namespace,
                    "summary": f"{storage} ({phase})",
                    "status": "Healthy" if phase == "Bound" else "Pending",
                }
            )

        # Update service status from matching workload or pods
        for svc in services:
            svc_selector = svc.get("selector") or {}
            svc_ep_pods = set(svc.get("endpointPodNames") or [])
            matching_w = next(
                (
                    w
                    for w in workloads
                    if (
                        (svc_selector and all((w.get("labels") or {}).get(k) == v for k, v in svc_selector.items()))
                        or w["appLabel"] == svc["selectorApp"]
                    )
                ),
                None,
            )
            if matching_w:
                svc["status"] = matching_w["status"]
            else:
                matching_pods = [
                    p
                    for p in pods
                    if (
                        p["name"] in svc_ep_pods
                        or (svc_selector and all((p.get("labels") or {}).get(k) == v for k, v in svc_selector.items()))
                    )
                ]
                if matching_pods:
                    if any(p["status"] in ("CrashLoopBackOff", "Terminating") for p in matching_pods):
                        svc["status"] = "Degraded"
                    elif any(p["status"] in ("Pending", "Degraded") for p in matching_pods):
                        svc["status"] = "Pending"
                    else:
                        svc["status"] = "Healthy"

        cpu_cap_total = 0
        mem_cap_total = 0
        for n in raw_cluster_nodes:
            cap = n.status.capacity if getattr(n, "status", None) and getattr(n.status, "capacity", None) else {}
            cpu_cap_total += parse_cpu_millicores(cap.get("cpu")) or 4000
            mem_cap_total += parse_memory_mib(cap.get("memory")) or 8192

        quota_usage = build_namespace_quota_usage(
            pods=pods,
            workloads=workloads,
            services=services,
            configs=configs,
            cpu_capacity_millicores=cpu_cap_total,
            mem_capacity_mib=mem_cap_total,
            resource_quotas=raw_quotas,
            pvc_objects=raw_pvcs,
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

    def get_cluster_state(self, cluster_id: str, namespace_filter: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if cluster_id not in self.contexts:
            return None
        cache = self._get_or_create_watch_cache(cluster_id)
        if cache.wait_initial_sync(timeout=6.0):
            return cache.get_cluster_state(namespace_filter=namespace_filter)

        api_client = self._get_api_client(cluster_id)
        core_v1 = client.CoreV1Api(api_client)
        version_api = client.VersionApi(api_client)
        custom_api = client.CustomObjectsApi(api_client)

        ctx_name = self.contexts[cluster_id]
        server_url = api_client.configuration.host or self.context_servers.get(cluster_id, "")
        provider, region = infer_provider(ctx_name, server_url)
        def _safe_version() -> str:
            try:
                return version_api.get_code(_request_timeout=8).git_version
            except Exception:
                return "v1.x"

        with ThreadPoolExecutor(max_workers=5) as pool:
            f_ver = pool.submit(_safe_version)
            f_nmetrics = pool.submit(self._fetch_node_metrics_map, custom_api)
            f_nodes = pool.submit(core_v1.list_node, _request_timeout=8)
            f_all_pods = pool.submit(core_v1.list_pod_for_all_namespaces, _request_timeout=8)
            f_ns = pool.submit(core_v1.list_namespace, _request_timeout=8)

            k8s_version = f_ver.result()
            node_metrics = f_nmetrics.result()
            raw_nodes = f_nodes.result().items
            all_pods = f_all_pods.result().items
            ns_items = [ns.metadata.name for ns in f_ns.result().items if ns.metadata and ns.metadata.name]

        nodes: List[Dict[str, Any]] = []
        node_pod_counts: Dict[str, int] = {}
        for p in all_pods:
            if p.spec and p.spec.node_name:
                node_pod_counts[p.spec.node_name] = node_pod_counts.get(p.spec.node_name, 0) + 1

        for n in raw_nodes:
            n_name = n.metadata.name
            labels = n.metadata.labels or {}
            role = "control-plane" if (
                "node-role.kubernetes.io/control-plane" in labels
                or "node-role.kubernetes.io/master" in labels
            ) else "worker"
            instance_type = labels.get("node.kubernetes.io/instance-type") or labels.get("beta.kubernetes.io/instance-type") or "k8s-node"
            zone = labels.get("topology.kubernetes.io/zone") or labels.get("failure-domain.beta.kubernetes.io/zone") or region
            unschedulable = bool(n.spec and n.spec.unschedulable)
            ready_cond = any(
                c.type == "Ready" and c.status == "True"
                for c in (n.status.conditions if n.status and n.status.conditions else [])
            )
            status = "SchedulingDisabled" if (unschedulable or not ready_cond) else "Ready"
            cap = n.status.capacity if n.status and n.status.capacity else {}
            cpu_cap = parse_cpu_millicores(cap.get("cpu")) or 4000
            mem_cap = parse_memory_mib(cap.get("memory")) or 8192
            cpu_used, mem_used = node_metrics.get(n_name, (0, 0))
            kubelet_ver = n.status.node_info.kubelet_version if n.status and n.status.node_info else k8s_version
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
                    "podCount": node_pod_counts.get(n_name, 0),
                }
            )

        ns_names = sorted(ns_items)[:12]
        if namespace_filter and namespace_filter in ns_items and namespace_filter not in ns_names:
            ns_names.insert(0, namespace_filter)

        namespaces: Dict[str, Any] = {}
        degraded = False
        target_ns_list = [namespace_filter] if (namespace_filter and namespace_filter in ns_items) else ns_names[:4]
        for ns_name in ns_names:
            if ns_name in target_ns_list:
                snap = self.get_namespace_snapshot(cluster_id, ns_name)
                if snap:
                    namespaces[ns_name] = snap
                    if any(p["status"] in ("CrashLoopBackOff", "Pending", "Degraded") for p in snap["pods"]):
                        degraded = True
            else:
                namespaces[ns_name] = {
                    "name": ns_name,
                    "status": "Active",
                    "ingresses": [],
                    "services": [],
                    "workloads": [],
                    "pods": [],
                    "configs": [],
                }

        return {
            "id": cluster_id,
            "name": cluster_id,
            "contextName": ctx_name if ctx_name != "__incluster__" else "in-cluster",
            "provider": provider,
            "region": region,
            "k8sVersion": k8s_version,
            "apiServerEndpoint": server_url,
            "status": "Degraded" if degraded else "Healthy",
            "nodes": nodes,
            "namespaces": namespaces,
        }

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
                _request_timeout=8,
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
        pod_obj = core_v1.read_namespaced_pod(name=pod_name, namespace=namespace, _request_timeout=6)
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
            _request_timeout=(6, 60),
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
