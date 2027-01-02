import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Check, ChevronDown, ChevronRight, Loader2, RotateCcw, Search, Server, X } from 'lucide-react';
import type { K8sClusterSummary } from '../types/k8s';

const NS_PAGE_SIZE = 60;

interface ContextSwitchModalProps {
  open: boolean;
  clusters: K8sClusterSummary[];
  activeClusterId: string;
  activeNamespace: string;
  onSelectContext: (clusterId: string, namespace: string) => void;
  onActivateCluster?: (clusterId: string) => void;
  onRetryCluster?: (clusterId: string) => void;
  onClose: () => void;
}

export function ContextSwitchModal({
  open,
  clusters,
  activeClusterId,
  activeNamespace,
  onSelectContext,
  onActivateCluster,
  onRetryCluster,
  onClose,
}: ContextSwitchModalProps) {
  const [query, setQuery] = useState('');
  const [clusterFilter, setClusterFilter] = useState<string>('all');
  const [hideEmpty, setHideEmpty] = useState(false);
  const [expandedClusters, setExpandedClusters] = useState<Record<string, boolean>>({});
  const [visibleLimits, setVisibleLimits] = useState<Record<string, number>>({});

  useEffect(() => {
    if (!open) return;
    setExpandedClusters({ [activeClusterId]: true });
    setClusterFilter('all');
    setVisibleLimits({});
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, activeClusterId, onClose]);

  const q = query.trim().toLowerCase();

  const clusterResults = useMemo(() => {
    return clusters
      .filter((cluster) => clusterFilter === 'all' || cluster.id === clusterFilter)
      .map((cluster) => {
        const counts = cluster.namespacePodCounts ?? {};
        const clusterMatchesQuery =
          Boolean(q) &&
          (cluster.name.toLowerCase().includes(q) ||
            cluster.provider.toLowerCase().includes(q) ||
            cluster.region.toLowerCase().includes(q) ||
            cluster.contextName.toLowerCase().includes(q));

        const matchingNs = cluster.namespaces.filter((ns) => {
          if (hideEmpty && (counts[ns] ?? 0) === 0) return false;
          if (!q || clusterMatchesQuery) return true;
          return ns.toLowerCase().includes(q);
        });

        // Sort active/non-empty namespaces ahead of empty ones, then alphabetically
        const sortedNs = [...matchingNs].sort((a, b) => {
          const aActive = (counts[a] ?? 0) > 0 ? 0 : 1;
          const bActive = (counts[b] ?? 0) > 0 ? 0 : 1;
          if (aActive !== bActive) return aActive - bActive;
          return a.localeCompare(b);
        });

        const totalNs = cluster.namespaceCount ?? cluster.namespaces.length;
        const isIdle = cluster.watcherState === 'idle';
        const showCluster =
          !q ||
          clusterMatchesQuery ||
          sortedNs.length > 0 ||
          (isIdle && clusterMatchesQuery);

        return {
          cluster,
          counts,
          sortedNs,
          totalNs,
          isIdle,
          showCluster,
        };
      })
      .filter((item) => item.showCluster);
  }, [clusters, clusterFilter, q, hideEmpty]);

  if (!open) return null;

  const toggleCluster = (clusterId: string, isIdle: boolean) => {
    setExpandedClusters((prev) => {
      const nextOpen = !prev[clusterId];
      if (nextOpen && isIdle) {
        onActivateCluster?.(clusterId);
      }
      return { ...prev, [clusterId]: nextOpen };
    });
  };

  const totalAllNamespaces = clusters.reduce(
    (sum, c) => sum + (c.namespaceCount ?? c.namespaces.length),
    0
  );

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center pt-16 sm:pt-20 px-4 bg-slate-900/40 dark:bg-black/70 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-label="Switch Kubernetes Context"
      onClick={onClose}
    >
      <div
        className="w-full max-w-2xl rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-[#0F1624] shadow-xl overflow-hidden flex flex-col max-h-[82vh]"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="shrink-0 flex items-center justify-between px-4 py-3 border-b border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-[#121A2B]">
          <div className="flex items-center gap-2 min-w-0">
            <Server className="w-4 h-4 text-blue-600 dark:text-blue-400 shrink-0" aria-hidden="true" />
            <h2 className="font-display text-sm font-semibold text-slate-900 dark:text-slate-100 truncate">
              Switch Cluster & Namespace Context
            </h2>
            <span className="text-[11px] font-mono tabular-nums text-slate-500 dark:text-slate-400 whitespace-nowrap">
              {clusters.length} {clusters.length === 1 ? 'cluster' : 'clusters'}
              {totalAllNamespaces > 0 ? ` · ${totalAllNamespaces} ns` : ''}
            </span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close context switcher"
            className="p-1.5 rounded-md text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-200/70 dark:hover:bg-slate-800 transition-colors cursor-pointer shrink-0"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="shrink-0 p-3 border-b border-slate-200 dark:border-slate-800 space-y-2.5">
          <div className="flex items-center gap-2">
            <div className="relative flex-1 min-w-0">
              <Search
                className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none"
                aria-hidden="true"
              />
              <input
                type="text"
                autoFocus
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value);
                  setVisibleLimits({});
                }}
                placeholder="Filter clusters, providers, regions, or namespaces..."
                className="w-full bg-slate-50 dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-lg pl-9 pr-8 py-2 text-xs text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
              />
              {query && (
                <button
                  type="button"
                  onClick={() => setQuery('')}
                  aria-label="Clear search"
                  className="absolute right-2.5 top-1/2 -translate-y-1/2 p-0.5 rounded text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 cursor-pointer"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>

            <label className="shrink-0 inline-flex items-center gap-1.5 text-xs text-slate-600 dark:text-slate-300 cursor-pointer select-none px-2 py-1.5 rounded-md hover:bg-slate-100 dark:hover:bg-slate-800">
              <input
                type="checkbox"
                checked={hideEmpty}
                onChange={(e) => setHideEmpty(e.target.checked)}
                className="rounded border-slate-300 dark:border-slate-600 text-blue-600 focus:ring-blue-500"
              />
              <span className="whitespace-nowrap">Active only</span>
            </label>
          </div>

          {clusters.length > 1 && (
            <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
              <button
                type="button"
                onClick={() => setClusterFilter('all')}
                className={`px-2.5 py-1 rounded-md text-[11px] font-medium whitespace-nowrap transition-colors cursor-pointer ${
                  clusterFilter === 'all'
                    ? 'bg-blue-600 text-white'
                    : 'bg-slate-100 dark:bg-[#0A0F1A] text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-800'
                }`}
              >
                All ({clusters.length})
              </button>
              {clusters.map((c) => {
                const selected = clusterFilter === c.id;
                return (
                  <button
                    key={c.id}
                    type="button"
                    onClick={() => {
                      setClusterFilter(c.id);
                      setExpandedClusters((prev) => ({ ...prev, [c.id]: true }));
                      if (c.watcherState === 'idle') {
                        onActivateCluster?.(c.id);
                      }
                    }}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] font-mono whitespace-nowrap transition-colors cursor-pointer ${
                      selected
                        ? 'bg-blue-600 text-white'
                        : 'bg-slate-100 dark:bg-[#0A0F1A] text-slate-700 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-800'
                    }`}
                  >
                    <span className="truncate max-w-[140px]">{c.name}</span>
                    {c.watcherState === 'syncing' && (
                      <Loader2 className="w-3 h-3 animate-spin opacity-80" aria-hidden="true" />
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-slate-200 dark:divide-slate-800">
          {clusterResults.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-500 dark:text-slate-400">
              No matching clusters or namespaces.
            </div>
          ) : (
            clusterResults.map(({ cluster, counts, sortedNs, totalNs, isIdle }) => {
              const isExpanded =
                clusterFilter !== 'all' ||
                Boolean(q) ||
                Boolean(expandedClusters[cluster.id]);
              const limit = visibleLimits[cluster.id] ?? NS_PAGE_SIZE;
              const visibleNs = sortedNs.slice(0, limit);
              const remaining = Math.max(0, sortedNs.length - visibleNs.length);

              return (
                <div key={cluster.id} className="p-3">
                  <div className="flex items-center justify-between gap-2 px-1">
                    <button
                      type="button"
                      onClick={() => toggleCluster(cluster.id, isIdle)}
                      className="flex-1 min-w-0 flex items-center gap-2 text-left py-1 rounded-md hover:bg-slate-100/80 dark:hover:bg-slate-800/50 cursor-pointer"
                    >
                      {isExpanded ? (
                        <ChevronDown className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                      ) : (
                        <ChevronRight className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                      )}
                      <span className="font-mono text-xs font-semibold text-slate-900 dark:text-slate-100 truncate">
                        {cluster.name}
                      </span>
                      <span className="text-xs text-slate-500 dark:text-slate-400 truncate">
                        {cluster.provider} · {cluster.region}
                      </span>
                    </button>

                    <div className="flex items-center gap-2 shrink-0">
                      {isIdle ? (
                        <button
                          type="button"
                          onClick={() => {
                            setExpandedClusters((prev) => ({ ...prev, [cluster.id]: true }));
                            onActivateCluster?.(cluster.id);
                          }}
                          className="px-2.5 py-1 rounded-md border border-blue-200 dark:border-blue-800 bg-blue-50 dark:bg-blue-950/50 text-[11px] font-medium text-blue-700 dark:text-blue-300 hover:bg-blue-100 dark:hover:bg-blue-900/60 cursor-pointer"
                        >
                          Connect
                        </button>
                      ) : cluster.slow || cluster.lastError ? (
                        <div className="flex items-center gap-1.5">
                          <span
                            title={cluster.lastError ?? 'Cluster is responding slowly'}
                            className="inline-flex items-center gap-1 text-xs text-amber-700 dark:text-amber-400 font-medium"
                          >
                            <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
                            Slow
                          </span>
                          {onRetryCluster && (
                            <button
                              type="button"
                              onClick={() => onRetryCluster(cluster.id)}
                              title="Retry sync now"
                              aria-label={`Retry syncing ${cluster.name}`}
                              className="p-1 rounded-md border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300 hover:bg-amber-100 dark:hover:bg-amber-900/60 cursor-pointer"
                            >
                              <RotateCcw className="w-3 h-3" aria-hidden="true" />
                            </button>
                          )}
                        </div>
                      ) : cluster.watcherState === 'syncing' ? (
                        <span className="inline-flex items-center gap-1.5 text-xs text-blue-600 dark:text-blue-400 font-medium">
                          <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                          Syncing...
                        </span>
                      ) : (
                        <span
                          className={`text-xs font-medium tabular-nums ${
                            cluster.status === 'Healthy'
                              ? 'text-emerald-700 dark:text-emerald-400'
                              : 'text-amber-700 dark:text-amber-400'
                          }`}
                        >
                          {cluster.status} · {cluster.nodeCount} nodes · {totalNs} ns
                        </span>
                      )}
                    </div>
                  </div>

                  {isExpanded && (
                    <div className="mt-2">
                      {isIdle ? (
                        <div className="px-3 py-4 rounded-lg border border-dashed border-slate-300 dark:border-slate-700 bg-slate-50/70 dark:bg-[#0A0F1A] text-center text-xs text-slate-500 dark:text-slate-400">
                          Click <span className="font-medium text-slate-700 dark:text-slate-200">Connect</span> to start live watches and load namespaces for this cluster.
                        </div>
                      ) : sortedNs.length === 0 ? (
                        <div className="px-3 py-3 rounded-lg bg-slate-50/70 dark:bg-[#0A0F1A] text-center text-xs text-slate-500 dark:text-slate-400">
                          {cluster.watcherState === 'syncing'
                            ? 'Loading namespaces...'
                            : 'No matching namespaces.'}
                        </div>
                      ) : (
                        <>
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
                            {visibleNs.map((ns) => {
                              const isCurrent =
                                cluster.id === activeClusterId && ns === activeNamespace;
                              const podCount = counts[ns] ?? 0;
                              return (
                                <button
                                  key={ns}
                                  type="button"
                                  onClick={() => {
                                    onSelectContext(cluster.id, ns);
                                    onClose();
                                  }}
                                  className={`flex items-center justify-between gap-2 px-3 py-2 rounded-lg border text-left transition-colors cursor-pointer ${
                                    isCurrent
                                      ? 'bg-blue-50 dark:bg-blue-950/60 border-blue-300 dark:border-blue-700 text-blue-900 dark:text-blue-100'
                                      : 'bg-slate-50 dark:bg-[#0A0F1A] border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700 text-slate-700 dark:text-slate-300 hover:text-slate-900 dark:hover:text-slate-100'
                                  }`}
                                >
                                  <span
                                    className={`font-mono text-xs truncate ${
                                      podCount === 0 && !isCurrent ? 'opacity-75' : ''
                                    }`}
                                  >
                                    {ns}
                                  </span>
                                  <span className="flex items-center gap-1.5 shrink-0">
                                    <span className="text-[11px] font-mono tabular-nums text-slate-500 dark:text-slate-400">
                                      {podCount} pods
                                    </span>
                                    {isCurrent && (
                                      <Check className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400 shrink-0" />
                                    )}
                                  </span>
                                </button>
                              );
                            })}
                          </div>

                          {sortedNs.length > NS_PAGE_SIZE && (
                            <div className="mt-2 flex items-center justify-between gap-2 px-1 text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
                              <span>
                                Showing {visibleNs.length} of {sortedNs.length} namespaces
                              </span>
                              <div className="flex items-center gap-2">
                                {remaining > 0 && (
                                  <>
                                    <button
                                      type="button"
                                      onClick={() =>
                                        setVisibleLimits((prev) => ({
                                          ...prev,
                                          [cluster.id]: (prev[cluster.id] ?? NS_PAGE_SIZE) + 120,
                                        }))
                                      }
                                      className="font-medium text-blue-700 dark:text-blue-400 hover:underline cursor-pointer"
                                    >
                                      Show {Math.min(120, remaining)} more
                                    </button>
                                    {remaining > 120 && (
                                      <button
                                        type="button"
                                        onClick={() =>
                                          setVisibleLimits((prev) => ({
                                            ...prev,
                                            [cluster.id]: sortedNs.length,
                                          }))
                                        }
                                        className="font-medium text-slate-600 dark:text-slate-300 hover:underline cursor-pointer"
                                      >
                                        Show all
                                      </button>
                                    )}
                                  </>
                                )}
                              </div>
                            </div>
                          )}
                        </>
                      )}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
