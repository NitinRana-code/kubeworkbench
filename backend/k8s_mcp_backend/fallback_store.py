from __future__ import annotations

import copy
import math
import random
import string
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from k8s_mcp_backend.k8s_utils import build_namespace_quota_usage


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _iso_now_offset(seconds_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat().replace("+00:00", "Z")


def _rand_suffix(length: int = 5) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))


def _build_initial_history(
    base_cpu: float,
    base_mem: float,
    jitter_cpu: float,
    jitter_mem: float,
    points: int = 24,
) -> List[Dict[str, Any]]:
    arr: List[Dict[str, Any]] = []
    for i in range(points - 1, -1, -1):
        wave = math.sin(i * 0.45) * 0.5 + (random.random() - 0.5)
        cpu = max(4, round(base_cpu + wave * jitter_cpu))
        mem = max(16, round(base_mem + wave * jitter_mem))
        arr.append(
            {
                "timestamp": _iso_now_offset(i * 2),
                "cpuMillicores": cpu,
                "memMiB": mem,
                "networkRxKBps": max(12, round(140 + random.random() * 210)),
                "networkTxKBps": max(8, round(95 + random.random() * 165)),
            }
        )
    return arr


def _create_initial_clusters() -> Dict[str, Dict[str, Any]]:
    prod_cluster: Dict[str, Any] = {
        "id": "prod-us-east-1",
        "name": "prod-us-east-1",
        "contextName": "arn:aws:eks:us-east-1:904218:cluster/prod-core",
        "provider": "EKS",
        "region": "us-east-1",
        "k8sVersion": "v1.31.2-eks",
        "apiServerEndpoint": "https://api.prod-core.us-east-1.eks.internal",
        "status": "Degraded",
        "nodes": [
            {
                "id": "node-prod-1",
                "name": "ip-10-24-11-42.ec2.internal",
                "role": "worker",
                "instanceType": "m6i.2xlarge",
                "zone": "us-east-1a",
                "kubeletVersion": "v1.31.2",
                "status": "Ready",
                "cpuCapacityMillicores": 8000,
                "cpuUsedMillicores": 4120,
                "memCapacityMiB": 32768,
                "memUsedMiB": 18420,
                "podCount": 5,
            },
            {
                "id": "node-prod-2",
                "name": "ip-10-24-18-91.ec2.internal",
                "role": "worker",
                "instanceType": "m6i.2xlarge",
                "zone": "us-east-1b",
                "kubeletVersion": "v1.31.2",
                "status": "Ready",
                "cpuCapacityMillicores": 8000,
                "cpuUsedMillicores": 3680,
                "memCapacityMiB": 32768,
                "memUsedMiB": 15290,
                "podCount": 4,
            },
            {
                "id": "node-prod-3",
                "name": "ip-10-24-25-17.ec2.internal",
                "role": "worker",
                "instanceType": "c6i.4xlarge",
                "zone": "us-east-1c",
                "kubeletVersion": "v1.31.2",
                "status": "Ready",
                "cpuCapacityMillicores": 16000,
                "cpuUsedMillicores": 6410,
                "memCapacityMiB": 32768,
                "memUsedMiB": 19840,
                "podCount": 4,
            },
        ],
        "namespaces": {
            "production": {
                "name": "production",
                "status": "Active",
                "ingresses": [
                    {
                        "id": "ing-prod-edge",
                        "name": "edge-api-ingress",
                        "namespace": "production",
                        "host": "api.acmecloud.io",
                        "ingressClass": "alb",
                        "tls": True,
                        "targetServiceNames": ["api-gateway-svc", "checkout-svc"],
                        "status": "Healthy",
                    }
                ],
                "services": [
                    {
                        "id": "svc-api-gw",
                        "name": "api-gateway-svc",
                        "namespace": "production",
                        "type": "ClusterIP",
                        "clusterIp": "172.20.41.12",
                        "ports": ["443/TCP -> 8443"],
                        "selectorApp": "api-gateway",
                        "status": "Healthy",
                    },
                    {
                        "id": "svc-checkout",
                        "name": "checkout-svc",
                        "namespace": "production",
                        "type": "ClusterIP",
                        "clusterIp": "172.20.88.104",
                        "ports": ["8080/TCP -> 8080"],
                        "selectorApp": "checkout-api",
                        "status": "Degraded",
                    },
                    {
                        "id": "svc-redis",
                        "name": "session-redis-svc",
                        "namespace": "production",
                        "type": "ClusterIP",
                        "clusterIp": "172.20.19.205",
                        "ports": ["6379/TCP -> 6379"],
                        "selectorApp": "session-redis",
                        "status": "Healthy",
                    },
                ],
                "workloads": [
                    {
                        "id": "dep-api-gw",
                        "name": "api-gateway",
                        "kind": "Deployment",
                        "namespace": "production",
                        "appLabel": "api-gateway",
                        "desiredReplicas": 2,
                        "readyReplicas": 2,
                        "image": "ghcr.io/acme/api-gateway:v2.14.3",
                        "strategy": "RollingUpdate",
                        "configRefs": ["gateway-routes-cm"],
                        "secretRefs": ["edge-tls-cert"],
                        "pvcRefs": [],
                        "status": "Healthy",
                    },
                    {
                        "id": "dep-checkout",
                        "name": "checkout-api",
                        "kind": "Deployment",
                        "namespace": "production",
                        "appLabel": "checkout-api",
                        "desiredReplicas": 3,
                        "readyReplicas": 2,
                        "image": "ghcr.io/acme/checkout-api:v4.8.1",
                        "strategy": "RollingUpdate",
                        "configRefs": ["checkout-flags-cm"],
                        "secretRefs": ["stripe-webhook-secret"],
                        "pvcRefs": [],
                        "status": "Degraded",
                    },
                    {
                        "id": "sts-redis",
                        "name": "session-redis",
                        "kind": "StatefulSet",
                        "namespace": "production",
                        "appLabel": "session-redis",
                        "desiredReplicas": 2,
                        "readyReplicas": 2,
                        "image": "redis:7.4.1-alpine",
                        "strategy": "RollingUpdate",
                        "configRefs": [],
                        "secretRefs": ["redis-auth-secret"],
                        "pvcRefs": ["redis-data-pvc"],
                        "status": "Healthy",
                    },
                ],
                "pods": [
                    {
                        "id": "pod-api-gw-1",
                        "name": "api-gateway-7d9c8f4b2-k9x2p",
                        "namespace": "production",
                        "appLabel": "api-gateway",
                        "workloadId": "dep-api-gw",
                        "nodeName": "ip-10-24-11-42.ec2.internal",
                        "ip": "10.24.11.104",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 412800,
                        "containers": ["envoy-gateway", "otel-collector"],
                        "cpuRequestMillicores": 250,
                        "cpuLimitMillicores": 1000,
                        "cpuCurrentMillicores": 318,
                        "memRequestMiB": 256,
                        "memLimitMiB": 1024,
                        "memCurrentMiB": 412,
                        "metricsHistory": _build_initial_history(318, 412, 65, 24),
                    },
                    {
                        "id": "pod-api-gw-2",
                        "name": "api-gateway-7d9c8f4b2-m4n7q",
                        "namespace": "production",
                        "appLabel": "api-gateway",
                        "workloadId": "dep-api-gw",
                        "nodeName": "ip-10-24-18-91.ec2.internal",
                        "ip": "10.24.18.202",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 412800,
                        "containers": ["envoy-gateway", "otel-collector"],
                        "cpuRequestMillicores": 250,
                        "cpuLimitMillicores": 1000,
                        "cpuCurrentMillicores": 294,
                        "memRequestMiB": 256,
                        "memLimitMiB": 1024,
                        "memCurrentMiB": 398,
                        "metricsHistory": _build_initial_history(294, 398, 55, 20),
                    },
                    {
                        "id": "pod-checkout-1",
                        "name": "checkout-api-65b7d9f8c-8v2lm",
                        "namespace": "production",
                        "appLabel": "checkout-api",
                        "workloadId": "dep-checkout",
                        "nodeName": "ip-10-24-11-42.ec2.internal",
                        "ip": "10.24.11.139",
                        "status": "Running",
                        "restarts": 1,
                        "ageSeconds": 89400,
                        "containers": ["checkout-server", "istio-proxy"],
                        "cpuRequestMillicores": 500,
                        "cpuLimitMillicores": 1500,
                        "cpuCurrentMillicores": 642,
                        "memRequestMiB": 512,
                        "memLimitMiB": 1536,
                        "memCurrentMiB": 845,
                        "metricsHistory": _build_initial_history(642, 845, 110, 48),
                    },
                    {
                        "id": "pod-checkout-2",
                        "name": "checkout-api-65b7d9f8c-r5t9w",
                        "namespace": "production",
                        "appLabel": "checkout-api",
                        "workloadId": "dep-checkout",
                        "nodeName": "ip-10-24-25-17.ec2.internal",
                        "ip": "10.24.25.88",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 89400,
                        "containers": ["checkout-server", "istio-proxy"],
                        "cpuRequestMillicores": 500,
                        "cpuLimitMillicores": 1500,
                        "cpuCurrentMillicores": 590,
                        "memRequestMiB": 512,
                        "memLimitMiB": 1536,
                        "memCurrentMiB": 790,
                        "metricsHistory": _build_initial_history(590, 790, 95, 36),
                    },
                    {
                        "id": "pod-checkout-3",
                        "name": "checkout-api-65b7d9f8c-z9f4j",
                        "namespace": "production",
                        "appLabel": "checkout-api",
                        "workloadId": "dep-checkout",
                        "nodeName": "ip-10-24-18-91.ec2.internal",
                        "ip": "10.24.18.145",
                        "status": "CrashLoopBackOff",
                        "restarts": 7,
                        "ageSeconds": 1840,
                        "containers": ["checkout-server", "istio-proxy"],
                        "cpuRequestMillicores": 500,
                        "cpuLimitMillicores": 1500,
                        "cpuCurrentMillicores": 48,
                        "memRequestMiB": 512,
                        "memLimitMiB": 1536,
                        "memCurrentMiB": 1480,
                        "metricsHistory": _build_initial_history(48, 1480, 28, 40),
                        "lastEvent": "Back-off restarting failed container checkout-server (OOMKilled exit code 137)",
                    },
                    {
                        "id": "pod-redis-0",
                        "name": "session-redis-0",
                        "namespace": "production",
                        "appLabel": "session-redis",
                        "workloadId": "sts-redis",
                        "nodeName": "ip-10-24-25-17.ec2.internal",
                        "ip": "10.24.25.31",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 1209600,
                        "containers": ["redis"],
                        "cpuRequestMillicores": 200,
                        "cpuLimitMillicores": 1000,
                        "cpuCurrentMillicores": 184,
                        "memRequestMiB": 512,
                        "memLimitMiB": 2048,
                        "memCurrentMiB": 1120,
                        "metricsHistory": _build_initial_history(184, 1120, 35, 18),
                    },
                    {
                        "id": "pod-redis-1",
                        "name": "session-redis-1",
                        "namespace": "production",
                        "appLabel": "session-redis",
                        "workloadId": "sts-redis",
                        "nodeName": "ip-10-24-11-42.ec2.internal",
                        "ip": "10.24.11.77",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 1209600,
                        "containers": ["redis"],
                        "cpuRequestMillicores": 200,
                        "cpuLimitMillicores": 1000,
                        "cpuCurrentMillicores": 162,
                        "memRequestMiB": 512,
                        "memLimitMiB": 2048,
                        "memCurrentMiB": 1084,
                        "metricsHistory": _build_initial_history(162, 1084, 30, 15),
                    },
                ],
                "configs": [
                    {
                        "id": "cm-gw-routes",
                        "name": "gateway-routes-cm",
                        "kind": "ConfigMap",
                        "namespace": "production",
                        "summary": "14 route rules · rateLimit=2000rpm",
                        "status": "Healthy",
                    },
                    {
                        "id": "cm-checkout-flags",
                        "name": "checkout-flags-cm",
                        "kind": "ConfigMap",
                        "namespace": "production",
                        "summary": "RETRY_MAX=3 · CACHE_TTL=120s",
                        "status": "Healthy",
                    },
                    {
                        "id": "sec-edge-tls",
                        "name": "edge-tls-cert",
                        "kind": "Secret",
                        "namespace": "production",
                        "summary": "kubernetes.io/tls · expires in 74d",
                        "status": "Healthy",
                    },
                    {
                        "id": "sec-stripe",
                        "name": "stripe-webhook-secret",
                        "kind": "Secret",
                        "namespace": "production",
                        "summary": "Opaque · 3 keys mounted",
                        "status": "Healthy",
                    },
                    {
                        "id": "sec-redis-auth",
                        "name": "redis-auth-secret",
                        "kind": "Secret",
                        "namespace": "production",
                        "summary": "Opaque · ACL password",
                        "status": "Healthy",
                    },
                    {
                        "id": "pvc-redis-data",
                        "name": "redis-data-pvc",
                        "kind": "PVC",
                        "namespace": "production",
                        "summary": "gp3-encrypted · 50Gi Bound",
                        "status": "Healthy",
                    },
                ],
                "resourceQuota": {
                    "quotaNames": ["prod-ns-compute-quota"],
                    "cpuQuotaMillicores": 8000,
                    "memQuotaMiB": 16384,
                    "podQuota": 20,
                    "pvcQuota": 8,
                    "storageQuotaGiB": 200.0,
                    "serviceQuota": 12,
                    "configMapQuota": 30,
                    "secretQuota": 25,
                },
            },
            "payments": {
                "name": "payments",
                "status": "Active",
                "ingresses": [
                    {
                        "id": "ing-pay-gw",
                        "name": "ledger-internal-ingress",
                        "namespace": "payments",
                        "host": "ledger.internal.acmecloud.io",
                        "ingressClass": "nginx-internal",
                        "tls": True,
                        "targetServiceNames": ["ledger-worker-svc"],
                        "status": "Healthy",
                    }
                ],
                "services": [
                    {
                        "id": "svc-ledger",
                        "name": "ledger-worker-svc",
                        "namespace": "payments",
                        "type": "ClusterIP",
                        "clusterIp": "172.20.112.40",
                        "ports": ["9090/TCP -> 9090"],
                        "selectorApp": "ledger-worker",
                        "status": "Healthy",
                    },
                    {
                        "id": "svc-fraud",
                        "name": "fraud-scorer-svc",
                        "namespace": "payments",
                        "type": "ClusterIP",
                        "clusterIp": "172.20.114.89",
                        "ports": ["8000/TCP -> 8000"],
                        "selectorApp": "fraud-scorer",
                        "status": "Healthy",
                    },
                ],
                "workloads": [
                    {
                        "id": "dep-ledger",
                        "name": "ledger-worker",
                        "kind": "Deployment",
                        "namespace": "payments",
                        "appLabel": "ledger-worker",
                        "desiredReplicas": 2,
                        "readyReplicas": 2,
                        "image": "ghcr.io/acme/ledger-worker:v3.2.0",
                        "strategy": "RollingUpdate",
                        "configRefs": ["ledger-pg-cm"],
                        "secretRefs": ["ledger-db-creds"],
                        "pvcRefs": [],
                        "status": "Healthy",
                    },
                    {
                        "id": "dep-fraud",
                        "name": "fraud-scorer",
                        "kind": "Deployment",
                        "namespace": "payments",
                        "appLabel": "fraud-scorer",
                        "desiredReplicas": 2,
                        "readyReplicas": 2,
                        "image": "ghcr.io/acme/fraud-scorer:v1.9.4",
                        "strategy": "RollingUpdate",
                        "configRefs": ["fraud-model-cm"],
                        "secretRefs": [],
                        "pvcRefs": ["fraud-weights-pvc"],
                        "status": "Healthy",
                    },
                ],
                "pods": [
                    {
                        "id": "pod-ledger-1",
                        "name": "ledger-worker-5f9b8c7d4-2kx8p",
                        "namespace": "payments",
                        "appLabel": "ledger-worker",
                        "workloadId": "dep-ledger",
                        "nodeName": "ip-10-24-11-42.ec2.internal",
                        "ip": "10.24.11.190",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 259200,
                        "containers": ["ledger-engine"],
                        "cpuRequestMillicores": 400,
                        "cpuLimitMillicores": 1200,
                        "cpuCurrentMillicores": 382,
                        "memRequestMiB": 512,
                        "memLimitMiB": 1024,
                        "memCurrentMiB": 610,
                        "metricsHistory": _build_initial_history(382, 610, 60, 22),
                    },
                    {
                        "id": "pod-ledger-2",
                        "name": "ledger-worker-5f9b8c7d4-9qn4m",
                        "namespace": "payments",
                        "appLabel": "ledger-worker",
                        "workloadId": "dep-ledger",
                        "nodeName": "ip-10-24-18-91.ec2.internal",
                        "ip": "10.24.18.211",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 259200,
                        "containers": ["ledger-engine"],
                        "cpuRequestMillicores": 400,
                        "cpuLimitMillicores": 1200,
                        "cpuCurrentMillicores": 356,
                        "memRequestMiB": 512,
                        "memLimitMiB": 1024,
                        "memCurrentMiB": 588,
                        "metricsHistory": _build_initial_history(356, 588, 52, 20),
                    },
                    {
                        "id": "pod-fraud-1",
                        "name": "fraud-scorer-8c6d5b4f9-7pl2v",
                        "namespace": "payments",
                        "appLabel": "fraud-scorer",
                        "workloadId": "dep-fraud",
                        "nodeName": "ip-10-24-25-17.ec2.internal",
                        "ip": "10.24.25.140",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 172800,
                        "containers": ["onnx-runtime", "metrics-exporter"],
                        "cpuRequestMillicores": 1000,
                        "cpuLimitMillicores": 3000,
                        "cpuCurrentMillicores": 1420,
                        "memRequestMiB": 2048,
                        "memLimitMiB": 4096,
                        "memCurrentMiB": 2740,
                        "metricsHistory": _build_initial_history(1420, 2740, 220, 65),
                    },
                    {
                        "id": "pod-fraud-2",
                        "name": "fraud-scorer-8c6d5b4f9-4wx6s",
                        "namespace": "payments",
                        "appLabel": "fraud-scorer",
                        "workloadId": "dep-fraud",
                        "nodeName": "ip-10-24-25-17.ec2.internal",
                        "ip": "10.24.25.141",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 172800,
                        "containers": ["onnx-runtime", "metrics-exporter"],
                        "cpuRequestMillicores": 1000,
                        "cpuLimitMillicores": 3000,
                        "cpuCurrentMillicores": 1380,
                        "memRequestMiB": 2048,
                        "memLimitMiB": 4096,
                        "memCurrentMiB": 2680,
                        "metricsHistory": _build_initial_history(1380, 2680, 205, 60),
                    },
                ],
                "configs": [
                    {
                        "id": "cm-ledger-pg",
                        "name": "ledger-pg-cm",
                        "kind": "ConfigMap",
                        "namespace": "payments",
                        "summary": "PG_POOL_SIZE=25 · ISOLATION=SERIALIZABLE",
                        "status": "Healthy",
                    },
                    {
                        "id": "cm-fraud-model",
                        "name": "fraud-model-cm",
                        "kind": "ConfigMap",
                        "namespace": "payments",
                        "summary": "MODEL_REV=2026.11 · THRESHOLD=0.84",
                        "status": "Healthy",
                    },
                    {
                        "id": "sec-ledger-db",
                        "name": "ledger-db-creds",
                        "kind": "Secret",
                        "namespace": "payments",
                        "summary": "Opaque · rotated 12d ago",
                        "status": "Healthy",
                    },
                    {
                        "id": "pvc-fraud-weights",
                        "name": "fraud-weights-pvc",
                        "kind": "PVC",
                        "namespace": "payments",
                        "summary": "ebs-csi-ro · 20Gi Bound",
                        "status": "Healthy",
                    },
                ],
                "resourceQuota": {
                    "quotaNames": ["payments-pci-quota"],
                    "cpuQuotaMillicores": 6000,
                    "memQuotaMiB": 12288,
                    "podQuota": 12,
                    "pvcQuota": 5,
                    "storageQuotaGiB": 100.0,
                    "serviceQuota": 10,
                    "configMapQuota": 20,
                    "secretQuota": 20,
                },
            },
            "kube-system": {
                "name": "kube-system",
                "status": "Active",
                "ingresses": [],
                "services": [
                    {
                        "id": "svc-coredns",
                        "name": "kube-dns",
                        "namespace": "kube-system",
                        "type": "ClusterIP",
                        "clusterIp": "172.20.0.10",
                        "ports": ["53/UDP", "53/TCP", "9153/TCP"],
                        "selectorApp": "coredns",
                        "status": "Healthy",
                    }
                ],
                "workloads": [
                    {
                        "id": "dep-coredns",
                        "name": "coredns",
                        "kind": "Deployment",
                        "namespace": "kube-system",
                        "appLabel": "coredns",
                        "desiredReplicas": 2,
                        "readyReplicas": 2,
                        "image": "registry.k8s.io/coredns/coredns:v1.11.3",
                        "strategy": "RollingUpdate",
                        "configRefs": ["coredns-cm"],
                        "secretRefs": [],
                        "pvcRefs": [],
                        "status": "Healthy",
                    }
                ],
                "pods": [
                    {
                        "id": "pod-coredns-1",
                        "name": "coredns-7c9d5b8f6-5x2kp",
                        "namespace": "kube-system",
                        "appLabel": "coredns",
                        "workloadId": "dep-coredns",
                        "nodeName": "ip-10-24-11-42.ec2.internal",
                        "ip": "10.24.11.12",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 2419200,
                        "containers": ["coredns"],
                        "cpuRequestMillicores": 100,
                        "cpuLimitMillicores": 500,
                        "cpuCurrentMillicores": 64,
                        "memRequestMiB": 70,
                        "memLimitMiB": 256,
                        "memCurrentMiB": 108,
                        "metricsHistory": _build_initial_history(64, 108, 18, 8),
                    },
                    {
                        "id": "pod-coredns-2",
                        "name": "coredns-7c9d5b8f6-9m4tw",
                        "namespace": "kube-system",
                        "appLabel": "coredns",
                        "workloadId": "dep-coredns",
                        "nodeName": "ip-10-24-18-91.ec2.internal",
                        "ip": "10.24.18.14",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 2419200,
                        "containers": ["coredns"],
                        "cpuRequestMillicores": 100,
                        "cpuLimitMillicores": 500,
                        "cpuCurrentMillicores": 58,
                        "memRequestMiB": 70,
                        "memLimitMiB": 256,
                        "memCurrentMiB": 102,
                        "metricsHistory": _build_initial_history(58, 102, 16, 6),
                    },
                ],
                "configs": [
                    {
                        "id": "cm-coredns",
                        "name": "coredns-cm",
                        "kind": "ConfigMap",
                        "namespace": "kube-system",
                        "summary": "Corefile · forward . /etc/resolv.conf",
                        "status": "Healthy",
                    }
                ],
            },
        },
    }

    staging_cluster: Dict[str, Any] = {
        "id": "staging-eu-west-1",
        "name": "staging-eu-west-1",
        "contextName": "gke_acme-platform_europe-west1_staging-main",
        "provider": "GKE",
        "region": "europe-west1",
        "k8sVersion": "v1.31.1-gke.1400",
        "apiServerEndpoint": "https://34.76.192.18",
        "status": "Healthy",
        "nodes": [
            {
                "id": "node-stg-1",
                "name": "gke-staging-pool-8c42b1-7k2x",
                "role": "worker",
                "instanceType": "e2-standard-4",
                "zone": "europe-west1-b",
                "kubeletVersion": "v1.31.1",
                "status": "Ready",
                "cpuCapacityMillicores": 4000,
                "cpuUsedMillicores": 1420,
                "memCapacityMiB": 16384,
                "memUsedMiB": 6840,
                "podCount": 4,
            },
            {
                "id": "node-stg-2",
                "name": "gke-staging-pool-8c42b1-9p5m",
                "role": "worker",
                "instanceType": "e2-standard-4",
                "zone": "europe-west1-c",
                "kubeletVersion": "v1.31.1",
                "status": "Ready",
                "cpuCapacityMillicores": 4000,
                "cpuUsedMillicores": 1180,
                "memCapacityMiB": 16384,
                "memUsedMiB": 5420,
                "podCount": 3,
            },
        ],
        "namespaces": {
            "staging": {
                "name": "staging",
                "status": "Active",
                "ingresses": [
                    {
                        "id": "ing-stg-app",
                        "name": "staging-web-ingress",
                        "namespace": "staging",
                        "host": "staging.acmecloud.io",
                        "ingressClass": "gce",
                        "tls": True,
                        "targetServiceNames": ["web-frontend-svc", "catalog-api-svc"],
                        "status": "Healthy",
                    }
                ],
                "services": [
                    {
                        "id": "svc-stg-web",
                        "name": "web-frontend-svc",
                        "namespace": "staging",
                        "type": "LoadBalancer",
                        "clusterIp": "10.96.14.22",
                        "ports": ["80/TCP -> 3000"],
                        "selectorApp": "web-frontend",
                        "status": "Healthy",
                    },
                    {
                        "id": "svc-stg-cat",
                        "name": "catalog-api-svc",
                        "namespace": "staging",
                        "type": "ClusterIP",
                        "clusterIp": "10.96.81.55",
                        "ports": ["8080/TCP -> 8080"],
                        "selectorApp": "catalog-api",
                        "status": "Healthy",
                    },
                ],
                "workloads": [
                    {
                        "id": "dep-stg-web",
                        "name": "web-frontend",
                        "kind": "Deployment",
                        "namespace": "staging",
                        "appLabel": "web-frontend",
                        "desiredReplicas": 2,
                        "readyReplicas": 2,
                        "image": "ghcr.io/acme/web-frontend:v5.1.0-rc2",
                        "strategy": "RollingUpdate",
                        "configRefs": ["staging-env-cm"],
                        "secretRefs": [],
                        "pvcRefs": [],
                        "status": "Healthy",
                    },
                    {
                        "id": "dep-stg-cat",
                        "name": "catalog-api",
                        "kind": "Deployment",
                        "namespace": "staging",
                        "appLabel": "catalog-api",
                        "desiredReplicas": 2,
                        "readyReplicas": 2,
                        "image": "ghcr.io/acme/catalog-api:v2.4.0-canary",
                        "strategy": "RollingUpdate",
                        "configRefs": ["staging-env-cm"],
                        "secretRefs": ["catalog-db-secret"],
                        "pvcRefs": [],
                        "status": "Healthy",
                    },
                ],
                "pods": [
                    {
                        "id": "pod-stg-web-1",
                        "name": "web-frontend-6f8d4c9b2-3k9xp",
                        "namespace": "staging",
                        "appLabel": "web-frontend",
                        "workloadId": "dep-stg-web",
                        "nodeName": "gke-staging-pool-8c42b1-7k2x",
                        "ip": "10.48.1.24",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 64200,
                        "containers": ["nextjs-app"],
                        "cpuRequestMillicores": 150,
                        "cpuLimitMillicores": 500,
                        "cpuCurrentMillicores": 112,
                        "memRequestMiB": 256,
                        "memLimitMiB": 512,
                        "memCurrentMiB": 310,
                        "metricsHistory": _build_initial_history(112, 310, 32, 16),
                    },
                    {
                        "id": "pod-stg-web-2",
                        "name": "web-frontend-6f8d4c9b2-8n2ql",
                        "namespace": "staging",
                        "appLabel": "web-frontend",
                        "workloadId": "dep-stg-web",
                        "nodeName": "gke-staging-pool-8c42b1-9p5m",
                        "ip": "10.48.2.19",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 64200,
                        "containers": ["nextjs-app"],
                        "cpuRequestMillicores": 150,
                        "cpuLimitMillicores": 500,
                        "cpuCurrentMillicores": 98,
                        "memRequestMiB": 256,
                        "memLimitMiB": 512,
                        "memCurrentMiB": 294,
                        "metricsHistory": _build_initial_history(98, 294, 28, 14),
                    },
                    {
                        "id": "pod-stg-cat-1",
                        "name": "catalog-api-5d7c9f8b4-4m7rt",
                        "namespace": "staging",
                        "appLabel": "catalog-api",
                        "workloadId": "dep-stg-cat",
                        "nodeName": "gke-staging-pool-8c42b1-7k2x",
                        "ip": "10.48.1.48",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 43200,
                        "containers": ["catalog-go", "cloudsql-proxy"],
                        "cpuRequestMillicores": 250,
                        "cpuLimitMillicores": 1000,
                        "cpuCurrentMillicores": 245,
                        "memRequestMiB": 256,
                        "memLimitMiB": 1024,
                        "memCurrentMiB": 440,
                        "metricsHistory": _build_initial_history(245, 440, 48, 22),
                    },
                    {
                        "id": "pod-stg-cat-2",
                        "name": "catalog-api-5d7c9f8b4-6w1zn",
                        "namespace": "staging",
                        "appLabel": "catalog-api",
                        "workloadId": "dep-stg-cat",
                        "nodeName": "gke-staging-pool-8c42b1-9p5m",
                        "ip": "10.48.2.52",
                        "status": "Running",
                        "restarts": 1,
                        "ageSeconds": 43200,
                        "containers": ["catalog-go", "cloudsql-proxy"],
                        "cpuRequestMillicores": 250,
                        "cpuLimitMillicores": 1000,
                        "cpuCurrentMillicores": 230,
                        "memRequestMiB": 256,
                        "memLimitMiB": 1024,
                        "memCurrentMiB": 428,
                        "metricsHistory": _build_initial_history(230, 428, 44, 18),
                    },
                ],
                "configs": [
                    {
                        "id": "cm-stg-env",
                        "name": "staging-env-cm",
                        "kind": "ConfigMap",
                        "namespace": "staging",
                        "summary": "LOG_LEVEL=debug · FEATURE_NEW_SEARCH=true",
                        "status": "Healthy",
                    },
                    {
                        "id": "sec-stg-cat-db",
                        "name": "catalog-db-secret",
                        "kind": "Secret",
                        "namespace": "staging",
                        "summary": "Opaque · Postgres connection URI",
                        "status": "Healthy",
                    },
                ],
                "resourceQuota": {
                    "quotaNames": ["staging-team-quota"],
                    "cpuQuotaMillicores": 4000,
                    "memQuotaMiB": 8192,
                    "podQuota": 16,
                    "pvcQuota": 6,
                    "storageQuotaGiB": 100.0,
                    "serviceQuota": 10,
                    "configMapQuota": 25,
                    "secretQuota": 20,
                },
            },
            "ml-inference": {
                "name": "ml-inference",
                "status": "Active",
                "ingresses": [],
                "services": [
                    {
                        "id": "svc-embed",
                        "name": "embedding-vllm-svc",
                        "namespace": "ml-inference",
                        "type": "ClusterIP",
                        "clusterIp": "10.96.204.11",
                        "ports": ["8000/TCP -> 8000"],
                        "selectorApp": "embedding-vllm",
                        "status": "Healthy",
                    }
                ],
                "workloads": [
                    {
                        "id": "dep-embed",
                        "name": "embedding-vllm",
                        "kind": "Deployment",
                        "namespace": "ml-inference",
                        "appLabel": "embedding-vllm",
                        "desiredReplicas": 2,
                        "readyReplicas": 2,
                        "image": "vllm/vllm-openai:v0.6.4",
                        "strategy": "Recreate",
                        "configRefs": ["vllm-model-cm"],
                        "secretRefs": [],
                        "pvcRefs": ["hf-cache-pvc"],
                        "status": "Healthy",
                    }
                ],
                "pods": [
                    {
                        "id": "pod-embed-1",
                        "name": "embedding-vllm-7b6c4d9f2-2x8kp",
                        "namespace": "ml-inference",
                        "appLabel": "embedding-vllm",
                        "workloadId": "dep-embed",
                        "nodeName": "gke-staging-pool-8c42b1-7k2x",
                        "ip": "10.48.1.91",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 18500,
                        "containers": ["vllm-worker"],
                        "cpuRequestMillicores": 1000,
                        "cpuLimitMillicores": 2000,
                        "cpuCurrentMillicores": 1180,
                        "memRequestMiB": 2048,
                        "memLimitMiB": 4096,
                        "memCurrentMiB": 3120,
                        "metricsHistory": _build_initial_history(1180, 3120, 160, 45),
                    },
                    {
                        "id": "pod-embed-2",
                        "name": "embedding-vllm-7b6c4d9f2-9v4mn",
                        "namespace": "ml-inference",
                        "appLabel": "embedding-vllm",
                        "workloadId": "dep-embed",
                        "nodeName": "gke-staging-pool-8c42b1-9p5m",
                        "ip": "10.48.2.84",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 18500,
                        "containers": ["vllm-worker"],
                        "cpuRequestMillicores": 1000,
                        "cpuLimitMillicores": 2000,
                        "cpuCurrentMillicores": 1090,
                        "memRequestMiB": 2048,
                        "memLimitMiB": 4096,
                        "memCurrentMiB": 2980,
                        "metricsHistory": _build_initial_history(1090, 2980, 140, 40),
                    },
                ],
                "configs": [
                    {
                        "id": "cm-vllm",
                        "name": "vllm-model-cm",
                        "kind": "ConfigMap",
                        "namespace": "ml-inference",
                        "summary": "MODEL=bge-large-en-v1.5 · MAX_LEN=512",
                        "status": "Healthy",
                    },
                    {
                        "id": "pvc-hf-cache",
                        "name": "hf-cache-pvc",
                        "kind": "PVC",
                        "namespace": "ml-inference",
                        "summary": "pd-ssd · 100Gi Bound",
                        "status": "Healthy",
                    },
                ],
                "resourceQuota": {
                    "quotaNames": ["ml-inference-quota"],
                    "cpuQuotaMillicores": 4000,
                    "memQuotaMiB": 10240,
                    "podQuota": 8,
                    "pvcQuota": 4,
                    "storageQuotaGiB": 250.0,
                    "serviceQuota": 6,
                    "configMapQuota": 15,
                    "secretQuota": 10,
                },
            },
        },
    }

    dev_cluster: Dict[str, Any] = {
        "id": "dev-local-kind",
        "name": "dev-local-kind",
        "contextName": "kind-local-sandbox",
        "provider": "BareMetal",
        "region": "local-workstation",
        "k8sVersion": "v1.32.0",
        "apiServerEndpoint": "https://127.0.0.1:6443",
        "status": "Healthy",
        "nodes": [
            {
                "id": "node-dev-cp",
                "name": "kind-control-plane",
                "role": "control-plane",
                "instanceType": "docker-node",
                "zone": "local",
                "kubeletVersion": "v1.32.0",
                "status": "Ready",
                "cpuCapacityMillicores": 4000,
                "cpuUsedMillicores": 920,
                "memCapacityMiB": 8192,
                "memUsedMiB": 3240,
                "podCount": 3,
            }
        ],
        "namespaces": {
            "default": {
                "name": "default",
                "status": "Active",
                "ingresses": [
                    {
                        "id": "ing-dev-local",
                        "name": "local-dev-ingress",
                        "namespace": "default",
                        "host": "localhost:8080",
                        "ingressClass": "nginx",
                        "tls": False,
                        "targetServiceNames": ["orders-mock-svc"],
                        "status": "Healthy",
                    }
                ],
                "services": [
                    {
                        "id": "svc-dev-orders",
                        "name": "orders-mock-svc",
                        "namespace": "default",
                        "type": "NodePort",
                        "clusterIp": "10.96.42.17",
                        "ports": ["8080/TCP -> 30080"],
                        "selectorApp": "orders-mock",
                        "status": "Healthy",
                    }
                ],
                "workloads": [
                    {
                        "id": "dep-dev-orders",
                        "name": "orders-mock",
                        "kind": "Deployment",
                        "namespace": "default",
                        "appLabel": "orders-mock",
                        "desiredReplicas": 2,
                        "readyReplicas": 1,
                        "image": "localhost:5000/orders-mock:dev",
                        "strategy": "RollingUpdate",
                        "configRefs": ["dev-seed-cm"],
                        "secretRefs": [],
                        "pvcRefs": [],
                        "status": "Pending",
                    }
                ],
                "pods": [
                    {
                        "id": "pod-dev-orders-1",
                        "name": "orders-mock-5c8b7f9d4-2k4lm",
                        "namespace": "default",
                        "appLabel": "orders-mock",
                        "workloadId": "dep-dev-orders",
                        "nodeName": "kind-control-plane",
                        "ip": "10.244.0.18",
                        "status": "Running",
                        "restarts": 0,
                        "ageSeconds": 4200,
                        "containers": ["orders-dev"],
                        "cpuRequestMillicores": 100,
                        "cpuLimitMillicores": 500,
                        "cpuCurrentMillicores": 88,
                        "memRequestMiB": 128,
                        "memLimitMiB": 512,
                        "memCurrentMiB": 164,
                        "metricsHistory": _build_initial_history(88, 164, 24, 12),
                    },
                    {
                        "id": "pod-dev-orders-2",
                        "name": "orders-mock-5c8b7f9d4-8q7np",
                        "namespace": "default",
                        "appLabel": "orders-mock",
                        "workloadId": "dep-dev-orders",
                        "nodeName": "kind-control-plane",
                        "ip": "Pending",
                        "status": "Pending",
                        "restarts": 0,
                        "ageSeconds": 190,
                        "containers": ["orders-dev"],
                        "cpuRequestMillicores": 100,
                        "cpuLimitMillicores": 500,
                        "cpuCurrentMillicores": 0,
                        "memRequestMiB": 128,
                        "memLimitMiB": 512,
                        "memCurrentMiB": 0,
                        "metricsHistory": _build_initial_history(0, 0, 0, 0),
                        "lastEvent": "Waiting for container image pull localhost:5000/orders-mock:dev",
                    },
                ],
                "configs": [
                    {
                        "id": "cm-dev-seed",
                        "name": "dev-seed-cm",
                        "kind": "ConfigMap",
                        "namespace": "default",
                        "summary": "SEED_COUNT=50 · MOCK_LATENCY_MS=35",
                        "status": "Healthy",
                    }
                ],
                "resourceQuota": {
                    "quotaNames": ["sandbox-dev-quota"],
                    "cpuQuotaMillicores": 2000,
                    "memQuotaMiB": 4096,
                    "podQuota": 10,
                    "pvcQuota": 4,
                    "storageQuotaGiB": 50.0,
                    "serviceQuota": 8,
                    "configMapQuota": 15,
                    "secretQuota": 15,
                },
            }
        },
    }

    return {
        prod_cluster["id"]: prod_cluster,
        staging_cluster["id"]: staging_cluster,
        dev_cluster["id"]: dev_cluster,
    }


class FallbackClusterStore:
    """In-memory multi-cluster store used only when no kubeconfig/in-cluster API is available."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.clusters: Dict[str, Dict[str, Any]] = _create_initial_clusters()
        self.pod_logs: Dict[str, List[Dict[str, Any]]] = {}
        self._seq = 1
        self._seed_initial_logs()
        for cluster in self.clusters.values():
            self._recompute_namespace_quotas(cluster)

    def get_cluster_ids(self) -> List[str]:
        with self._lock:
            return list(self.clusters.keys())

    def _recompute_namespace_quotas(self, cluster: Dict[str, Any]) -> None:
        cpu_cap = sum(int(n.get("cpuCapacityMillicores") or 0) for n in cluster.get("nodes", []))
        mem_cap = sum(int(n.get("memCapacityMiB") or 0) for n in cluster.get("nodes", []))
        for ns in cluster.get("namespaces", {}).values():
            ns["quotaUsage"] = build_namespace_quota_usage(
                pods=ns.get("pods", []),
                workloads=ns.get("workloads", []),
                services=ns.get("services", []),
                configs=ns.get("configs", []),
                cpu_capacity_millicores=cpu_cap,
                mem_capacity_mib=mem_cap,
                preset_quota=ns.get("resourceQuota"),
            )

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{int(datetime.now(timezone.utc).timestamp() * 1000)}-{self._seq}"

    def _seed_initial_logs(self) -> None:
        for cluster in self.clusters.values():
            for ns in cluster["namespaces"].values():
                for pod in ns["pods"]:
                    self.pod_logs[pod["id"]] = self._generate_seed_logs(pod)

    def _generate_seed_logs(self, pod: Dict[str, Any]) -> List[Dict[str, Any]]:
        main_container = (pod.get("containers") or ["app"])[0]
        status = pod["status"]
        if status == "CrashLoopBackOff":
            return [
                {
                    "id": self._next_id("log"),
                    "timestamp": _iso_now_offset(45),
                    "level": "INFO",
                    "container": main_container,
                    "message": f"Starting {pod['appLabel']} worker pool (concurrency=16, heapLimit=1536Mi)",
                },
                {
                    "id": self._next_id("log"),
                    "timestamp": _iso_now_offset(38),
                    "level": "INFO",
                    "container": main_container,
                    "message": "Connected to session-redis-svc:6379 (latency=1.4ms)",
                },
                {
                    "id": self._next_id("log"),
                    "timestamp": _iso_now_offset(24),
                    "level": "WARN",
                    "container": main_container,
                    "message": "High heap allocation detected during batch cart reconciliation: 1412Mi / 1536Mi (91.9%)",
                },
                {
                    "id": self._next_id("log"),
                    "timestamp": _iso_now_offset(16),
                    "level": "ERROR",
                    "container": main_container,
                    "message": "FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory (exit code 137)",
                },
                {
                    "id": self._next_id("log"),
                    "timestamp": _iso_now_offset(8),
                    "level": "WARN",
                    "container": "istio-proxy",
                    "message": f"Upstream health check failed on 127.0.0.1:8080: connection refused (BackOff restart #{pod['restarts']})",
                },
            ]
        if status == "Pending":
            return [
                {
                    "id": self._next_id("log"),
                    "timestamp": _iso_now_offset(30),
                    "level": "WARN",
                    "container": main_container,
                    "message": f"Pod scheduled on {pod['nodeName']}; pulling image...",
                },
                {
                    "id": self._next_id("log"),
                    "timestamp": _iso_now_offset(12),
                    "level": "WARN",
                    "container": main_container,
                    "message": "Waiting for registry response from localhost:5000/orders-mock:dev",
                },
            ]
        entries = [
            {
                "id": self._next_id("log"),
                "timestamp": _iso_now_offset(42),
                "level": "INFO",
                "container": main_container,
                "message": f"HTTP/gRPC server listening on :8080 (TLS=enabled, podIP={pod['ip']})",
            },
            {
                "id": self._next_id("log"),
                "timestamp": _iso_now_offset(28),
                "level": "INFO",
                "container": main_container,
                "message": "Readiness probe /healthz passed (200 OK in 2.1ms)",
            },
            {
                "id": self._next_id("log"),
                "timestamp": _iso_now_offset(14),
                "level": "INFO",
                "container": main_container,
                "message": "Processed 142 requests in window p95=18.4ms p99=41.2ms errors=0",
            },
        ]
        if len(pod.get("containers", [])) > 1:
            entries.append(
                {
                    "id": self._next_id("log"),
                    "timestamp": _iso_now_offset(9),
                    "level": "DEBUG",
                    "container": pod["containers"][1],
                    "message": "Sidecar telemetry flush completed (spans=384, bytes=48120)",
                }
            )
        return entries

    def tick(self) -> None:
        with self._lock:
            self._tick_locked()

    def _tick_locked(self) -> None:
        now_iso = _iso_now()
        for cluster in self.clusters.values():
            for ns in cluster["namespaces"].values():
                for pod in ns["pods"]:
                    pod["ageSeconds"] += 2
                    next_cpu = pod["cpuCurrentMillicores"]
                    next_mem = pod["memCurrentMiB"]
                    rx = 0
                    tx = 0

                    if pod["status"] == "Running":
                        cpu_delta = round((random.random() - 0.48) * max(12, pod["cpuRequestMillicores"] * 0.14))
                        mem_delta = round((random.random() - 0.48) * 14)
                        next_cpu = max(
                            10,
                            min(round(pod["cpuLimitMillicores"] * 0.92), pod["cpuCurrentMillicores"] + cpu_delta),
                        )
                        next_mem = max(
                            48,
                            min(round(pod["memLimitMiB"] * 0.92), pod["memCurrentMiB"] + mem_delta),
                        )
                        rx = round(90 + random.random() * 240)
                        tx = round(70 + random.random() * 190)
                    elif pod["status"] == "CrashLoopBackOff":
                        next_cpu = round(18 + random.random() * 42)
                        next_mem = min(
                            pod["memLimitMiB"],
                            max(1200, pod["memCurrentMiB"] + round((random.random() - 0.3) * 35)),
                        )
                        rx = round(4 + random.random() * 16)
                        tx = round(2 + random.random() * 8)

                    pod["cpuCurrentMillicores"] = next_cpu
                    pod["memCurrentMiB"] = next_mem
                    hist = pod["metricsHistory"]
                    hist.append(
                        {
                            "timestamp": now_iso,
                            "cpuMillicores": next_cpu,
                            "memMiB": next_mem,
                            "networkRxKBps": rx,
                            "networkTxKBps": tx,
                        }
                    )
                    if len(hist) > 36:
                        del hist[:-36]

                    if random.random() < 0.9:
                        logs = self.pod_logs.setdefault(pod["id"], [])
                        container = (pod.get("containers") or ["app"])[0]
                        if pod["status"] == "CrashLoopBackOff":
                            logs.append(
                                {
                                    "id": self._next_id("log"),
                                    "timestamp": now_iso,
                                    "level": "ERROR" if random.random() < 0.65 else "WARN",
                                    "container": container,
                                    "message": (
                                        f"OOMKiller warning: rss={next_mem}Mi approaching cgroup memory.limit_in_bytes={pod['memLimitMiB']}Mi"
                                        if random.random() < 0.5
                                        else f"Container {container} exited with code 137; kubelet scheduling backoff restart"
                                    ),
                                }
                            )
                        elif pod["status"] == "Pending":
                            logs.append(
                                {
                                    "id": self._next_id("log"),
                                    "timestamp": now_iso,
                                    "level": "WARN",
                                    "container": container,
                                    "message": f"Back-off pulling image or waiting for scheduler slot on {pod['nodeName']}",
                                }
                            )
                        else:
                            latency = f"{8 + random.random() * 28:.1f}"
                            rps = round(35 + random.random() * 120)
                            sidecar = len(pod.get("containers", [])) > 1 and random.random() < 0.25
                            logs.append(
                                {
                                    "id": self._next_id("log"),
                                    "timestamp": now_iso,
                                    "level": "WARN" if random.random() < 0.08 else "INFO",
                                    "container": pod["containers"][1] if sidecar else container,
                                    "message": (
                                        f"Exported {round(120 + random.random() * 200)} spans to otel-collector (0 dropped)"
                                        if sidecar
                                        else f"GET /v1/healthz 200 · req/s={rps} · p95={latency}ms · rss={next_mem}Mi"
                                    ),
                                }
                            )
                        if len(logs) > 180:
                            del logs[:-180]

            for node in cluster["nodes"]:
                pod_count = 0
                cpu_used = 0
                mem_used = 0
                for ns in cluster["namespaces"].values():
                    for p in ns["pods"]:
                        if p["nodeName"] == node["name"]:
                            pod_count += 1
                            cpu_used += p["cpuCurrentMillicores"]
                            mem_used += p["memCurrentMiB"]
                node["podCount"] = pod_count
                node["cpuUsedMillicores"] = min(node["cpuCapacityMillicores"], cpu_used + 450)
                node["memUsedMiB"] = min(node["memCapacityMiB"], mem_used + 1800)
            self._recompute_namespace_quotas(cluster)

    def get_cluster_summaries(self) -> List[Dict[str, Any]]:
        with self._lock:
            result: List[Dict[str, Any]] = []
            for c in self.clusters.values():
                namespaces = list(c["namespaces"].keys())
                ns_pod_counts = {ns_name: len(ns_obj["pods"]) for ns_name, ns_obj in c["namespaces"].items()}
                pod_count = sum(ns_pod_counts.values())
                result.append(
                    {
                        "id": c["id"],
                        "name": c["name"],
                        "contextName": c["contextName"],
                        "provider": c["provider"],
                        "region": c["region"],
                        "k8sVersion": c["k8sVersion"],
                        "status": c["status"],
                        "namespaces": namespaces,
                        "namespacePodCounts": ns_pod_counts,
                        "nodeCount": len(c["nodes"]),
                        "podCount": pod_count,
                    }
                )
            return result

    def get_cluster_state(self, cluster_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            cluster = self.clusters.get(cluster_id)
            return copy.deepcopy(cluster) if cluster is not None else None

    def get_namespace_snapshot(self, cluster_id: str, namespace: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            cluster = self.clusters.get(cluster_id)
            if not cluster:
                return None
            ns = cluster["namespaces"].get(namespace)
            return copy.deepcopy(ns) if ns is not None else None

    def get_pod_by_id(self, cluster_id: str, namespace: str, pod_name_or_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            cluster = self.clusters.get(cluster_id)
            if not cluster:
                return None
            ns = cluster["namespaces"].get(namespace)
            if not ns:
                return None
            pod = next((p for p in ns["pods"] if p["id"] == pod_name_or_id or p["name"] == pod_name_or_id), None)
            return copy.deepcopy(pod) if pod is not None else None

    def get_pod_logs(self, pod_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self.pod_logs.get(pod_id, []))

    def _refresh_cluster_health(self, cluster: Dict[str, Any]) -> None:
        degraded = False
        for ns in cluster["namespaces"].values():
            for w in ns["workloads"]:
                w_pods = [p for p in ns["pods"] if p["workloadId"] == w["id"]]
                ready_count = sum(1 for p in w_pods if p["status"] == "Running")
                w["readyReplicas"] = ready_count
                if ready_count == w["desiredReplicas"] and w["desiredReplicas"] > 0:
                    w["status"] = "Healthy"
                elif ready_count == 0 and w["desiredReplicas"] > 0:
                    w["status"] = "Pending"
                    degraded = True
                else:
                    w["status"] = "Degraded"
                    degraded = True
                for svc in ns["services"]:
                    if svc["selectorApp"] == w["appLabel"]:
                        svc["status"] = w["status"]
            if any(p["status"] in ("CrashLoopBackOff", "Pending") for p in ns["pods"]):
                degraded = True
        self._recompute_namespace_quotas(cluster)
        cluster["status"] = "Degraded" if degraded else "Healthy"

    def scale_workload(self, cluster_id: str, namespace: str, workload_name: str, replicas: int) -> Dict[str, Any]:
        with self._lock:
            return self._scale_workload_locked(cluster_id, namespace, workload_name, replicas)

    def _scale_workload_locked(self, cluster_id: str, namespace: str, workload_name: str, replicas: int) -> Dict[str, Any]:
        cluster = self.clusters.get(cluster_id)
        ns = cluster["namespaces"].get(namespace) if cluster else None
        if not cluster or not ns:
            return {"ok": False, "error": f"Namespace {namespace} not found in {cluster_id}"}
        workload = next((w for w in ns["workloads"] if w["name"] == workload_name or w["id"] == workload_name), None)
        if not workload:
            return {"ok": False, "error": f"Workload {workload_name} not found in {namespace}"}

        target = max(0, min(12, round(replicas)))
        existing = [p for p in ns["pods"] if p["workloadId"] == workload["id"]]
        diff = target - len(existing)
        if diff > 0:
            tpl = existing[0] if existing else {}
            base_cpu = tpl.get("cpuRequestMillicores", 250)
            lim_cpu = tpl.get("cpuLimitMillicores", 1000)
            base_mem = tpl.get("memRequestMiB", 256)
            lim_mem = tpl.get("memLimitMiB", 1024)
            containers = list(tpl.get("containers", [workload["appLabel"]]))
            for i in range(diff):
                node = cluster["nodes"][(len(existing) + i) % len(cluster["nodes"])]
                pod_id = self._next_id(f"pod-{workload['appLabel']}")
                pod_name = (
                    f"{workload['name']}-{len(existing) + i}"
                    if workload["kind"] == "StatefulSet"
                    else f"{workload['name']}-{_rand_suffix(8)}-{_rand_suffix(5)}"
                )
                new_pod = {
                    "id": pod_id,
                    "name": pod_name,
                    "namespace": namespace,
                    "appLabel": workload["appLabel"],
                    "workloadId": workload["id"],
                    "nodeName": node["name"],
                    "ip": f"10.24.{11 + i}.{random.randint(40, 229)}",
                    "status": "Running",
                    "restarts": 0,
                    "ageSeconds": 1,
                    "containers": containers,
                    "cpuRequestMillicores": base_cpu,
                    "cpuLimitMillicores": lim_cpu,
                    "cpuCurrentMillicores": round(base_cpu * 0.9),
                    "memRequestMiB": base_mem,
                    "memLimitMiB": lim_mem,
                    "memCurrentMiB": round(base_mem * 1.15),
                    "metricsHistory": _build_initial_history(round(base_cpu * 0.9), round(base_mem * 1.15), 40, 18, 12),
                }
                ns["pods"].append(new_pod)
                self.pod_logs[pod_id] = [
                    {
                        "id": self._next_id("log"),
                        "timestamp": _iso_now(),
                        "level": "INFO",
                        "container": containers[0] if containers else "app",
                        "message": f"Scaled replica {pod_name} started on {node['name']} ({workload['image']})",
                    }
                ]
        elif diff < 0:
            to_remove = {p["id"] for p in existing[diff:]}
            ns["pods"] = [p for p in ns["pods"] if p["id"] not in to_remove]
            for pid in to_remove:
                self.pod_logs.pop(pid, None)

        workload["desiredReplicas"] = target
        self._refresh_cluster_health(cluster)
        return {
            "ok": True,
            "workload": workload["name"],
            "desiredReplicas": workload["desiredReplicas"],
            "readyReplicas": workload["readyReplicas"],
            "status": workload["status"],
        }

    def restart_pod(self, cluster_id: str, namespace: str, pod_name_or_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            return self._restart_pod_locked(cluster_id, namespace, pod_name_or_id, reason)

    def _restart_pod_locked(self, cluster_id: str, namespace: str, pod_name_or_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        cluster = self.clusters.get(cluster_id)
        ns = cluster["namespaces"].get(namespace) if cluster else None
        if not cluster or not ns:
            return {"ok": False, "error": f"Namespace {namespace} not found"}
        pod = next((p for p in ns["pods"] if p["name"] == pod_name_or_id or p["id"] == pod_name_or_id), None)
        if not pod:
            return {"ok": False, "error": f"Pod {pod_name_or_id} not found in {namespace}"}

        pod["status"] = "Running"
        pod["ageSeconds"] = 1
        pod["restarts"] += 1
        pod["cpuCurrentMillicores"] = round(pod["cpuRequestMillicores"] * 0.85)
        pod["memCurrentMiB"] = round(pod["memRequestMiB"] * 1.1)
        pod["lastEvent"] = f"Restarted via MCP ({reason})" if reason else "Restarted via MCP controller"

        self.pod_logs.setdefault(pod["id"], []).append(
            {
                "id": self._next_id("log"),
                "timestamp": _iso_now(),
                "level": "INFO",
                "container": (pod.get("containers") or ["app"])[0],
                "message": f"Pod gracefully restarted via MCP ({reason or 'operator request'}). Health check /healthz 200 OK.",
            }
        )
        self._refresh_cluster_health(cluster)
        return {
            "ok": True,
            "podName": pod["name"],
            "status": pod["status"],
            "restarts": pod["restarts"],
        }

    def delete_pod(self, cluster_id: str, namespace: str, pod_name_or_id: str, force_replace: bool = True) -> Dict[str, Any]:
        with self._lock:
            return self._delete_pod_locked(cluster_id, namespace, pod_name_or_id, force_replace)

    def _delete_pod_locked(self, cluster_id: str, namespace: str, pod_name_or_id: str, force_replace: bool = True) -> Dict[str, Any]:
        cluster = self.clusters.get(cluster_id)
        ns = cluster["namespaces"].get(namespace) if cluster else None
        if not cluster or not ns:
            return {"ok": False, "error": f"Namespace {namespace} not found"}
        idx = next((i for i, p in enumerate(ns["pods"]) if p["name"] == pod_name_or_id or p["id"] == pod_name_or_id), -1)
        if idx == -1:
            return {"ok": False, "error": f"Pod {pod_name_or_id} not found in {namespace}"}

        old_pod = ns["pods"].pop(idx)
        self.pod_logs.pop(old_pod["id"], None)
        workload = next((w for w in ns["workloads"] if w["id"] == old_pod["workloadId"]), None)

        replacement_name = None
        if force_replace and workload:
            current_count = sum(1 for p in ns["pods"] if p["workloadId"] == workload["id"])
            if current_count < workload["desiredReplicas"]:
                node = random.choice(cluster["nodes"])
                pod_id = self._next_id(f"pod-{workload['appLabel']}")
                pod_name = f"{workload['name']}-{_rand_suffix(8)}-{_rand_suffix(5)}"
                new_pod = {
                    **old_pod,
                    "id": pod_id,
                    "name": pod_name,
                    "nodeName": node["name"],
                    "ip": f"10.24.{random.randint(10, 29)}.{random.randint(20, 219)}",
                    "status": "Running",
                    "restarts": 0,
                    "ageSeconds": 1,
                    "cpuCurrentMillicores": round(old_pod["cpuRequestMillicores"] * 0.9),
                    "memCurrentMiB": round(old_pod["memRequestMiB"] * 1.15),
                    "metricsHistory": _build_initial_history(
                        round(old_pod["cpuRequestMillicores"] * 0.9),
                        round(old_pod["memRequestMiB"] * 1.15),
                        45,
                        20,
                        10,
                    ),
                    "lastEvent": f"Recreated by ReplicaSet after deletion of {old_pod['name']}",
                }
                ns["pods"].append(new_pod)
                self.pod_logs[pod_id] = [
                    {
                        "id": self._next_id("log"),
                        "timestamp": _iso_now(),
                        "level": "INFO",
                        "container": (new_pod.get("containers") or ["app"])[0],
                        "message": f"Recreated pod {pod_name} on {node['name']} after {old_pod['name']} was deleted",
                    }
                ]
                replacement_name = pod_name

        self._refresh_cluster_health(cluster)
        return {
            "ok": True,
            "deletedPod": old_pod["name"],
            "replacementPod": replacement_name,
        }

    def update_workload_image(self, cluster_id: str, namespace: str, workload_name: str, new_image: str) -> Dict[str, Any]:
        with self._lock:
            return self._update_workload_image_locked(cluster_id, namespace, workload_name, new_image)

    def _update_workload_image_locked(self, cluster_id: str, namespace: str, workload_name: str, new_image: str) -> Dict[str, Any]:
        cluster = self.clusters.get(cluster_id)
        ns = cluster["namespaces"].get(namespace) if cluster else None
        if not cluster or not ns:
            return {"ok": False, "error": f"Namespace {namespace} not found"}
        workload = next((w for w in ns["workloads"] if w["name"] == workload_name or w["id"] == workload_name), None)
        if not workload:
            return {"ok": False, "error": f"Workload {workload_name} not found"}

        prev_image = workload["image"]
        workload["image"] = new_image
        for pod in [p for p in ns["pods"] if p["workloadId"] == workload["id"]]:
            pod["status"] = "Running"
            pod["ageSeconds"] = 1
            pod["lastEvent"] = f"Rolling update to {new_image}"
            self.pod_logs.setdefault(pod["id"], []).append(
                {
                    "id": self._next_id("log"),
                    "timestamp": _iso_now(),
                    "level": "INFO",
                    "container": (pod.get("containers") or ["app"])[0],
                    "message": f"Rolled out new container image {new_image} (previous: {prev_image})",
                }
            )
        self._refresh_cluster_health(cluster)
        return {
            "ok": True,
            "workload": workload["name"],
            "previousImage": prev_image,
            "newImage": new_image,
        }
