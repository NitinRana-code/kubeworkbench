from __future__ import annotations

import os
from typing import Any, Dict

from mcp.server.mcpserver import MCPServer

from k8s_mcp_backend.k8s_service import k8s_service

mcp = MCPServer("kubernetes-mcp-server")


@mcp.tool()
def mcp_list_clusters() -> Dict[str, Any]:
    """List discovered Kubernetes clusters and namespaces from kubeconfig or in-cluster configuration."""
    return {
        "mode": k8s_service.mode,
        "clusters": k8s_service.get_cluster_summaries(),
    }


@mcp.tool()
def mcp_get_cluster_resources(cluster_id: str, namespace: str, resource_kind: str = "all") -> Dict[str, Any]:
    """Inspect Kubernetes resources (nodes, ingresses, services, deployments, statefulsets, pods, configs)."""
    cluster = k8s_service.get_cluster_state(cluster_id, namespace_filter=namespace)
    ns = (cluster.get("namespaces", {}) if cluster else {}).get(namespace)
    if not cluster or not ns:
        return {"error": f"Cluster {cluster_id} or namespace {namespace} not found."}
    kind = (resource_kind or "all").lower()
    payload: Dict[str, Any] = {
        "cluster": {
            "id": cluster["id"],
            "provider": cluster["provider"],
            "region": cluster["region"],
            "k8sVersion": cluster["k8sVersion"],
            "status": cluster["status"],
        },
        "namespace": ns["name"],
    }
    if kind in ("all", "nodes"):
        payload["nodes"] = cluster["nodes"]
    if kind in ("all", "ingresses"):
        payload["ingresses"] = ns["ingresses"]
    if kind in ("all", "services"):
        payload["services"] = ns["services"]
    if kind in ("all", "workloads"):
        payload["workloads"] = ns["workloads"]
    if kind in ("all", "pods"):
        payload["pods"] = [
            {
                "id": p["id"],
                "name": p["name"],
                "status": p["status"],
                "restarts": p["restarts"],
                "nodeName": p["nodeName"],
                "ip": p["ip"],
                "cpuMillicores": f"{p['cpuCurrentMillicores']}/{p['cpuLimitMillicores']}",
                "memMiB": f"{p['memCurrentMiB']}/{p['memLimitMiB']}",
                **({"lastEvent": p["lastEvent"]} if "lastEvent" in p else {}),
            }
            for p in ns["pods"]
        ]
    if kind in ("all", "configs"):
        payload["configs"] = ns["configs"]
    return payload


@mcp.tool()
def mcp_get_pod_logs(cluster_id: str, namespace: str, pod_name_or_id: str, tail_lines: int = 20) -> Dict[str, Any]:
    """Fetch recent container logs and CPU/memory metrics for a specific pod."""
    pod = k8s_service.get_pod_by_id(cluster_id, namespace, pod_name_or_id)
    if not pod:
        return {"error": f'Pod "{pod_name_or_id}" not found in {cluster_id}/{namespace}.'}
    tail = min(60, max(5, int(tail_lines or 15)))
    logs = k8s_service.get_pod_logs(cluster_id, namespace, pod["id"], tail_lines=tail)[-tail:]
    return {
        "pod": {
            "name": pod["name"],
            "status": pod["status"],
            "restarts": pod["restarts"],
            "nodeName": pod["nodeName"],
            "cpuMillicores": pod["cpuCurrentMillicores"],
            "cpuLimitMillicores": pod["cpuLimitMillicores"],
            "memMiB": pod["memCurrentMiB"],
            "memLimitMiB": pod["memLimitMiB"],
            **({"lastEvent": pod["lastEvent"]} if "lastEvent" in pod else {}),
        },
        "logs": logs,
    }


@mcp.tool()
def mcp_scale_workload(cluster_id: str, namespace: str, workload_name: str, replicas: int) -> Dict[str, Any]:
    """Scale a Deployment or StatefulSet in the specified Kubernetes cluster and namespace."""
    return k8s_service.scale_workload(cluster_id, namespace, workload_name, replicas)


@mcp.tool()
def mcp_restart_pod(cluster_id: str, namespace: str, pod_name: str, reason: str = "operator request") -> Dict[str, Any]:
    """Restart a pod via controller deletion or restart policy."""
    return k8s_service.restart_pod(cluster_id, namespace, pod_name, reason=reason)


@mcp.tool()
def mcp_delete_pod(cluster_id: str, namespace: str, pod_name: str, force_replace: bool = True) -> Dict[str, Any]:
    """Delete a pod in the target namespace."""
    return k8s_service.delete_pod(cluster_id, namespace, pod_name, force_replace=force_replace)


@mcp.tool()
def mcp_update_workload_image(
    cluster_id: str, namespace: str, workload_name: str, new_image: str
) -> Dict[str, Any]:
    """Update the container image of a Deployment or StatefulSet."""
    return k8s_service.update_workload_image(cluster_id, namespace, workload_name, new_image)


def run() -> None:
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    mcp.run(transport=transport)  # type: ignore[arg-type]


if __name__ == "__main__":
    run()
