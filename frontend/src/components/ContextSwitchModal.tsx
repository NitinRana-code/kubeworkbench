import { useEffect, useState } from 'react';
import { Check, Search, Server, X } from 'lucide-react';
import type { K8sClusterSummary } from '../types/k8s';

interface ContextSwitchModalProps {
  open: boolean;
  clusters: K8sClusterSummary[];
  activeClusterId: string;
  activeNamespace: string;
  onSelectContext: (clusterId: string, namespace: string) => void;
  onClose: () => void;
}

export function ContextSwitchModal({
  open,
  clusters,
  activeClusterId,
  activeNamespace,
  onSelectContext,
  onClose,
}: ContextSwitchModalProps) {
  const [query, setQuery] = useState('');

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const q = query.trim().toLowerCase();

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center pt-20 px-4 bg-slate-900/40 dark:bg-black/70 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-label="Switch Kubernetes Context"
      onClick={onClose}
    >
      <div
        className="w-full max-w-xl rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-[#0F1624] shadow-xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 py-3 border-b border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-[#121A2B]">
          <div className="flex items-center gap-2">
            <Server className="w-4 h-4 text-blue-600 dark:text-blue-400" aria-hidden="true" />
            <h2 className="font-display text-sm font-semibold text-slate-900 dark:text-slate-100">
              Switch Cluster & Namespace Context
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close context switcher"
            className="p-1.5 rounded-md text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-200/70 dark:hover:bg-slate-800 transition-colors cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-3 border-b border-slate-200 dark:border-slate-800">
          <div className="relative">
            <Search
              className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2"
              aria-hidden="true"
            />
            <input
              type="text"
              autoFocus
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter clusters, providers, regions, or namespaces..."
              className="w-full bg-slate-50 dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-lg pl-9 pr-3 py-2 text-xs text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            />
          </div>
        </div>

        <div className="max-h-96 overflow-y-auto divide-y divide-slate-200 dark:divide-slate-800">
          {clusters.map((cluster) => {
            const matchingNs = cluster.namespaces.filter(
              (ns) =>
                !q ||
                ns.toLowerCase().includes(q) ||
                cluster.name.toLowerCase().includes(q) ||
                cluster.provider.toLowerCase().includes(q) ||
                cluster.region.toLowerCase().includes(q)
            );
            if (matchingNs.length === 0) return null;

            return (
              <div key={cluster.id} className="p-3">
                <div className="flex items-center justify-between gap-2 mb-2 px-1">
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="font-mono text-xs font-semibold text-slate-900 dark:text-slate-100 truncate">
                      {cluster.name}
                    </span>
                    <span className="text-xs text-slate-500 dark:text-slate-400 truncate">
                      {cluster.provider} · {cluster.region}
                    </span>
                  </div>
                  <span
                    className={`text-xs font-medium tabular-nums shrink-0 ${
                      cluster.status === 'Healthy'
                        ? 'text-emerald-700 dark:text-emerald-400'
                        : 'text-amber-700 dark:text-amber-400'
                    }`}
                  >
                    {cluster.status} · {cluster.nodeCount} nodes
                  </span>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
                  {matchingNs.map((ns) => {
                    const isCurrent =
                      cluster.id === activeClusterId && ns === activeNamespace;
                    const podCount = cluster.namespacePodCounts?.[ns] ?? 0;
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
                        <span className="font-mono text-xs truncate">{ns}</span>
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
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
