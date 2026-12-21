import { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  Box,
  ChevronRight,
  Cpu,
  HardDrive,
  MemoryStick,
  MessageSquare,
  ShieldCheck,
  X,
} from 'lucide-react';
import type { K8sClusterState, K8sNamespaceQuotaUsage } from '../types/k8s';

interface NamespaceQuotaBarProps {
  cluster: K8sClusterState | null;
  clusterId: string;
  namespace: string;
  onAskMcp: (prompt: string) => void;
}

export function formatCpuCompact(millicores: number): string {
  if (millicores >= 1000) {
    const cores = millicores / 1000;
    return `${Number.isInteger(cores) ? cores : cores.toFixed(1)}c`;
  }
  return `${Math.round(millicores)}m`;
}

export function formatCpuDetailed(millicores: number): string {
  if (millicores >= 1000) {
    const cores = millicores / 1000;
    const label = Number.isInteger(cores) ? String(cores) : cores.toFixed(2);
    return `${label} cores (${Math.round(millicores)}m)`;
  }
  return `${Math.round(millicores)}m`;
}

export function formatMemCompact(mib: number): string {
  if (mib >= 1024) {
    const gib = mib / 1024;
    return `${Number.isInteger(gib) ? gib : gib.toFixed(1)}Gi`;
  }
  return `${Math.round(mib)}Mi`;
}

export function formatMemDetailed(mib: number): string {
  if (mib >= 1024) {
    const gib = mib / 1024;
    const label = Number.isInteger(gib) ? String(gib) : gib.toFixed(1);
    return `${label} GiB (${Math.round(mib)}Mi)`;
  }
  return `${Math.round(mib)} MiB`;
}

function formatStorage(gib: number): string {
  if (gib <= 0) return '0Gi';
  return `${Number.isInteger(gib) ? gib : gib.toFixed(1)}Gi`;
}

function getUsageTone(pct: number | null): {
  barClass: string;
  textClass: string;
} {
  if (pct === null) {
    return {
      barClass: 'bg-slate-400 dark:bg-slate-600',
      textClass: 'text-slate-600 dark:text-slate-400',
    };
  }
  if (pct >= 85) {
    return {
      barClass: 'bg-rose-600 dark:bg-rose-500',
      textClass: 'text-rose-700 dark:text-rose-400',
    };
  }
  if (pct >= 70) {
    return {
      barClass: 'bg-amber-500 dark:bg-amber-400',
      textClass: 'text-amber-700 dark:text-amber-400',
    };
  }
  return {
    barClass: 'bg-emerald-600 dark:bg-emerald-500',
    textClass: 'text-emerald-700 dark:text-emerald-400',
  };
}

export function deriveQuotaUsage(
  cluster: K8sClusterState | null,
  namespace: string
): K8sNamespaceQuotaUsage | null {
  const ns = cluster?.namespaces[namespace];
  if (!ns) return null;
  if (ns.quotaUsage) return ns.quotaUsage;

  const cpuCap = (cluster?.nodes ?? []).reduce(
    (sum, n) => sum + (n.cpuCapacityMillicores || 0),
    0
  );
  const memCap = (cluster?.nodes ?? []).reduce(
    (sum, n) => sum + (n.memCapacityMiB || 0),
    0
  );

  let storageGiB = 0;
  let pvcCount = 0;
  let configMapCount = 0;
  let secretCount = 0;

  for (const cfg of ns.configs) {
    if (cfg.kind === 'PVC' || cfg.kind === 'PersistentVolumeClaim') {
      pvcCount += 1;
      const m = /(\d+(?:\.\d+)?)(Gi|Mi|Ti)/i.exec(cfg.summary);
      if (m) {
        const val = parseFloat(m[1]);
        const unit = m[2].toLowerCase();
        storageGiB += unit === 'ti' ? val * 1024 : unit === 'mi' ? val / 1024 : val;
      }
    } else if (cfg.kind === 'ConfigMap') {
      configMapCount += 1;
    } else if (cfg.kind === 'Secret') {
      secretCount += 1;
    }
  }

  return {
    hasResourceQuota: false,
    quotaNames: [],
    cpuUsedMillicores: ns.pods.reduce((s, p) => s + (p.cpuCurrentMillicores || 0), 0),
    cpuRequestedMillicores: ns.pods.reduce((s, p) => s + (p.cpuRequestMillicores || 0), 0),
    cpuLimitMillicores: ns.pods.reduce((s, p) => s + (p.cpuLimitMillicores || 0), 0),
    cpuQuotaMillicores: null,
    cpuQuotaSource: 'ClusterCapacity',
    cpuCapacityMillicores: cpuCap,
    memUsedMiB: ns.pods.reduce((s, p) => s + (p.memCurrentMiB || 0), 0),
    memRequestedMiB: ns.pods.reduce((s, p) => s + (p.memRequestMiB || 0), 0),
    memLimitMiB: ns.pods.reduce((s, p) => s + (p.memLimitMiB || 0), 0),
    memQuotaMiB: null,
    memQuotaSource: 'ClusterCapacity',
    memCapacityMiB: memCap,
    podCount: ns.pods.length,
    podQuota: null,
    pvcCount,
    pvcQuota: null,
    storageRequestedGiB: Math.round(storageGiB * 100) / 100,
    storageQuotaGiB: null,
    workloadCount: ns.workloads.length,
    serviceCount: ns.services.length,
    serviceQuota: null,
    configMapCount,
    configMapQuota: null,
    secretCount,
    secretQuota: null,
  };
}

export function NamespaceQuotaBar({
  cluster,
  clusterId,
  namespace,
  onAskMcp,
}: NamespaceQuotaBarProps) {
  const [modalOpen, setModalOpen] = useState(false);

  const metrics = useMemo(
    () => deriveQuotaUsage(cluster, namespace),
    [cluster, namespace]
  );

  useEffect(() => {
    if (!modalOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setModalOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [modalOpen]);

  if (!metrics) {
    return (
      <div className="h-9 shrink-0 px-4 sm:px-5 border-b border-slate-200 dark:border-slate-800 bg-slate-50/90 dark:bg-[#0B111E] flex items-center text-[11px] text-slate-500 dark:text-slate-400 font-mono">
        Loading {namespace} usage…
      </div>
    );
  }

  const cpuDenom = metrics.cpuQuotaMillicores ?? (metrics.cpuCapacityMillicores || null);
  const cpuPct =
    cpuDenom && cpuDenom > 0
      ? Math.min(100, Math.round((metrics.cpuUsedMillicores / cpuDenom) * 100))
      : null;
  const cpuReqPct =
    cpuDenom && cpuDenom > 0
      ? Math.min(100, Math.round((metrics.cpuRequestedMillicores / cpuDenom) * 100))
      : null;

  const memDenom = metrics.memQuotaMiB ?? (metrics.memCapacityMiB || null);
  const memPct =
    memDenom && memDenom > 0
      ? Math.min(100, Math.round((metrics.memUsedMiB / memDenom) * 100))
      : null;
  const memReqPct =
    memDenom && memDenom > 0
      ? Math.min(100, Math.round((metrics.memRequestedMiB / memDenom) * 100))
      : null;

  const podPct =
    metrics.podQuota && metrics.podQuota > 0
      ? Math.min(100, Math.round((metrics.podCount / metrics.podQuota) * 100))
      : null;

  const storagePct =
    metrics.storageQuotaGiB && metrics.storageQuotaGiB > 0
      ? Math.min(100, Math.round((metrics.storageRequestedGiB / metrics.storageQuotaGiB) * 100))
      : metrics.pvcQuota && metrics.pvcQuota > 0
      ? Math.min(100, Math.round((metrics.pvcCount / metrics.pvcQuota) * 100))
      : null;

  const cpuTone = getUsageTone(cpuPct);
  const memTone = getUsageTone(memPct);
  const podTone = getUsageTone(podPct);
  const storageTone = getUsageTone(storagePct);

  const highestPct = Math.max(cpuPct ?? 0, memPct ?? 0, podPct ?? 0, storagePct ?? 0);
  const headroomSummary =
    highestPct >= 85
      ? 'High resource pressure detected — consider raising quota or scaling idle workloads.'
      : highestPct >= 70
      ? 'Moderate quota consumption — monitor requests and burst headroom.'
      : metrics.hasResourceQuota
      ? 'Healthy headroom across compute, pod, and storage quotas.'
      : 'No ResourceQuota configured — metrics show usage relative to total cluster nodes.';

  return (
    <>
      <div className="h-9 shrink-0 px-3 sm:px-5 border-b border-slate-200 dark:border-slate-800 bg-slate-50/95 dark:bg-[#0B111E] flex items-center justify-between gap-3">
        <button
          type="button"
          onClick={() => setModalOpen(true)}
          title={
            metrics.hasResourceQuota
              ? `Namespace quota (${metrics.quotaNames.join(', ')}) — click for breakdown`
              : 'Namespace usage vs cluster capacity — click for breakdown'
          }
          className="flex-1 min-w-0 flex items-center gap-4 sm:gap-5 overflow-x-auto no-scrollbar py-1 text-left group cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 rounded"
        >
          {/* Compact Label */}
          <span className="hidden md:inline-flex items-center gap-1.5 text-[11px] font-semibold text-slate-600 dark:text-slate-300 shrink-0">
            <Activity
              className={`w-3.5 h-3.5 shrink-0 ${
                metrics.hasResourceQuota
                  ? 'text-indigo-600 dark:text-indigo-400'
                  : 'text-slate-400 dark:text-slate-500'
              }`}
              aria-hidden="true"
            />
            {metrics.hasResourceQuota ? 'Quota' : 'Usage'}
          </span>

          {/* CPU Inline Meter */}
          <div className="flex items-center gap-2 shrink-0">
            <span className="text-[11px] text-slate-500 dark:text-slate-400 font-medium">
              CPU
            </span>
            <div className="w-10 h-1.5 bg-slate-200 dark:bg-slate-800 rounded-xs overflow-hidden shrink-0">
              <div
                className={`h-full transition-all duration-300 ${cpuTone.barClass}`}
                style={{ width: `${cpuPct ?? 0}%` }}
              />
            </div>
            <span className="font-mono tabular-nums text-[11px] font-semibold text-slate-800 dark:text-slate-200 whitespace-nowrap">
              {formatCpuCompact(metrics.cpuUsedMillicores)}
              {cpuDenom ? (
                <span className="font-normal text-slate-400 dark:text-slate-500">
                  /{formatCpuCompact(cpuDenom)}
                </span>
              ) : null}
              {cpuPct !== null && (
                <span className={`ml-1 ${cpuTone.textClass}`}>{cpuPct}%</span>
              )}
            </span>
          </div>

          <span className="text-slate-300 dark:text-slate-700 shrink-0" aria-hidden="true">
            ·
          </span>

          {/* Memory Inline Meter */}
          <div className="flex items-center gap-2 shrink-0">
            <span className="text-[11px] text-slate-500 dark:text-slate-400 font-medium">
              Mem
            </span>
            <div className="w-10 h-1.5 bg-slate-200 dark:bg-slate-800 rounded-xs overflow-hidden shrink-0">
              <div
                className={`h-full transition-all duration-300 ${memTone.barClass}`}
                style={{ width: `${memPct ?? 0}%` }}
              />
            </div>
            <span className="font-mono tabular-nums text-[11px] font-semibold text-slate-800 dark:text-slate-200 whitespace-nowrap">
              {formatMemCompact(metrics.memUsedMiB)}
              {memDenom ? (
                <span className="font-normal text-slate-400 dark:text-slate-500">
                  /{formatMemCompact(memDenom)}
                </span>
              ) : null}
              {memPct !== null && (
                <span className={`ml-1 ${memTone.textClass}`}>{memPct}%</span>
              )}
            </span>
          </div>

          <span className="text-slate-300 dark:text-slate-700 shrink-0" aria-hidden="true">
            ·
          </span>

          {/* Pods Inline Meter */}
          <div className="flex items-center gap-2 shrink-0">
            <span className="text-[11px] text-slate-500 dark:text-slate-400 font-medium">
              Pods
            </span>
            <div className="hidden sm:block w-8 h-1.5 bg-slate-200 dark:bg-slate-800 rounded-xs overflow-hidden shrink-0">
              <div
                className={`h-full transition-all duration-300 ${
                  podPct !== null ? podTone.barClass : 'bg-blue-600 dark:bg-blue-500'
                }`}
                style={{ width: `${podPct ?? Math.min(100, metrics.podCount * 5)}%` }}
              />
            </div>
            <span className="font-mono tabular-nums text-[11px] font-semibold text-slate-800 dark:text-slate-200 whitespace-nowrap">
              {metrics.podCount}
              {metrics.podQuota !== null && (
                <span className="font-normal text-slate-400 dark:text-slate-500">
                  /{metrics.podQuota}
                </span>
              )}
            </span>
          </div>

          <span className="hidden sm:inline text-slate-300 dark:text-slate-700 shrink-0" aria-hidden="true">
            ·
          </span>

          {/* Storage / PVCs Inline Meter */}
          <div className="hidden sm:flex items-center gap-2 shrink-0">
            <span className="text-[11px] text-slate-500 dark:text-slate-400 font-medium">
              Storage
            </span>
            <div className="hidden lg:block w-8 h-1.5 bg-slate-200 dark:bg-slate-800 rounded-xs overflow-hidden shrink-0">
              <div
                className={`h-full transition-all duration-300 ${
                  storagePct !== null ? storageTone.barClass : 'bg-teal-600 dark:bg-teal-500'
                }`}
                style={{ width: `${storagePct ?? (metrics.pvcCount > 0 ? 30 : 0)}%` }}
              />
            </div>
            <span className="font-mono tabular-nums text-[11px] font-semibold text-slate-800 dark:text-slate-200 whitespace-nowrap">
              {formatStorage(metrics.storageRequestedGiB)}
              {metrics.storageQuotaGiB !== null ? (
                <span className="font-normal text-slate-400 dark:text-slate-500">
                  /{formatStorage(metrics.storageQuotaGiB)}
                </span>
              ) : null}
              <span className="ml-1 font-normal text-slate-500 dark:text-slate-400">
                ({metrics.pvcCount}
                {metrics.pvcQuota !== null ? `/${metrics.pvcQuota}` : ''} PVC)
              </span>
            </span>
          </div>
        </button>

        <button
          type="button"
          onClick={() => setModalOpen(true)}
          className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-medium text-indigo-700 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-slate-800 transition-colors whitespace-nowrap shrink-0 cursor-pointer"
        >
          Details
          <ChevronRight className="w-3 h-3" aria-hidden="true" />
        </button>
      </div>

      {/* Compact, Friendly Breakdown Modal */}
      {modalOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="ns-quota-modal-title"
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/45 dark:bg-black/65 backdrop-blur-xs"
          onClick={() => setModalOpen(false)}
        >
          <div
            className="w-full max-w-xl bg-white dark:bg-[#0F1624] border border-slate-200 dark:border-slate-800 rounded-xl shadow-2xl overflow-hidden flex flex-col max-h-[88vh]"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Header */}
            <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between gap-3 bg-slate-50/75 dark:bg-[#0B111E]">
              <div className="min-w-0">
                <h2
                  id="ns-quota-modal-title"
                  className="font-display text-sm font-semibold text-slate-900 dark:text-slate-100 truncate"
                >
                  Namespace Usage & Quota · <span className="font-mono text-indigo-700 dark:text-indigo-400">{namespace}</span>
                </h2>
                <p className="text-[11px] text-slate-500 dark:text-slate-400 truncate mt-0.5">
                  {metrics.hasResourceQuota
                    ? `Enforced by ${metrics.quotaNames.join(', ')}`
                    : `${clusterId} · Unquoted namespace (shown vs total node capacity)`}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                aria-label="Close quota details"
                className="p-1.5 rounded-md text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-slate-800 transition-colors cursor-pointer shrink-0"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {/* Body */}
            <div className="p-4 overflow-y-auto space-y-3.5">
              {/* Plain-English Headroom Summary */}
              <div className="flex items-start gap-2.5 px-3 py-2 rounded-md border border-slate-200 dark:border-slate-800 bg-slate-50/80 dark:bg-[#0A0F1A] text-xs text-slate-700 dark:text-slate-300">
                <ShieldCheck
                  className={`w-4 h-4 shrink-0 mt-0.5 ${
                    highestPct >= 85
                      ? 'text-rose-600 dark:text-rose-400'
                      : highestPct >= 70
                      ? 'text-amber-600 dark:text-amber-400'
                      : 'text-emerald-600 dark:text-emerald-400'
                  }`}
                  aria-hidden="true"
                />
                <span>{headroomSummary}</span>
              </div>

              {/* 2x2 Compact Resource Cards */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                {/* CPU */}
                <div className="p-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#0B111E] space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800 dark:text-slate-200">
                      <Cpu className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
                      CPU Compute
                    </span>
                    <span className={`font-mono tabular-nums text-xs font-semibold ${cpuTone.textClass}`}>
                      {cpuPct !== null ? `${cpuPct}% used` : 'No quota'}
                    </span>
                  </div>
                  <div className="h-1.5 w-full bg-slate-200 dark:bg-slate-800 rounded-xs overflow-hidden">
                    <div
                      className={`h-full transition-all ${cpuTone.barClass}`}
                      style={{ width: `${cpuPct ?? 0}%` }}
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-y-1 text-[11px] tabular-nums">
                    <span className="text-slate-500 dark:text-slate-400">Current Usage</span>
                    <span className="text-right font-mono font-semibold text-slate-900 dark:text-slate-100">
                      {formatCpuDetailed(metrics.cpuUsedMillicores)}
                    </span>
                    <span className="text-slate-500 dark:text-slate-400">Reserved (Requests)</span>
                    <span className="text-right font-mono text-slate-700 dark:text-slate-300">
                      {formatCpuCompact(metrics.cpuRequestedMillicores)}
                      {cpuReqPct !== null ? ` (${cpuReqPct}%)` : ''}
                    </span>
                    <span className="text-slate-500 dark:text-slate-400">Max Burst (Limits)</span>
                    <span className="text-right font-mono text-slate-700 dark:text-slate-300">
                      {formatCpuCompact(metrics.cpuLimitMillicores)}
                    </span>
                    <span className="text-slate-500 dark:text-slate-400">
                      {metrics.cpuQuotaMillicores !== null ? 'Hard Quota' : 'Cluster Nodes'}
                    </span>
                    <span className="text-right font-mono font-semibold text-indigo-700 dark:text-indigo-400">
                      {cpuDenom ? formatCpuDetailed(cpuDenom) : '—'}
                    </span>
                  </div>
                </div>

                {/* Memory */}
                <div className="p-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#0B111E] space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800 dark:text-slate-200">
                      <MemoryStick className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400" aria-hidden="true" />
                      Memory
                    </span>
                    <span className={`font-mono tabular-nums text-xs font-semibold ${memTone.textClass}`}>
                      {memPct !== null ? `${memPct}% used` : 'No quota'}
                    </span>
                  </div>
                  <div className="h-1.5 w-full bg-slate-200 dark:bg-slate-800 rounded-xs overflow-hidden">
                    <div
                      className={`h-full transition-all ${memTone.barClass}`}
                      style={{ width: `${memPct ?? 0}%` }}
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-y-1 text-[11px] tabular-nums">
                    <span className="text-slate-500 dark:text-slate-400">Current Usage</span>
                    <span className="text-right font-mono font-semibold text-slate-900 dark:text-slate-100">
                      {formatMemDetailed(metrics.memUsedMiB)}
                    </span>
                    <span className="text-slate-500 dark:text-slate-400">Reserved (Requests)</span>
                    <span className="text-right font-mono text-slate-700 dark:text-slate-300">
                      {formatMemCompact(metrics.memRequestedMiB)}
                      {memReqPct !== null ? ` (${memReqPct}%)` : ''}
                    </span>
                    <span className="text-slate-500 dark:text-slate-400">Max Burst (Limits)</span>
                    <span className="text-right font-mono text-slate-700 dark:text-slate-300">
                      {formatMemCompact(metrics.memLimitMiB)}
                    </span>
                    <span className="text-slate-500 dark:text-slate-400">
                      {metrics.memQuotaMiB !== null ? 'Hard Quota' : 'Cluster Nodes'}
                    </span>
                    <span className="text-right font-mono font-semibold text-indigo-700 dark:text-indigo-400">
                      {memDenom ? formatMemDetailed(memDenom) : '—'}
                    </span>
                  </div>
                </div>

                {/* Pods */}
                <div className="p-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#0B111E] space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800 dark:text-slate-200">
                      <Box className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400" aria-hidden="true" />
                      Pods & Workloads
                    </span>
                    <span className={`font-mono tabular-nums text-xs font-semibold ${podTone.textClass}`}>
                      {podPct !== null ? `${podPct}% used` : `${metrics.podCount} active`}
                    </span>
                  </div>
                  <div className="h-1.5 w-full bg-slate-200 dark:bg-slate-800 rounded-xs overflow-hidden">
                    <div
                      className={`h-full transition-all ${
                        podPct !== null ? podTone.barClass : 'bg-blue-600 dark:bg-blue-500'
                      }`}
                      style={{ width: `${podPct ?? Math.min(100, metrics.podCount * 5)}%` }}
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-y-1 text-[11px] tabular-nums">
                    <span className="text-slate-500 dark:text-slate-400">Running / Total Pods</span>
                    <span className="text-right font-mono font-semibold text-slate-900 dark:text-slate-100">
                      {metrics.podCount}
                      {metrics.podQuota !== null ? ` / ${metrics.podQuota}` : ''}
                    </span>
                    <span className="text-slate-500 dark:text-slate-400">Controllers</span>
                    <span className="text-right font-mono text-slate-700 dark:text-slate-300">
                      {metrics.workloadCount} workloads
                    </span>
                  </div>
                </div>

                {/* Storage */}
                <div className="p-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#0B111E] space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800 dark:text-slate-200">
                      <HardDrive className="w-3.5 h-3.5 text-teal-600 dark:text-teal-400" aria-hidden="true" />
                      Persistent Storage
                    </span>
                    <span className={`font-mono tabular-nums text-xs font-semibold ${storageTone.textClass}`}>
                      {storagePct !== null
                        ? `${storagePct}% claimed`
                        : formatStorage(metrics.storageRequestedGiB)}
                    </span>
                  </div>
                  <div className="h-1.5 w-full bg-slate-200 dark:bg-slate-800 rounded-xs overflow-hidden">
                    <div
                      className={`h-full transition-all ${
                        storagePct !== null ? storageTone.barClass : 'bg-teal-600 dark:bg-teal-500'
                      }`}
                      style={{
                        width: `${storagePct ?? (metrics.pvcCount > 0 ? 30 : 0)}%`,
                      }}
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-y-1 text-[11px] tabular-nums">
                    <span className="text-slate-500 dark:text-slate-400">Claimed Capacity</span>
                    <span className="text-right font-mono font-semibold text-slate-900 dark:text-slate-100">
                      {formatStorage(metrics.storageRequestedGiB)}
                      {metrics.storageQuotaGiB !== null
                        ? ` / ${formatStorage(metrics.storageQuotaGiB)}`
                        : ''}
                    </span>
                    <span className="text-slate-500 dark:text-slate-400">Volume Claims</span>
                    <span className="text-right font-mono text-slate-700 dark:text-slate-300">
                      {metrics.pvcCount}
                      {metrics.pvcQuota !== null ? ` / ${metrics.pvcQuota}` : ''} PVCs
                    </span>
                  </div>
                </div>
              </div>

              {/* Compact Object Counts Strip */}
              <div className="flex flex-wrap items-center justify-between gap-3 px-3 py-2 rounded-md border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-[#0A0F1A] text-[11px] tabular-nums">
                <span className="text-slate-500 dark:text-slate-400 font-medium">
                  Objects:
                </span>
                <div className="flex flex-wrap items-center gap-4 font-mono">
                  <span className="text-slate-700 dark:text-slate-300">
                    Services{' '}
                    <strong className="text-slate-900 dark:text-slate-100">
                      {metrics.serviceCount}
                      {metrics.serviceQuota !== null ? `/${metrics.serviceQuota}` : ''}
                    </strong>
                  </span>
                  <span className="text-slate-700 dark:text-slate-300">
                    ConfigMaps{' '}
                    <strong className="text-slate-900 dark:text-slate-100">
                      {metrics.configMapCount}
                      {metrics.configMapQuota !== null ? `/${metrics.configMapQuota}` : ''}
                    </strong>
                  </span>
                  <span className="text-slate-700 dark:text-slate-300">
                    Secrets{' '}
                    <strong className="text-slate-900 dark:text-slate-100">
                      {metrics.secretCount}
                      {metrics.secretQuota !== null ? `/${metrics.secretQuota}` : ''}
                    </strong>
                  </span>
                </div>
              </div>
            </div>

            {/* Footer */}
            <div className="px-4 py-3 border-t border-slate-200 dark:border-slate-800 bg-slate-50/75 dark:bg-[#0B111E] flex items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => {
                  setModalOpen(false);
                  onAskMcp(
                    `Analyze resource usage, requests vs limits, and ResourceQuota headroom for namespace "${namespace}" in cluster "${clusterId}". Identify any pods risking OOMKill or quota throttling.`
                  );
                }}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-indigo-50 dark:bg-indigo-950/60 hover:bg-indigo-100 dark:hover:bg-indigo-900/60 border border-indigo-200 dark:border-indigo-700 text-xs font-medium text-indigo-700 dark:text-indigo-300 transition-colors cursor-pointer"
              >
                <MessageSquare className="w-3.5 h-3.5" aria-hidden="true" />
                Analyze in MCP
              </button>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="px-3.5 py-1.5 rounded-md bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900 text-xs font-semibold hover:bg-slate-800 dark:hover:bg-white transition-colors cursor-pointer"
              >
                Done
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
