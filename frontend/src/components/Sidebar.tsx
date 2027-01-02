import { useMemo } from 'react';
import {
  Box,
  Check,
  LayoutGrid,
  MessageSquare,
  Moon,
  Network,
  PanelLeftClose,
  Sun,
  Terminal,
  X,
} from 'lucide-react';
import type { K8sClusterState, K8sClusterSummary } from '../types/k8s';
import { getStatusTone } from '../utils/format';
import { deriveQuotaUsage, formatCpuCompact, formatMemCompact } from './NamespaceQuotaBar';
import { SearchableSelect, type SearchableSelectOption } from './SearchableSelect';

export type WorkspaceFocus = 'split' | 'topology' | 'telemetry' | 'chat';
export type WorkbenchPaneKey = 'topology' | 'telemetry' | 'chat';
export type ThemeMode = 'light' | 'dark';

export interface OpenPanesState {
  topology: boolean;
  telemetry: boolean;
  chat: boolean;
}

interface SidebarProps {
  clusters: K8sClusterSummary[];
  activeCluster: K8sClusterState | null;
  activeClusterId: string;
  activeNamespace: string;
  activeFocus: WorkspaceFocus;
  openPanes: OpenPanesState;
  theme: ThemeMode;
  desktopOpen: boolean;
  mobileOpen: boolean;
  onCloseDesktop: () => void;
  onCloseMobile: () => void;
  onSelectCluster: (clusterId: string) => void;
  onSelectNamespace: (namespace: string) => void;
  onSelectFocus: (focus: WorkspaceFocus) => void;
  onTogglePane: (pane: WorkbenchPaneKey) => void;
  onChangeTheme: (theme: ThemeMode) => void;
  onOpenContextModal?: () => void;
  onGoHome?: () => void;
}

const WORKSPACE_OPTIONS: Array<{
  id: WorkspaceFocus;
  label: string;
  description: string;
  icon: typeof LayoutGrid;
  accentClass: string;
  activeBoxClass: string;
  activeDescClass: string;
}> = [
  {
    id: 'split',
    label: 'Workbench Overview',
    description: 'Multi-pane split layout',
    icon: LayoutGrid,
    accentClass: 'text-blue-600 dark:text-blue-400',
    activeBoxClass:
      'bg-blue-50 dark:bg-blue-950/55 text-blue-950 dark:text-blue-100 border-blue-200 dark:border-blue-700/80',
    activeDescClass: 'text-blue-700/80 dark:text-blue-300/80',
  },
  {
    id: 'topology',
    label: 'Cluster Topology',
    description: 'Interactive component graph',
    icon: Network,
    accentClass: 'text-indigo-600 dark:text-indigo-400',
    activeBoxClass:
      'bg-indigo-50 dark:bg-indigo-950/55 text-indigo-950 dark:text-indigo-100 border-indigo-200 dark:border-indigo-700/80',
    activeDescClass: 'text-indigo-700/80 dark:text-indigo-300/80',
  },
  {
    id: 'telemetry',
    label: 'Pod Telemetry',
    description: 'Live logs & resource metrics',
    icon: Terminal,
    accentClass: 'text-emerald-600 dark:text-emerald-400',
    activeBoxClass:
      'bg-emerald-50 dark:bg-emerald-950/55 text-emerald-950 dark:text-emerald-100 border-emerald-200 dark:border-emerald-700/80',
    activeDescClass: 'text-emerald-700/80 dark:text-emerald-300/80',
  },
  {
    id: 'chat',
    label: 'MCP Console',
    description: 'Kubernetes MCP assistant',
    icon: MessageSquare,
    accentClass: 'text-violet-600 dark:text-violet-400',
    activeBoxClass:
      'bg-violet-50 dark:bg-violet-950/55 text-violet-950 dark:text-violet-100 border-violet-200 dark:border-violet-700/80',
    activeDescClass: 'text-violet-700/80 dark:text-violet-300/80',
  },
];

const SPLIT_PANELS: Array<{
  key: WorkbenchPaneKey;
  label: string;
  accentBg: string;
  labelClass: string;
}> = [
  {
    key: 'topology',
    label: 'Cluster Topology',
    accentBg: 'bg-indigo-600 border-indigo-600',
    labelClass: 'text-indigo-900 dark:text-indigo-200',
  },
  {
    key: 'telemetry',
    label: 'Pod Logs & Metrics',
    accentBg: 'bg-emerald-600 border-emerald-600',
    labelClass: 'text-emerald-900 dark:text-emerald-200',
  },
  {
    key: 'chat',
    label: 'Kubernetes MCP Chat',
    accentBg: 'bg-violet-600 border-violet-600',
    labelClass: 'text-violet-900 dark:text-violet-200',
  },
];

export function Sidebar({
  clusters,
  activeCluster,
  activeClusterId,
  activeNamespace,
  activeFocus,
  openPanes,
  theme,
  desktopOpen,
  mobileOpen,
  onCloseDesktop,
  onCloseMobile,
  onSelectCluster,
  onSelectNamespace,
  onSelectFocus,
  onTogglePane,
  onChangeTheme,
  onOpenContextModal,
  onGoHome,
}: SidebarProps) {
  const activeSummary = clusters.find((c) => c.id === activeClusterId);
  const matchingClusterState = activeCluster?.id === activeClusterId ? activeCluster : null;

  const namespaces = useMemo(() => {
    const merged = new Set<string>();
    if (activeSummary?.namespaces?.length) {
      for (const ns of activeSummary.namespaces) merged.add(ns);
    }
    if (matchingClusterState?.namespaceNames?.length) {
      for (const ns of matchingClusterState.namespaceNames) merged.add(ns);
    }
    if (matchingClusterState?.namespaces) {
      for (const ns of Object.keys(matchingClusterState.namespaces)) merged.add(ns);
    }
    if (activeNamespace) merged.add(activeNamespace);
    return Array.from(merged);
  }, [activeSummary, matchingClusterState, activeNamespace]);

  const podCounts = useMemo(() => {
    const counts: Record<string, number> = {
      ...(activeSummary?.namespacePodCounts ?? {}),
      ...(matchingClusterState?.namespacePodCounts ?? {}),
    };
    if (matchingClusterState?.namespaces) {
      for (const [ns, snap] of Object.entries(matchingClusterState.namespaces)) {
        counts[ns] = snap.pods.length;
      }
    }
    return counts;
  }, [activeSummary, matchingClusterState]);

  const clusterOptions = useMemo<SearchableSelectOption[]>(
    () =>
      clusters.map((c) => ({
        value: c.id,
        label: c.name,
        sublabel: `${c.provider} · ${c.region}`,
        badge:
          c.watcherState === 'idle'
            ? 'lazy'
            : c.watcherState === 'syncing'
            ? 'syncing'
            : `${c.namespaceCount ?? c.namespaces.length} ns`,
      })),
    [clusters]
  );

  const namespaceOptions = useMemo<SearchableSelectOption[]>(() => {
    const sorted = [...namespaces].sort((a, b) => {
      const aActive = (podCounts[a] ?? 0) > 0 ? 0 : 1;
      const bActive = (podCounts[b] ?? 0) > 0 ? 0 : 1;
      if (aActive !== bActive) return aActive - bActive;
      return a.localeCompare(b);
    });
    return sorted.map((ns) => {
      const count = podCounts[ns] ?? 0;
      return {
        value: ns,
        label: ns,
        badge: `${count} pods`,
        empty: count === 0,
      };
    });
  }, [namespaces, podCounts]);

  const activeNsPodCount = podCounts[activeNamespace] ?? 0;
  const totalNsCount =
    matchingClusterState?.namespaceCount ??
    activeSummary?.namespaceCount ??
    namespaces.length;
  const activeNsQuota = deriveQuotaUsage(matchingClusterState, activeNamespace);
  const clusterTone = matchingClusterState ? getStatusTone(matchingClusterState.status) : null;

  const providerColor =
    activeCluster?.provider === 'AKS'
      ? 'text-sky-700 dark:text-sky-400'
      : activeCluster?.provider === 'EKS'
      ? 'text-amber-700 dark:text-amber-400'
      : activeCluster?.provider === 'GKE'
      ? 'text-blue-700 dark:text-blue-400'
      : 'text-indigo-700 dark:text-indigo-400';

  const sidebarBody = (
    <div className="flex flex-col h-full w-64 bg-gradient-to-b from-white via-slate-50/70 to-indigo-50/35 dark:from-[#0F1624] dark:via-[#0D1322] dark:to-[#0B101D] border-r border-slate-200 dark:border-slate-800 select-none">
      {/* Brand Header */}
      <div className="h-14 shrink-0 px-4 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between gap-2 bg-white/90 dark:bg-[#11192B]">
        <button
          type="button"
          onClick={() => {
            onGoHome?.();
            onCloseMobile();
          }}
          title="Return to default view"
          aria-label="KubeContext — Return to default view"
          className="flex items-center gap-2.5 min-w-0 rounded-md px-1 py-1 -ml-1 hover:bg-slate-100/80 dark:hover:bg-slate-800/70 transition-colors cursor-pointer"
        >
          <div className="w-7 h-7 rounded-md bg-gradient-to-br from-blue-600 to-indigo-600 text-white flex items-center justify-center shadow-2xs shrink-0">
            <Box className="w-4 h-4" aria-hidden="true" />
          </div>
          <span className="font-display text-base font-bold tracking-tight text-slate-900 dark:text-slate-100 whitespace-nowrap truncate">
            KubeContext
          </span>
        </button>

        <button
          type="button"
          onClick={() => {
            if (window.innerWidth >= 1024) {
              onCloseDesktop();
            } else {
              onCloseMobile();
            }
          }}
          title="Collapse sidebar"
          aria-label="Collapse sidebar"
          className="p-1.5 rounded-md text-slate-500 dark:text-slate-400 hover:text-indigo-700 dark:hover:text-indigo-300 hover:bg-indigo-50 dark:hover:bg-slate-800 transition-colors cursor-pointer shrink-0"
        >
          <PanelLeftClose className="hidden lg:block w-4 h-4" />
          <X className="lg:hidden w-4 h-4" />
        </button>
      </div>

      {/* Context Selectors: Cluster & Namespace Dropdowns */}
      <div className="p-4 border-b border-slate-200 dark:border-slate-800 space-y-3.5">
        <div className="text-[11px] font-semibold tracking-wider text-indigo-700/80 dark:text-indigo-400/90">
          Context Scope
        </div>

        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <label
              htmlFor="sidebar-cluster-select"
              className="block text-xs font-medium text-slate-600 dark:text-slate-400"
            >
              Cluster
            </label>
            {clusters.length > 1 && (
              <span className="text-[11px] font-mono tabular-nums text-slate-400 dark:text-slate-500">
                {clusters.length}
              </span>
            )}
          </div>
          <SearchableSelect
            id="sidebar-cluster-select"
            ariaLabel="Select Cluster"
            value={activeClusterId}
            displayLabel={
              activeSummary ? `${activeSummary.name} (${activeSummary.provider})` : activeClusterId
            }
            options={clusterOptions}
            placeholder={`Filter ${clusters.length} clusters...`}
            accent="blue"
            initialLimit={40}
            onChange={onSelectCluster}
            footerActionLabel={onOpenContextModal ? 'Browse all clusters & namespaces...' : undefined}
            onFooterAction={onOpenContextModal}
          />
        </div>

        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <label
              htmlFor="sidebar-namespace-select"
              className="block text-xs font-medium text-slate-600 dark:text-slate-400"
            >
              Namespace
            </label>
            {totalNsCount > 0 && (
              <span className="text-[11px] font-mono tabular-nums text-slate-400 dark:text-slate-500">
                {totalNsCount}
              </span>
            )}
          </div>
          <SearchableSelect
            id="sidebar-namespace-select"
            ariaLabel="Select Namespace"
            value={activeNamespace}
            displayLabel={`${activeNamespace} (${activeNsPodCount} pods)`}
            options={namespaceOptions}
            placeholder={`Filter ${totalNsCount} namespaces...`}
            accent="indigo"
            initialLimit={60}
            allowHideEmpty
            onChange={onSelectNamespace}
            footerActionLabel={onOpenContextModal ? 'Open context switcher (⌘K)...' : undefined}
            onFooterAction={onOpenContextModal}
          />
        </div>
      </div>

      {/* Workspace Navigation & Split Panel Toggles */}
      <nav aria-label="Workspace Views" className="flex-1 overflow-y-auto p-3 space-y-4">
        <div className="space-y-1">
          <div className="px-2 pb-1 text-[11px] font-semibold tracking-wider text-slate-500 dark:text-slate-400">
            Workspace Views
          </div>
          {WORKSPACE_OPTIONS.map((opt) => {
            const Icon = opt.icon;
            const active = activeFocus === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                onClick={() => {
                  onSelectFocus(opt.id);
                  onCloseMobile();
                }}
                className={`w-full flex items-start gap-3 px-3 py-2 rounded-md text-left transition-colors cursor-pointer border ${
                  active
                    ? opt.activeBoxClass
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100/80 dark:hover:bg-slate-800/60 border-transparent'
                }`}
              >
                <Icon
                  className={`w-4 h-4 mt-0.5 shrink-0 ${opt.accentClass}`}
                  aria-hidden="true"
                />
                <div className="min-w-0">
                  <div className="text-xs font-semibold truncate">{opt.label}</div>
                  <div
                    className={`text-[11px] truncate mt-0.5 ${
                      active ? opt.activeDescClass : 'text-slate-500 dark:text-slate-500'
                    }`}
                  >
                    {opt.description}
                  </div>
                </div>
              </button>
            );
          })}
        </div>

        {/* Open Split-View Windows Control */}
        <div className="pt-3 border-t border-slate-200 dark:border-slate-800 space-y-1">
          <div className="px-2 pb-1 text-[11px] font-semibold tracking-wider text-slate-500 dark:text-slate-400">
            Split View Tabs
          </div>
          {SPLIT_PANELS.map((panel) => {
            const isOpen = openPanes[panel.key];
            return (
              <button
                key={panel.key}
                type="button"
                onClick={() => {
                  if (activeFocus !== 'split') {
                    onSelectFocus('split');
                  }
                  onTogglePane(panel.key);
                }}
                className="w-full flex items-center justify-between px-3 py-1.5 rounded-md text-xs text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800/70 transition-colors cursor-pointer"
              >
                <span
                  className={
                    isOpen ? `font-medium ${panel.labelClass}` : 'text-slate-400 dark:text-slate-500'
                  }
                >
                  {panel.label}
                </span>
                <span
                  className={`w-4 h-4 rounded border flex items-center justify-center transition-colors ${
                    isOpen
                      ? `${panel.accentBg} text-white`
                      : 'bg-white dark:bg-[#0A0F1A] border-slate-300 dark:border-slate-700 text-transparent'
                  }`}
                >
                  <Check className="w-3 h-3" aria-hidden="true" />
                </span>
              </button>
            );
          })}
        </div>

        {/* Appearance Mode Toggle */}
        <div className="pt-3 border-t border-slate-200 dark:border-slate-800 space-y-2">
          <div className="px-2 text-[11px] font-semibold tracking-wider text-slate-500 dark:text-slate-400">
            Appearance
          </div>
          <div
            role="group"
            aria-label="Color theme"
            className="grid grid-cols-2 gap-1 p-1 rounded-md bg-slate-100 dark:bg-[#0A0F1A] border border-slate-200 dark:border-slate-800"
          >
            <button
              type="button"
              onClick={() => onChangeTheme('light')}
              className={`inline-flex items-center justify-center gap-1.5 py-1.5 rounded text-xs font-medium transition-colors cursor-pointer ${
                theme === 'light'
                  ? 'bg-white text-slate-900 shadow-2xs'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
              }`}
            >
              <Sun className="w-3.5 h-3.5 text-amber-500" aria-hidden="true" />
              Light
            </button>
            <button
              type="button"
              onClick={() => onChangeTheme('dark')}
              className={`inline-flex items-center justify-center gap-1.5 py-1.5 rounded text-xs font-medium transition-colors cursor-pointer ${
                theme === 'dark'
                  ? 'bg-[#162033] text-slate-100 shadow-2xs'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
              }`}
            >
              <Moon className="w-3.5 h-3.5 text-indigo-400" aria-hidden="true" />
              Dark
            </button>
          </div>
        </div>
      </nav>

      {/* Formal Cluster Details Footer */}
      {activeCluster && (
        <div className="shrink-0 p-4 border-t border-slate-200 dark:border-slate-800 bg-slate-50/90 dark:bg-[#0B111E] space-y-2 text-xs">
          <div className="text-[11px] font-semibold tracking-wider text-slate-500 dark:text-slate-400">
            Cluster Summary
          </div>
          <div className="space-y-1.5 tabular-nums">
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-500 dark:text-slate-400">Status</span>
              <span className={`font-semibold ${clusterTone?.textClass ?? 'text-slate-800 dark:text-slate-200'}`}>
                {activeCluster.status}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-500 dark:text-slate-400">Provider</span>
              <span className={`font-mono font-semibold ${providerColor}`}>
                {activeCluster.provider} · {activeCluster.region}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-500 dark:text-slate-400">Version</span>
              <span className="font-mono text-slate-700 dark:text-slate-300">{activeCluster.k8sVersion}</span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-slate-500 dark:text-slate-400">Inventory</span>
              <span className="font-mono text-teal-700 dark:text-teal-400 font-medium">
                {activeCluster.nodes.length} nodes · {activeNsPodCount} pods
              </span>
            </div>
            {activeNsQuota && (
              <>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-500 dark:text-slate-400">NS CPU</span>
                  <span className="font-mono text-slate-700 dark:text-slate-300">
                    {formatCpuCompact(activeNsQuota.cpuUsedMillicores)}
                    {activeNsQuota.cpuQuotaMillicores !== null
                      ? ` / ${formatCpuCompact(activeNsQuota.cpuQuotaMillicores)}`
                      : ''}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-500 dark:text-slate-400">NS Mem</span>
                  <span className="font-mono text-slate-700 dark:text-slate-300">
                    {formatMemCompact(activeNsQuota.memUsedMiB)}
                    {activeNsQuota.memQuotaMiB !== null
                      ? ` / ${formatMemCompact(activeNsQuota.memQuotaMiB)}`
                      : ''}
                  </span>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );

  return (
    <>
      {desktopOpen && (
        <aside aria-label="Primary Sidebar" className="hidden lg:block shrink-0 h-full">
          {sidebarBody}
        </aside>
      )}

      {mobileOpen && (
        <div
          className="fixed inset-0 z-40 lg:hidden flex bg-slate-900/40 dark:bg-black/60 backdrop-blur-xs"
          onClick={onCloseMobile}
        >
          <aside
            aria-label="Mobile Sidebar"
            className="h-full shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            {sidebarBody}
          </aside>
        </div>
      )}
    </>
  );
}
