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
