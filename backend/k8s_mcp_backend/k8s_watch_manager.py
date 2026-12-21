from __future__ import annotations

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


class ClusterWatchCache:
    """Shared cluster-wide Kubernetes Watch informer cache for a single cluster context.

    Maintains one long-lived Watch stream per resource kind across all namespaces so any
    number of WebSocket clients can read updates in <2ms without repeated K8s LIST polling.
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
        self._core_synced_event = threading.Event()
        self._started = False
        self._synced_kinds: Set[str] = set()
        self._threads: List[threading.Thread] = []
        self._active_watches: List[watch.Watch] = []

        self.k8s_version: str = "v1.x"
        self.server_url: str = server_hint

        # In-memory Kubernetes resource stores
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

        # Metrics cache: (namespace, pod_name) -> (cpu_m, mem_mib), node_name -> (cpu_m, mem_mib)
        self.pod_metrics: Dict[Tuple[str, str], Tuple[int, int]] = {}
        self.node_metrics: Dict[str, Tuple[int, int]] = {}
        self.metrics_history: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}

    def set_change_listener(self, cb: Optional[Callable[[str, Optional[str]], None]]) -> None:
        self._on_change = cb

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

            api_client = self._api_client_factory()
            self.server_url = api_client.configuration.host or self.server_hint

            # Version check in background so start() is non-blocking
            t_ver = threading.Thread(target=self._fetch_version_once, daemon=True, name=f"k8s-ver-{self.cluster_id}")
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

            for kind, namespaced, fn_builder in specs:
                t = threading.Thread(
                    target=self._watch_resource_loop,
                    args=(kind, namespaced, fn_builder),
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

    def _fetch_version_once(self) -> None:
        try:
            ac = self._api_client_factory()
            ver = client.VersionApi(ac).get_code(_request_timeout=8)
            with self._lock:
                self.k8s_version = getattr(ver, "git_version", "v1.x")
            self._emit_change(None)
        except Exception:
            pass

    def _get_store(self, kind: str) -> Dict[Any, Any]:
        return getattr(self, kind)

    def _mark_synced(self, kind: str) -> None:
        with self._lock:
            self._synced_kinds.add(kind)
            if all(k in self._synced_kinds for k in CORE_REQUIRED_KINDS):
                self._core_synced_event.set()

    def _watch_resource_loop(
        self,
        kind: str,
        namespaced: bool,
        fn_builder: Callable[[client.ApiClient], Callable[..., Any]],
    ) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            api_client = self._api_client_factory()
            list_fn = fn_builder(api_client)
            rv: Optional[str] = None

            try:
                initial = list_fn(_request_timeout=10)
                items = getattr(initial, "items", []) or []
                rv = getattr(getattr(initial, "metadata", None), "resource_version", None)

                with self._lock:
                    store = self._get_store(kind)
                    store.clear()
                    for obj in items:
                        meta = getattr(obj, "metadata", None)
                        name = getattr(meta, "name", None)
                        if not name:
                            continue
                        if namespaced:
                            ns = getattr(meta, "namespace", "default") or "default"
                            store[(ns, name)] = obj
                        else:
                            store[name] = obj

                self._mark_synced(kind)
                self._emit_change(None)
                backoff = 1.0
            except ApiException as err:
                if err.status in (403, 404):
                    self._mark_synced(kind)
                    self._stop_event.wait(60.0)
                    continue
                self._stop_event.wait(backoff)
                backoff = min(8.0, backoff * 1.5)
                continue
            except Exception:
                self._stop_event.wait(backoff)
                backoff = min(8.0, backoff * 1.5)
                continue

            # Enter long-lived Watch stream from resourceVersion
            while not self._stop_event.is_set():
                w = watch.Watch()
                with self._lock:
                    self._active_watches.append(w)
                try:
                    kwargs: Dict[str, Any] = {"timeout_seconds": 45, "_request_timeout": 55}
                    if rv:
                        kwargs["resource_version"] = rv
                    for event in w.stream(list_fn, **kwargs):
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
                            store = self._get_store(kind)
                            if namespaced:
                                ns = getattr(meta, "namespace", "default") or "default"
                                key: Any = (ns, name)
                                affected_ns = ns
                            else:
                                key = name

                            if ev_type == "DELETED":
                                store.pop(key, None)
                            elif ev_type in ("ADDED", "MODIFIED"):
                                store[key] = obj

                        self._emit_change(affected_ns)
                    backoff = 1.0
                    if rv is None:
                        break
                except ApiException as err:
                    if err.status == 410:
                        rv = None
                        break
                    if err.status in (403, 404):
                        self._stop_event.wait(60.0)
                        break
                    self._stop_event.wait(backoff)
                    backoff = min(8.0, backoff * 1.5)
                    break
                except Exception:
                    self._stop_event.wait(backoff)
                    backoff = min(8.0, backoff * 1.5)
                    break
                finally:
                    with self._lock:
                        if w in self._active_watches:
                            self._active_watches.remove(w)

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
                        _request_timeout=6,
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
                        _request_timeout=6,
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

                    # Record a fresh metric point for each cached pod
                    for (ns, p_name), pod_obj in list(self.pods.items()):
                        live = self.pod_metrics.get((ns, p_name))
                        if live is None:
                            cpu_req = 0
                            mem_req = 0
                            if pod_obj.spec and pod_obj.spec.containers:
                                for c in pod_obj.spec.containers:
                                    res = c.resources
                                    if res and res.requests:
                                        cpu_req += parse_cpu_millicores(res.requests.get("cpu"))
                                        mem_req += parse_memory_mib(res.requests.get("memory"))
                            phase = pod_obj.status.phase if pod_obj.status else "Pending"
                            live = (cpu_req or 100, mem_req or 128) if phase == "Running" else (0, 0)

                        hist = self.metrics_history.setdefault((ns, p_name), [])
                        hist.append(
                            {
                                "timestamp": now_iso,
                                "cpuMillicores": live[0],
                                "memMiB": live[1],
                                "networkRxKBps": 0,
                                "networkTxKBps": 0,
                            }
                        )
                        if len(hist) > 36:
                            del hist[:-36]

                if self._core_synced_event.is_set():
                    self._emit_change("__metrics__")
            except Exception:
                pass

            self._stop_event.wait(5.0)

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            provider, region = infer_provider(self.context_name, self.server_url)
            ns_list = sorted(self.namespaces.keys())[:30] or ["default"]
            ns_pod_counts: Dict[str, int] = {ns: 0 for ns in ns_list}
            for (p_ns, _p_name) in self.pods.keys():
                ns_pod_counts[p_ns] = ns_pod_counts.get(p_ns, 0) + 1
            degraded = any(
                (p.status and p.status.phase not in ("Running", "Succeeded"))
                for p in self.pods.values()
            )
            return {
                "id": self.cluster_id,
                "name": self.cluster_id,
                "contextName": self.context_name if self.context_name != "__incluster__" else "in-cluster",
                "provider": provider,
                "region": region,
                "k8sVersion": self.k8s_version,
                "status": "Degraded" if degraded else "Healthy",
                "namespaces": ns_list,
                "namespacePodCounts": ns_pod_counts,
                "nodeCount": len(self.nodes),
                "podCount": len(self.pods),
            }

    def get_namespace_snapshot(self, namespace: str) -> Dict[str, Any]:
        with self._lock:
            # Endpoints lookup by service name
            endpoints_by_svc: Dict[str, List[str]] = {}
            for (ns, ep_name), ep in self.endpoints.items():
                if ns != namespace:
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
            for (ns, ing_name), ing in self.ingresses.items():
                if ns != namespace:
                    continue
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
            for (ns, svc_name), svc in self.services.items():
                if ns != namespace:
                    continue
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
                svc_type = (spec.type if spec and spec.type in ("ClusterIP", "LoadBalancer", "NodePort") else "ClusterIP")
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
            for (ns, name), dep in self.deployments.items():
                if ns != namespace:
                    continue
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
                sa_name = getattr(tpl_spec, "service_account_name", None) or getattr(tpl_spec, "service_account", None) or "default"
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
                        "serviceAccountName": sa_name,
                        "status": status,
                    }
                )

            for (ns, name), sts in self.statefulsets.items():
                if ns != namespace:
                    continue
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
                sa_name = getattr(tpl_spec, "service_account_name", None) or getattr(tpl_spec, "service_account", None) or "default"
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
                        "serviceAccountName": sa_name,
                        "status": status,
                    }
                )

            for (ns, name), ds in self.daemonsets.items():
                if ns != namespace:
                    continue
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
                sa_name = getattr(tpl_spec, "service_account_name", None) or getattr(tpl_spec, "service_account", None) or "default"
                desired = ds.status.desired_number_scheduled if ds.status and ds.status.desired_number_scheduled is not None else 0
                ready = ds.status.number_ready if ds.status and ds.status.number_ready is not None else 0
                status = "Healthy" if (desired == 0 or ready >= desired) else ("Pending" if ready == 0 else "Degraded")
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
                        "strategy": (ds.spec.update_strategy.type if ds.spec and ds.spec.update_strategy and ds.spec.update_strategy.type else "RollingUpdate"),
                        "configRefs": cfg_refs,
                        "secretRefs": sec_refs,
                        "pvcRefs": pvc_refs,
                        "serviceAccountName": sa_name,
                        "status": status,
                    }
                )

            for (ns, name), job in self.jobs.items():
                if ns != namespace:
                    continue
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
                sa_name = getattr(tpl_spec, "service_account_name", None) or getattr(tpl_spec, "service_account", None) or "default"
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

            for (ns, name), cj in self.cronjobs.items():
                if ns != namespace:
                    continue
                tpl = cj.spec.job_template.spec.template if cj.spec and cj.spec.job_template and cj.spec.job_template.spec else None
                tpl_meta = tpl.metadata if tpl else None
                tpl_spec = tpl.spec if tpl else None
                labels = dict((tpl_meta.labels if tpl_meta else None) or {})
                app_label = labels.get("app") or labels.get("app.kubernetes.io/name") or name
                containers = tpl_spec.containers if tpl_spec else []
                volumes = (tpl_spec.volumes if tpl_spec else None) or []
                cfg_refs, sec_refs, pvc_refs = extract_workload_refs(containers, volumes, tpl_spec)
                sa_name = getattr(tpl_spec, "service_account_name", None) or getattr(tpl_spec, "service_account", None) or "default"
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
            referenced_sas: Set[str] = {w.get("serviceAccountName", "") for w in workloads if w.get("serviceAccountName")}
            for (ns, pod_name), p in self.pods.items():
                if ns != namespace:
                    continue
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
                pod_cfg_refs, pod_sec_refs, pod_pvc_refs = extract_workload_refs(raw_containers, raw_volumes, p.spec)
                pod_sa_name = (
                    getattr(p.spec, "service_account_name", None)
                    or getattr(p.spec, "service_account", None)
                    or "default"
                ) if p.spec else "default"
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
                    (ns, pod_name),
                    (cpu_req if pod_status == "Running" else 0, mem_req if pod_status == "Running" else 0),
                )

                created = p.metadata.creation_timestamp
                age_seconds = max(1, int((now_dt - created).total_seconds())) if created else 1

                hist = self.metrics_history.setdefault((ns, pod_name), [])
                if not hist:
                    hist.append(
                        {
                            "timestamp": iso_now(),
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
            for (ns, cm_name), cm in self.configmaps.items():
                if ns != namespace:
                    continue
                if cm_name == "kube-root-ca.crt" and not pods and not workloads:
                    continue
                keys = list((cm.data or {}).keys())
                configs.append(
                    {
                        "id": f"cm-{cm_name}",
                        "name": cm_name,
                        "kind": "ConfigMap",
                        "namespace": namespace,
                        "summary": "CA root bundle" if cm_name == "kube-root-ca.crt" else f"{len(keys)} keys",
                        "status": "Healthy",
                    }
                )
            for (ns, sec_name), sec in self.secrets.items():
                if ns != namespace or sec.type == "kubernetes.io/service-account-token":
                    continue
                configs.append(
                    {
                        "id": f"sec-{sec_name}",
                        "name": sec_name,
                        "kind": "Secret",
                        "namespace": namespace,
                        "summary": sec.type or "Opaque",
                        "status": "Healthy",
                    }
                )
            for (ns, pvc_name), pvc in self.pvcs.items():
                if ns != namespace:
                    continue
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
            for (ns, sa_name), sa in self.serviceaccounts.items():
                if ns != namespace:
                    continue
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

            services.sort(key=lambda x: x["name"])
            workloads.sort(key=lambda x: x["name"])
            pods.sort(key=lambda x: x["name"])
            ingresses.sort(key=lambda x: x["name"])
            configs.sort(key=lambda x: x["name"])

            ns_pvcs = [pvc for (ns, _), pvc in self.pvcs.items() if ns == namespace]
            ns_quotas = [rq for (ns, _), rq in self.resource_quotas.items() if ns == namespace]
            cpu_cap_total = 0
            mem_cap_total = 0
            for n in self.nodes.values():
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
                resource_quotas=ns_quotas,
                pvc_objects=ns_pvcs,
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

            node_pod_counts: Dict[str, int] = {}
            for p in self.pods.values():
                if p.spec and p.spec.node_name:
                    node_pod_counts[p.spec.node_name] = node_pod_counts.get(p.spec.node_name, 0) + 1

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
                kubelet_ver = n.status.node_info.kubelet_version if n.status and n.status.node_info else self.k8s_version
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

            ns_items = sorted(self.namespaces.keys())
            ns_names = ns_items[:30]
            if namespace_filter and namespace_filter in ns_items and namespace_filter not in ns_names:
                ns_names.insert(0, namespace_filter)

            namespace_pod_counts: Dict[str, int] = {ns_name: 0 for ns_name in ns_items}
            degraded = False
            for (pod_ns, _), p in self.pods.items():
                namespace_pod_counts[pod_ns] = namespace_pod_counts.get(pod_ns, 0) + 1
                if p.status:
                    phase = p.status.phase or "Pending"
                    if phase not in ("Running", "Succeeded"):
                        degraded = True
                    for cs in (p.status.container_statuses or []):
                        if cs.state and cs.state.waiting and cs.state.waiting.reason:
                            degraded = True

            target_ns_set = (
                {namespace_filter}
                if (namespace_filter and namespace_filter in ns_items)
                else set(ns_names)
            )
            namespaces: Dict[str, Any] = {}
            for ns_name in ns_names:
                if ns_name in target_ns_set:
                    snap = self.get_namespace_snapshot(ns_name)
                    namespaces[ns_name] = snap
                    namespace_pod_counts[ns_name] = len(snap["pods"])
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
                "id": self.cluster_id,
                "name": self.cluster_id,
                "contextName": self.context_name if self.context_name != "__incluster__" else "in-cluster",
                "provider": provider,
                "region": region,
                "k8sVersion": self.k8s_version,
                "apiServerEndpoint": self.server_url,
                "status": "Degraded" if degraded else "Healthy",
                "nodes": nodes,
                "namespaces": namespaces,
                "namespacePodCounts": namespace_pod_counts,
            }
