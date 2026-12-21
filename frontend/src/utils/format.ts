import type {
  K8sClusterState,
  ResourceKind,
  ResourceStatus,
  TopologyEdge,
  TopologyNode,
} from '../types/k8s';

export function formatAge(seconds: number): string {
  if (seconds < 60) return `${seconds}s`;
  const mins = Math.floor(seconds / 60);
  if (mins < 60) return `${mins}m`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ${mins % 60}m`;
  const days = Math.floor(hours / 24);
  return `${days}d ${hours % 24}h`;
}

export function formatTimeShort(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString([], {
      hour12: false,
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  } catch {
    return iso;
  }
}

export function getStatusTone(status: ResourceStatus): {
  textClass: string;
  dotClass: string;
  strokeHex: string;
} {
  switch (status) {
    case 'Running':
    case 'Healthy':
    case 'Ready':
      return {
        textClass: 'text-emerald-700 dark:text-emerald-400',
        dotClass: 'bg-emerald-600 dark:bg-emerald-400',
        strokeHex: '#059669',
      };
    case 'Pending':
    case 'Degraded':
    case 'SchedulingDisabled':
      return {
        textClass: 'text-amber-700 dark:text-amber-400',
        dotClass: 'bg-amber-600 dark:bg-amber-400',
        strokeHex: '#D97706',
      };
    case 'CrashLoopBackOff':
    case 'Terminating':
      return {
        textClass: 'text-rose-700 dark:text-rose-400',
        dotClass: 'bg-rose-600 dark:bg-rose-400',
        strokeHex: '#E11D48',
      };
    default:
      return {
        textClass: 'text-slate-600 dark:text-slate-400',
        dotClass: 'bg-slate-500 dark:bg-slate-400',
        strokeHex: '#64748B',
      };
  }
}

function matchesSelector(
  selector: Record<string, string> | undefined,
  labels: Record<string, string> | undefined
): boolean {
  if (!selector || !labels) return false;
  const entries = Object.entries(selector);
  if (entries.length === 0) return false;
  return entries.every(([k, v]) => labels[k] === v);
}

function formatSelectorLabel(
  selector: Record<string, string> | undefined,
  selectorApp: string
): string {
  const entries = Object.entries(selector ?? {});
  if (entries.length === 0) return `app=${selectorApp}`;
  return entries.map(([k, v]) => `${k}=${v}`).join(', ');
}

function getStatusSeverityRank(status: ResourceStatus): number {
  switch (status) {
    case 'CrashLoopBackOff':
    case 'Terminating':
      return 0;
    case 'Pending':
    case 'Degraded':
    case 'SchedulingDisabled':
      return 1;
    default:
      return 2;
  }
}

export function buildTopologyGraph(
  cluster: K8sClusterState,
  namespaceName: string,
  options: { showNodes: boolean; showConfigs: boolean; showPvcs?: boolean }
): { nodes: TopologyNode[]; edges: TopologyEdge[] } {
  const showPvcs = options.showPvcs ?? true;
  const ns = cluster.namespaces[namespaceName];
  if (!ns) return { nodes: [], edges: [] };

  const nodes: TopologyNode[] = [];
  const edges: TopologyEdge[] = [];
  const edgeKeys = new Set<string>();
  const addEdge = (edge: TopologyEdge) => {
    if (edgeKeys.has(edge.id)) return;
    edgeKeys.add(edge.id);
    edges.push(edge);
  };

  // Column 0: Ingresses
  const sortedIngresses = [...ns.ingresses].sort((a, b) => a.name.localeCompare(b.name));
  sortedIngresses.forEach((ing, idx) => {
    nodes.push({
      id: ing.id,
      kind: 'Ingress',
      name: ing.name,
      namespace: ing.namespace,
      status: ing.status,
      subtitle: `${ing.host} (${ing.ingressClass})`,
      meta: {
        Host: ing.host,
        Class: ing.ingressClass,
        TLS: ing.tls ? 'Enabled' : 'Disabled',
      },
      column: 0,
      row: idx,
    });
  });

  // Column 1: Services (routed-to services first so ingress arrows stay straight)
  const ingressServiceRank = new Map<string, number>();
  sortedIngresses.forEach((ing, idx) => {
    for (const svcName of ing.targetServiceNames) {
      if (!ingressServiceRank.has(svcName)) ingressServiceRank.set(svcName, idx);
    }
  });
  const sortedServices = [...ns.services].sort((a, b) => {
    const ra = ingressServiceRank.get(a.name) ?? Number.MAX_SAFE_INTEGER;
    const rb = ingressServiceRank.get(b.name) ?? Number.MAX_SAFE_INTEGER;
    if (ra !== rb) return ra - rb;
    return a.name.localeCompare(b.name);
  });

  sortedServices.forEach((svc, idx) => {
    nodes.push({
      id: svc.id,
      kind: 'Service',
      name: svc.name,
      namespace: svc.namespace,
      status: svc.status,
      subtitle: `${svc.type} · ${svc.clusterIp}`,
      meta: {
        Type: svc.type,
        ClusterIP: svc.clusterIp,
        Ports: svc.ports.join(', '),
        Selector: formatSelectorLabel(svc.selector, svc.selectorApp),
      },
      column: 1,
      row: idx,
    });

    for (const ing of sortedIngresses) {
      if (ing.targetServiceNames.includes(svc.name)) {
        addEdge({
          id: `edge-${ing.id}-${svc.id}`,
          source: ing.id,
          target: svc.id,
          relation: 'routes-to',
        });
      }
    }
  });

  // Column 2: Workloads (aligned with services they back, then severity & name)
  const podsByWorkload = new Map<string, typeof ns.pods>();
  for (const pod of ns.pods) {
    const arr = podsByWorkload.get(pod.workloadId) ?? [];
    arr.push(pod);
    podsByWorkload.set(pod.workloadId, arr);
  }

  const workloadServiceRank = new Map<string, number>();
  const serviceWorkloadMatches = new Map<string, Set<string>>();
  sortedServices.forEach((svc, svcIdx) => {
    const epSet = new Set(svc.endpointPodNames ?? []);
    const matched = new Set<string>();
    for (const w of ns.workloads) {
      const wPods = podsByWorkload.get(w.id) ?? [];
      const epMatchesWorkload = wPods.some((p) => epSet.has(p.name));
      const selectorMatchesWorkload = matchesSelector(svc.selector, w.labels);
      const fallbackMatches =
        (!svc.selector || Object.keys(svc.selector).length === 0) &&
        svc.selectorApp === w.appLabel;
      if (epMatchesWorkload || selectorMatchesWorkload || fallbackMatches) {
        matched.add(w.id);
        if (!workloadServiceRank.has(w.id)) {
          workloadServiceRank.set(w.id, svcIdx);
        }
      }
    }
    serviceWorkloadMatches.set(svc.id, matched);
  });

  const sortedWorkloads = [...ns.workloads].sort((a, b) => {
    const ra = workloadServiceRank.get(a.id) ?? Number.MAX_SAFE_INTEGER;
    const rb = workloadServiceRank.get(b.id) ?? Number.MAX_SAFE_INTEGER;
    if (ra !== rb) return ra - rb;
    const sa = getStatusSeverityRank(a.status);
    const sb = getStatusSeverityRank(b.status);
    if (sa !== sb) return sa - sb;
    return a.name.localeCompare(b.name);
  });

  const workloadRowMap = new Map<string, number>();
  const serviceCoveredPods = new Map<string, Set<string>>();

  sortedWorkloads.forEach((w, idx) => {
    workloadRowMap.set(w.id, idx);
    nodes.push({
      id: w.id,
      kind: w.kind,
      name: w.name,
      namespace: w.namespace,
      status: w.status,
      subtitle: `${w.readyReplicas}/${w.desiredReplicas} ready · ${w.strategy}`,
      meta: {
        Kind: w.kind,
        Replicas: `${w.readyReplicas}/${w.desiredReplicas}`,
        Image: w.image,
      },
      column: 2,
      row: idx,
    });

    const wPods = podsByWorkload.get(w.id) ?? [];
    for (const svc of sortedServices) {
      if (serviceWorkloadMatches.get(svc.id)?.has(w.id)) {
        addEdge({
          id: `edge-${svc.id}-${w.id}`,
          source: svc.id,
          target: w.id,
          relation: 'selects',
        });
        const covered = serviceCoveredPods.get(svc.id) ?? new Set<string>();
        for (const p of wPods) covered.add(p.id);
        serviceCoveredPods.set(svc.id, covered);
      }
    }
  });

  // Column 3: Pods (grouped by owning workload row, with unhealthy pods surfaced first)
  const workloadIds = new Set(sortedWorkloads.map((w) => w.id));
  const sortedPods = [...ns.pods].sort((a, b) => {
    const wa = workloadRowMap.get(a.workloadId) ?? Number.MAX_SAFE_INTEGER;
    const wb = workloadRowMap.get(b.workloadId) ?? Number.MAX_SAFE_INTEGER;
    if (wa !== wb) return wa - wb;
    const sa = getStatusSeverityRank(a.status);
    const sb = getStatusSeverityRank(b.status);
    if (sa !== sb) return sa - sb;
    return a.name.localeCompare(b.name);
  });

  const podRowMap = new Map<string, number>();
  sortedPods.forEach((pod, idx) => {
    podRowMap.set(pod.id, idx);
    nodes.push({
      id: pod.id,
      kind: 'Pod',
      name: pod.name,
      namespace: pod.namespace,
      status: pod.status,
      subtitle: `${pod.cpuCurrentMillicores}m CPU · ${pod.memCurrentMiB}Mi`,
      meta: {
        IP: pod.ip,
        Node: pod.nodeName,
        Restarts: pod.restarts,
        CPU: `${pod.cpuCurrentMillicores}m / ${pod.cpuLimitMillicores}m`,
        Memory: `${pod.memCurrentMiB}Mi / ${pod.memLimitMiB}Mi`,
      },
      column: 3,
      row: idx,
      podId: pod.id,
    });

    if (workloadIds.has(pod.workloadId)) {
      addEdge({
        id: `edge-${pod.workloadId}-${pod.id}`,
        source: pod.workloadId,
        target: pod.id,
        relation: 'owns',
      });
    }

    for (const svc of sortedServices) {
      const coveredByWorkload = serviceCoveredPods.get(svc.id)?.has(pod.id) ?? false;
      if (coveredByWorkload) continue;

      const epMatch = (svc.endpointPodNames ?? []).includes(pod.name);
      const labelMatch = matchesSelector(svc.selector, pod.labels);
      const fallbackMatch =
        (!svc.selector || Object.keys(svc.selector).length === 0) &&
        svc.selectorApp === pod.appLabel;

      if (epMatch || labelMatch || fallbackMatch) {
        addEdge({
          id: `edge-${svc.id}-${pod.id}`,
          source: svc.id,
          target: pod.id,
          relation: 'selects',
        });
      }
    }
  });

  // Columns 4+: ConfigMaps/Secrets/SAs (showConfigs), PVCs (showPvcs), and Cluster Nodes (showNodes)
  const isPvcConfig = (kind: string) => kind === 'PersistentVolumeClaim' || kind === 'PVC';
  const visibleConfigItems = ns.configs.filter((cfg) =>
    isPvcConfig(cfg.kind) ? showPvcs : options.showConfigs
  );
  const hasNonPvcConfigs = visibleConfigItems.some((cfg) => !isPvcConfig(cfg.kind));
  const hasPvcs = visibleConfigItems.some((cfg) => isPvcConfig(cfg.kind));

  let nextDynamicCol = 4;
  const configCol = hasNonPvcConfigs ? nextDynamicCol++ : -1;
  const pvcCol = hasPvcs ? nextDynamicCol++ : -1;
  const nodeCol = options.showNodes ? nextDynamicCol++ : -1;

  if (visibleConfigItems.length > 0) {
    const configBarycenter = new Map<string, number>();
    for (const cfg of visibleConfigItems) {
      const refRows: number[] = [];
      for (const w of sortedWorkloads) {
        const refs = [
          ...w.configRefs,
          ...w.secretRefs,
          ...w.pvcRefs,
          ...(w.serviceAccountName ? [w.serviceAccountName] : []),
        ];
        if (refs.includes(cfg.name)) {
          refRows.push(workloadRowMap.get(w.id) ?? 0);
        }
      }
      for (const pod of sortedPods) {
        const refs = [
          ...(pod.configRefs ?? []),
          ...(pod.secretRefs ?? []),
          ...(pod.pvcRefs ?? []),
          ...(pod.serviceAccountName ? [pod.serviceAccountName] : []),
        ];
        if (refs.includes(cfg.name)) {
          refRows.push(podRowMap.get(pod.id) ?? 0);
        }
      }
      if (refRows.length > 0) {
        const avg = refRows.reduce((sum, r) => sum + r, 0) / refRows.length;
        configBarycenter.set(cfg.id, avg);
      }
    }

    const sortedConfigs = [...visibleConfigItems].sort((a, b) => {
      const ba = configBarycenter.get(a.id);
      const bb = configBarycenter.get(b.id);
      if (ba !== undefined && bb === undefined) return -1;
      if (ba === undefined && bb !== undefined) return 1;
      if (ba !== undefined && bb !== undefined && Math.abs(ba - bb) > 0.01) {
        return ba - bb;
      }
      const kindCmp = a.kind.localeCompare(b.kind);
      if (kindCmp !== 0) return kindCmp;
      return a.name.localeCompare(b.name);
    });

    let cmRow = 0;
    let pvcRow = 0;

    sortedConfigs.forEach((cfg) => {
      const isPvc = isPvcConfig(cfg.kind);
      const nodeKind = isPvc ? 'PVC' : cfg.kind;
      const col = isPvc ? pvcCol : configCol;
      const row = isPvc ? pvcRow++ : cmRow++;

      nodes.push({
        id: cfg.id,
        kind: nodeKind as ResourceKind,
        name: cfg.name,
        namespace: cfg.namespace,
        status: cfg.status,
        subtitle: cfg.summary,
        meta: {
          Kind: nodeKind,
          Summary: cfg.summary,
        },
        column: col,
        row: row,
      });

      const workloadMountedIds = new Set<string>();
      for (const w of sortedWorkloads) {
        const refs = [
          ...w.configRefs,
          ...w.secretRefs,
          ...w.pvcRefs,
          ...(w.serviceAccountName ? [w.serviceAccountName] : []),
        ];
        if (refs.includes(cfg.name)) {
          addEdge({
            id: `edge-${w.id}-${cfg.id}`,
            source: w.id,
            target: cfg.id,
            relation: 'mounts',
          });
          workloadMountedIds.add(w.id);
        }
      }

      for (const pod of sortedPods) {
        if (workloadMountedIds.has(pod.workloadId)) continue;
        const refs = [
          ...(pod.configRefs ?? []),
          ...(pod.secretRefs ?? []),
          ...(pod.pvcRefs ?? []),
          ...(pod.serviceAccountName ? [pod.serviceAccountName] : []),
        ];
        if (refs.includes(cfg.name)) {
          addEdge({
            id: `edge-${pod.id}-${cfg.id}`,
            source: pod.id,
            target: cfg.id,
            relation: 'mounts',
          });
        }
      }
    });
  }

  // Rightmost isolated infrastructure column: Worker & Control-Plane Nodes
  if (options.showNodes && nodeCol >= 0) {
    const usedNodeNames = new Set(sortedPods.map((p) => p.nodeName));
    const sortedClusterNodes = [...cluster.nodes].sort((a, b) => a.name.localeCompare(b.name));
    let nodeRow = 0;
    sortedClusterNodes.forEach((node) => {
      if (!usedNodeNames.has(node.name) && sortedClusterNodes.length > 1) return;
      nodes.push({
        id: node.id,
        kind: 'Node',
        name: node.name,
        namespace: 'cluster-wide',
        status: node.status,
        subtitle: `${node.instanceType} · ${node.zone}`,
        meta: {
          Role: node.role,
          Instance: node.instanceType,
          Zone: node.zone,
          Pods: node.podCount,
        },
        column: nodeCol,
        row: nodeRow++,
      });

      for (const pod of sortedPods) {
        if (pod.nodeName === node.name) {
          addEdge({
            id: `edge-${pod.id}-${node.id}`,
            source: pod.id,
            target: node.id,
            relation: 'scheduled-on',
          });
        }
      }
    });
  }

  return { nodes, edges };
}
