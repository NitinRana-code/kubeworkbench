from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, List, Optional, Tuple


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_cpu_millicores(raw: Optional[str]) -> int:
    if not raw:
        return 0
    s = str(raw).strip()
    if s.endswith("n"):
        try:
            return max(0, round(float(s[:-1]) / 1_000_000))
        except ValueError:
            return 0
    if s.endswith("u"):
        try:
            return max(0, round(float(s[:-1]) / 1_000))
        except ValueError:
            return 0
    if s.endswith("m"):
        try:
            return max(0, round(float(s[:-1])))
        except ValueError:
            return 0
    try:
        return max(0, round(float(s) * 1000))
    except ValueError:
        return 0


def parse_memory_mib(raw: Optional[str]) -> int:
    if not raw:
        return 0
    s = str(raw).strip()
    multipliers = {
        "Ki": 1 / 1024,
        "Mi": 1,
        "Gi": 1024,
        "Ti": 1024 * 1024,
        "K": 1000 / (1024 * 1024),
        "M": 1_000_000 / (1024 * 1024),
        "G": 1_000_000_000 / (1024 * 1024),
        "T": 1_000_000_000_000 / (1024 * 1024),
    }
    for suffix, mult in multipliers.items():
        if s.endswith(suffix):
            try:
                return max(0, round(float(s[: -len(suffix)]) * mult))
            except ValueError:
                return 0
    try:
        return max(0, round(float(s) / (1024 * 1024)))
    except ValueError:
        return 0


def parse_storage_gib(raw: Optional[str]) -> float:
    if not raw:
        return 0.0
    s = str(raw).strip()
    mib = parse_memory_mib(s)
    if mib > 0:
        return round(mib / 1024.0, 2)
    return 0.0


def parse_int_quantity(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    suffixes = {"k": 1000, "K": 1000, "M": 1_000_000, "Ki": 1024, "Mi": 1024 * 1024}
    for suf, mult in suffixes.items():
        if s.endswith(suf):
            try:
                return max(0, round(float(s[: -len(suf)]) * mult))
            except ValueError:
                return None
    try:
        return max(0, int(round(float(s))))
    except ValueError:
        return None


def _extract_pvc_storage_gib(configs: List[Dict[str, Any]], pvc_objects: Optional[List[Any]] = None) -> float:
    if pvc_objects is not None:
        total = 0.0
        for pvc in pvc_objects:
            storage = (
                pvc.spec.resources.requests.get("storage")
                if getattr(pvc, "spec", None) and getattr(pvc.spec, "resources", None) and pvc.spec.resources.requests
                else None
            )
            total += parse_storage_gib(storage)
        return round(total, 2)

    total = 0.0
    for cfg in configs:
        if cfg.get("kind") in ("PVC", "PersistentVolumeClaim"):
            summary = str(cfg.get("summary") or "")
            m = re.search(r"(\d+(?:\.\d+)?(?:Ki|Mi|Gi|Ti|K|M|G|T))\b", summary)
            if m:
                total += parse_storage_gib(m.group(1))
    return round(total, 2)


def _min_optional_int(current: Optional[int], candidate: Optional[int]) -> Optional[int]:
    if candidate is None:
        return current
    if current is None:
        return candidate
    return min(current, candidate)


def _min_optional_float(current: Optional[float], candidate: Optional[float]) -> Optional[float]:
    if candidate is None:
        return current
    if current is None:
        return candidate
    return min(current, candidate)


def build_namespace_quota_usage(
    *,
    pods: List[Dict[str, Any]],
    workloads: List[Dict[str, Any]],
    services: List[Dict[str, Any]],
    configs: List[Dict[str, Any]],
    cpu_capacity_millicores: int,
    mem_capacity_mib: int,
    resource_quotas: Optional[List[Any]] = None,
    preset_quota: Optional[Dict[str, Any]] = None,
    pvc_objects: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    cpu_used = sum(int(p.get("cpuCurrentMillicores") or 0) for p in pods)
    cpu_req = sum(int(p.get("cpuRequestMillicores") or 0) for p in pods)
    cpu_lim = sum(int(p.get("cpuLimitMillicores") or 0) for p in pods)

    mem_used = sum(int(p.get("memCurrentMiB") or 0) for p in pods)
    mem_req = sum(int(p.get("memRequestMiB") or 0) for p in pods)
    mem_lim = sum(int(p.get("memLimitMiB") or 0) for p in pods)

    pvc_count = sum(1 for c in configs if c.get("kind") in ("PVC", "PersistentVolumeClaim"))
    cm_count = sum(1 for c in configs if c.get("kind") == "ConfigMap")
    sec_count = sum(1 for c in configs if c.get("kind") == "Secret")
    storage_req_gib = _extract_pvc_storage_gib(configs, pvc_objects=pvc_objects)

    quota_names: List[str] = []
    cpu_quota: Optional[int] = None
    mem_quota: Optional[int] = None
    pod_quota: Optional[int] = None
    pvc_quota: Optional[int] = None
    storage_quota_gib: Optional[float] = None
    service_quota: Optional[int] = None
    cm_quota: Optional[int] = None
    secret_quota: Optional[int] = None

    if resource_quotas:
        for rq in resource_quotas:
            meta = getattr(rq, "metadata", None)
            rq_name = getattr(meta, "name", None)
            if rq_name:
                quota_names.append(rq_name)
            spec = getattr(rq, "spec", None)
            status = getattr(rq, "status", None)
            hard = (getattr(status, "hard", None) or getattr(spec, "hard", None) or {}) if (spec or status) else {}
            if not isinstance(hard, dict):
                continue

            cpu_hard_raw = hard.get("limits.cpu") or hard.get("requests.cpu") or hard.get("cpu")
            if cpu_hard_raw is not None:
                cpu_quota = _min_optional_int(cpu_quota, parse_cpu_millicores(str(cpu_hard_raw)))

            mem_hard_raw = hard.get("limits.memory") or hard.get("requests.memory") or hard.get("memory")
            if mem_hard_raw is not None:
                mem_quota = _min_optional_int(mem_quota, parse_memory_mib(str(mem_hard_raw)))

            pod_hard_raw = hard.get("pods") or hard.get("count/pods")
            if pod_hard_raw is not None:
                pod_quota = _min_optional_int(pod_quota, parse_int_quantity(pod_hard_raw))

            pvc_hard_raw = hard.get("persistentvolumeclaims") or hard.get("count/persistentvolumeclaims")
            if pvc_hard_raw is not None:
                pvc_quota = _min_optional_int(pvc_quota, parse_int_quantity(pvc_hard_raw))

            storage_hard_raw = hard.get("requests.storage") or hard.get("storage")
            if storage_hard_raw is not None:
                storage_quota_gib = _min_optional_float(storage_quota_gib, parse_storage_gib(str(storage_hard_raw)))

            svc_hard_raw = hard.get("services") or hard.get("count/services")
            if svc_hard_raw is not None:
                service_quota = _min_optional_int(service_quota, parse_int_quantity(svc_hard_raw))

            cm_hard_raw = hard.get("configmaps") or hard.get("count/configmaps")
            if cm_hard_raw is not None:
                cm_quota = _min_optional_int(cm_quota, parse_int_quantity(cm_hard_raw))

            sec_hard_raw = hard.get("secrets") or hard.get("count/secrets")
            if sec_hard_raw is not None:
                secret_quota = _min_optional_int(secret_quota, parse_int_quantity(sec_hard_raw))
    elif preset_quota:
        quota_names = list(preset_quota.get("quotaNames") or [])
        cpu_quota = preset_quota.get("cpuQuotaMillicores")
        mem_quota = preset_quota.get("memQuotaMiB")
        pod_quota = preset_quota.get("podQuota")
        pvc_quota = preset_quota.get("pvcQuota")
        storage_quota_gib = preset_quota.get("storageQuotaGiB")
        service_quota = preset_quota.get("serviceQuota")
        cm_quota = preset_quota.get("configMapQuota")
        secret_quota = preset_quota.get("secretQuota")

    has_rq = bool(quota_names) or any(
        val is not None
        for val in (cpu_quota, mem_quota, pod_quota, pvc_quota, storage_quota_gib, service_quota, cm_quota, secret_quota)
    )

    return {
        "hasResourceQuota": has_rq,
        "quotaNames": quota_names,
        "cpuUsedMillicores": cpu_used,
        "cpuRequestedMillicores": cpu_req,
        "cpuLimitMillicores": cpu_lim,
        "cpuQuotaMillicores": cpu_quota,
        "cpuQuotaSource": "ResourceQuota" if cpu_quota is not None else "ClusterCapacity",
        "cpuCapacityMillicores": max(0, int(cpu_capacity_millicores)),
        "memUsedMiB": mem_used,
        "memRequestedMiB": mem_req,
        "memLimitMiB": mem_lim,
        "memQuotaMiB": mem_quota,
        "memQuotaSource": "ResourceQuota" if mem_quota is not None else "ClusterCapacity",
        "memCapacityMiB": max(0, int(mem_capacity_mib)),
        "podCount": len(pods),
        "podQuota": pod_quota,
        "pvcCount": pvc_count,
        "pvcQuota": pvc_quota,
        "storageRequestedGiB": storage_req_gib,
        "storageQuotaGiB": storage_quota_gib,
        "workloadCount": len(workloads),
        "serviceCount": len(services),
        "serviceQuota": service_quota,
        "configMapCount": cm_count,
        "configMapQuota": cm_quota,
        "secretCount": sec_count,
        "secretQuota": secret_quota,
    }


def sanitize_cluster_id(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", name).strip("-")
    return cleaned or "default-cluster"


def infer_provider(context_name: str, server_url: str) -> Tuple[str, str]:
    joined = f"{context_name} {server_url}".lower()
    region_match = re.search(r"([a-z]{2}-[a-z]+-\d)", joined)
    aks_region_match = re.search(r"\.hcp\.([a-z0-9-]+)\.azmk8s\.io", joined)
    region = (
        region_match.group(1)
        if region_match
        else (aks_region_match.group(1) if aks_region_match else "local")
    )
    if "eks" in joined or "amazonaws" in joined:
        return "EKS", region
    if "gke" in joined or "gke_" in joined:
        return "GKE", region
    if "aks" in joined or "azmk8s" in joined:
        return "AKS", region
    return "BareMetal", region


def detect_log_level(line: str) -> str:
    upper = line.upper()
    if "ERROR" in upper or "FATAL" in upper or "PANIC" in upper or "EXCEPTION" in upper or "OOM" in upper:
        return "ERROR"
    if "WARN" in upper or "BACKOFF" in upper or "TIMEOUT" in upper or "RETRY" in upper:
        return "WARN"
    if "DEBUG" in upper:
        return "DEBUG"
    return "INFO"


def extract_workload_refs(
    containers: List[Any],
    volumes: List[Any],
    pod_spec: Any = None,
) -> Tuple[List[str], List[str], List[str]]:
    cfg_refs: List[str] = []
    sec_refs: List[str] = []
    pvc_refs: List[str] = []

    for vol in volumes or []:
        if getattr(vol, "config_map", None) and vol.config_map.name and vol.config_map.name not in cfg_refs:
            cfg_refs.append(vol.config_map.name)
        if getattr(vol, "secret", None) and vol.secret.secret_name and vol.secret.secret_name not in sec_refs:
            sec_refs.append(vol.secret.secret_name)
        if getattr(vol, "persistent_volume_claim", None) and vol.persistent_volume_claim.claim_name:
            cname = vol.persistent_volume_claim.claim_name
            if cname not in pvc_refs:
                pvc_refs.append(cname)
        projected = getattr(vol, "projected", None)
        if projected and getattr(projected, "sources", None):
            for src in projected.sources:
                cm_p = getattr(src, "config_map", None)
                if cm_p and cm_p.name and cm_p.name not in cfg_refs:
                    cfg_refs.append(cm_p.name)
                sec_p = getattr(src, "secret", None)
                if sec_p and sec_p.name and sec_p.name not in sec_refs:
                    sec_refs.append(sec_p.name)

    for c in containers or []:
        for ef in getattr(c, "env_from", None) or []:
            if getattr(ef, "config_map_ref", None) and ef.config_map_ref.name and ef.config_map_ref.name not in cfg_refs:
                cfg_refs.append(ef.config_map_ref.name)
            if getattr(ef, "secret_ref", None) and ef.secret_ref.name and ef.secret_ref.name not in sec_refs:
                sec_refs.append(ef.secret_ref.name)
        for ev in getattr(c, "env", None) or []:
            vf = getattr(ev, "value_from", None)
            if vf:
                cm_key = getattr(vf, "config_map_key_ref", None)
                if cm_key and cm_key.name and cm_key.name not in cfg_refs:
                    cfg_refs.append(cm_key.name)
                sec_key = getattr(vf, "secret_key_ref", None)
                if sec_key and sec_key.name and sec_key.name not in sec_refs:
                    sec_refs.append(sec_key.name)

    if pod_spec is not None:
        for ips in getattr(pod_spec, "image_pull_secrets", None) or []:
            name = getattr(ips, "name", None)
            if name and name not in sec_refs:
                sec_refs.append(name)

    return cfg_refs, sec_refs, pvc_refs


def match_pod_workload(pod: Any, workloads: List[dict], app_label: str) -> str:
    owners = (pod.metadata.owner_references if pod.metadata and pod.metadata.owner_references else None) or []
    for owner in owners:
        if owner.kind in ("StatefulSet", "DaemonSet", "Job"):
            w = next((item for item in workloads if item["kind"] == owner.kind and item["name"] == owner.name), None)
            if w:
                return w["id"]
        if owner.kind == "ReplicaSet":
            w = next(
                (
                    item
                    for item in workloads
                    if item["kind"] == "Deployment" and owner.name.startswith(f"{item['name']}-")
                ),
                None,
            )
            if w:
                return w["id"]
    w_by_label = next((item for item in workloads if item["appLabel"] == app_label), None)
    return w_by_label["id"] if w_by_label else f"standalone-{pod.metadata.name}"
