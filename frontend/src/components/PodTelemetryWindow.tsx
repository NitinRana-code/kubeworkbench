import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  ChevronDown,
  MessageSquare,
  Pause,
  Play,
  Search,
  Terminal,
  Trash2,
  X,
} from 'lucide-react';
import type { K8sPod, PodLogEntry, PodMetricPoint } from '../types/k8s';
import { formatAge, formatTimeShort, getStatusTone } from '../utils/format';
import {
  type LogLevelFilter,
  type TelemetryPaneMode,
  loadTelemetryPreferences,
  saveTelemetryPreferences,
} from '../utils/preferences';
import { SearchableSelect } from './SearchableSelect';

interface PodTelemetryWindowProps {
  pods: K8sPod[];
  selectedPod: K8sPod | null;
  logs: PodLogEntry[];
  isDark?: boolean;
  onSelectPod: (podId: string) => void;
  onAskMcp: (prompt: string) => void;
  onClose?: () => void;
}

function MetricSparkChart({
  title,
  unit,
  currentValue,
  requestValue,
  limitValue,
  series,
  colorHex,
  fillHex,
  isDark,
}: {
  title: string;
  unit: string;
  currentValue: number;
  requestValue: number;
  limitValue: number;
  series: number[];
  colorHex: string;
  fillHex: string;
  isDark: boolean;
}) {
  const width = 340;
  const height = 96;
  const maxVal = Math.max(limitValue, ...series, 10);
  const pct = limitValue > 0 ? Math.min(100, Math.round((currentValue / limitValue) * 100)) : 0;

  const points = series.map((val, idx) => {
    const x = series.length <= 1 ? width : (idx / (series.length - 1)) * width;
    const y = height - Math.max(4, Math.min(height - 4, (val / maxVal) * (height - 12)));
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });

  const linePath = points.length > 0 ? `M ${points.join(' L ')}` : '';
  const areaPath =
    points.length > 0 ? `M 0,${height} L ${points.join(' L ')} L ${width},${height} Z` : '';

  const limitY = height - Math.max(4, Math.min(height - 4, (limitValue / maxVal) * (height - 12)));
  const requestY =
    height - Math.max(4, Math.min(height - 4, (requestValue / maxVal) * (height - 12)));

  return (
    <div className="bg-slate-50/80 dark:bg-[#0A0F1A] border border-slate-200 dark:border-slate-800 rounded-lg p-3 flex flex-col gap-2">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-xs font-medium text-slate-600 dark:text-slate-400">{title}</span>
        <div className="flex items-baseline gap-2 font-mono tabular-nums">
          <span className="text-sm font-semibold text-slate-900 dark:text-slate-100">
            {currentValue}
            {unit}
          </span>
          <span className="text-[11px] text-slate-500 dark:text-slate-400">
            / {limitValue}
            {unit} ({pct}%)
          </span>
        </div>
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="w-full h-24 overflow-visible"
        preserveAspectRatio="none"
      >
        <line
          x1={0}
          y1={limitY}
          x2={width}
          y2={limitY}
          stroke={isDark ? '#475569' : '#94A3B8'}
          strokeWidth={1}
          strokeDasharray="3 3"
        />
        <line
          x1={0}
          y1={requestY}
          x2={width}
          y2={requestY}
          stroke={isDark ? '#334155' : '#CBD5E1'}
          strokeWidth={1}
          strokeDasharray="2 4"
        />
        {areaPath && <path d={areaPath} fill={fillHex} />}
        {linePath && (
          <path d={linePath} fill="none" stroke={colorHex} strokeWidth={1.75} />
        )}
      </svg>

      <div className="flex items-center justify-between text-[11px] text-slate-500 dark:text-slate-400 font-mono tabular-nums">
        <span>
          Req: {requestValue}
          {unit}
        </span>
        <span>
          Lim: {limitValue}
          {unit}
        </span>
      </div>
    </div>
  );
}

export function PodTelemetryWindow({
  pods,
  selectedPod,
  logs,
  isDark = false,
  onSelectPod,
  onAskMcp,
  onClose,
}: PodTelemetryWindowProps) {
  const initialPrefs = useMemo(() => loadTelemetryPreferences(), []);
  const [paneMode, setPaneMode] = useState<TelemetryPaneMode>(initialPrefs.paneMode);
  const [selectedContainer, setSelectedContainer] = useState<string>('all');
  const [levelFilter, setLevelFilter] = useState<LogLevelFilter>(initialPrefs.levelFilter);
  const [logSearch, setLogSearch] = useState('');
  const [paused, setPaused] = useState(false);
  const [frozenLogs, setFrozenLogs] = useState<PodLogEntry[] | null>(null);
  const [clearedBeforeId, setClearedBeforeId] = useState<string | null>(null);

  useEffect(() => {
    saveTelemetryPreferences({ paneMode, levelFilter });
  }, [paneMode, levelFilter]);

  const logScrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setSelectedContainer('all');
    setPaused(false);
    setFrozenLogs(null);
    setClearedBeforeId(null);
  }, [selectedPod?.id]);

  const activeLogs = paused && frozenLogs ? frozenLogs : logs;

  const filteredLogs = useMemo(() => {
    let list = activeLogs;
    if (clearedBeforeId) {
      const idx = list.findIndex((l) => l.id === clearedBeforeId);
      if (idx !== -1) {
        list = list.slice(idx + 1);
      }
    }
    const q = logSearch.trim().toLowerCase();
    return list.filter((entry) => {
      if (selectedContainer !== 'all' && entry.container !== selectedContainer) return false;
      if (levelFilter !== 'ALL' && entry.level !== levelFilter) return false;
      if (q && !entry.message.toLowerCase().includes(q) && !entry.container.toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
  }, [activeLogs, clearedBeforeId, selectedContainer, levelFilter, logSearch]);

  useEffect(() => {
    if (!paused && logScrollRef.current) {
      logScrollRef.current.scrollTop = logScrollRef.current.scrollHeight;
    }
  }, [filteredLogs.length, paused]);

  const togglePause = () => {
    if (!paused) {
      setFrozenLogs(logs);
      setPaused(true);
    } else {
      setFrozenLogs(null);
      setPaused(false);
    }
  };

  if (!selectedPod) {
    return (
      <section className="relative flex flex-col h-full bg-white dark:bg-[#0F1624] border border-slate-200 dark:border-slate-800 rounded-lg items-center justify-center p-6 text-center shadow-xs">
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Pod Telemetry tab"
            className="absolute top-2.5 right-3 p-1.5 rounded-md text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        )}
        <Terminal className="w-7 h-7 text-slate-400 dark:text-slate-500 mb-2" aria-hidden="true" />
        <p className="text-sm font-medium text-slate-700 dark:text-slate-300">No pod selected</p>
        <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
          Select a pod in the cluster topology graph to stream live logs and resource metrics.
        </p>
      </section>
    );
  }

  const tone = getStatusTone(selectedPod.status);
  const history: PodMetricPoint[] = selectedPod.metricsHistory;
  const latestPoint = history[history.length - 1];

  return (
    <section
      aria-label="Pod Live Logs and Resource Metrics"
      className="flex flex-col h-full bg-white dark:bg-[#0F1624] border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden shadow-xs"
    >
      {/* Telemetry Header */}
      <div className="shrink-0 px-4 py-2 border-b border-slate-200 dark:border-slate-800 bg-gradient-to-r from-emerald-50/75 via-teal-50/40 to-slate-50/80 dark:from-[#0F1B24] dark:via-[#111A2B] dark:to-[#121A2B] flex items-start justify-between gap-2">
        <div className="flex-1 min-w-0 flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
          <div className="flex flex-wrap items-center gap-2.5 min-w-0">
            <Terminal className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0" aria-hidden="true" />
            <h2 className="font-display text-sm font-semibold text-slate-900 dark:text-slate-100 whitespace-nowrap">
              Pod Logs & Metrics
            </h2>

            <div className="min-w-[160px] max-w-[240px]">
              {pods.length > 10 ? (
                <SearchableSelect
                  ariaLabel="Select Pod"
                  value={selectedPod.id}
                  displayLabel={`${selectedPod.name} (${selectedPod.status})`}
                  options={pods.map((p) => ({
                    value: p.id,
                    label: p.name,
                    badge: p.status,
                    sublabel: p.nodeName && p.nodeName !== 'unscheduled' ? p.nodeName.split('.')[0] : undefined,
                  }))}
                  placeholder={`Filter ${pods.length} pods...`}
                  accent="emerald"
                  compact
                  initialLimit={50}
                  dropdownWidthClass="w-72"
                  onChange={onSelectPod}
                />
              ) : (
                <div className="relative">
                  <select
                    aria-label="Select Pod"
                    value={selectedPod.id}
                    onChange={(e) => onSelectPod(e.target.value)}
                    className="appearance-none bg-white dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-md pl-2.5 pr-7 py-1 text-xs font-mono text-slate-900 dark:text-slate-100 focus:outline-none focus-visible:ring-1 focus-visible:ring-emerald-600 cursor-pointer max-w-[240px]"
                  >
                    {pods.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name} ({p.status})
                      </option>
                    ))}
                  </select>
                  <ChevronDown
                    className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400 pointer-events-none absolute right-2 top-1/2 -translate-y-1/2"
                    aria-hidden="true"
                  />
                </div>
              )}
            </div>

            <div className="hidden xl:flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400 tabular-nums whitespace-nowrap">
              <span className={`font-semibold ${tone.textClass}`}>{selectedPod.status}</span>
              <span aria-hidden="true">·</span>
              <span className="font-mono text-slate-700 dark:text-slate-300">{selectedPod.ip}</span>
              <span aria-hidden="true">·</span>
              <span>Restarts: {selectedPod.restarts}</span>
              <span aria-hidden="true">·</span>
              <span>Age: {formatAge(selectedPod.ageSeconds)}</span>
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <div className="flex items-center gap-0.5 p-0.5 bg-slate-100 dark:bg-[#0A0F1A] border border-slate-200 dark:border-slate-800 rounded-md">
              {(
                [
                  { id: 'split', label: 'Split' },
                  { id: 'metrics', label: 'Metrics' },
                  { id: 'logs', label: 'Logs' },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setPaneMode(tab.id)}
                  className={`px-2 py-1 rounded text-xs transition-colors cursor-pointer ${
                    paneMode === tab.id
                      ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 font-medium shadow-2xs'
                      : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
                  }`}
                >
                  {tab.label}
                </button>
              ))}
            </div>

            <button
              type="button"
              onClick={() =>
                onAskMcp(
                  `Inspect logs and resource usage for pod "${selectedPod.name}" in namespace "${selectedPod.namespace}".`
                )
              }
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-emerald-50 dark:bg-emerald-950/50 hover:bg-emerald-100 dark:hover:bg-emerald-900/60 border border-emerald-200 dark:border-emerald-800 text-xs font-medium text-emerald-700 dark:text-emerald-300 transition-colors cursor-pointer whitespace-nowrap"
            >
              <MessageSquare className="w-3.5 h-3.5" aria-hidden="true" />
              Diagnose
            </button>
          </div>
        </div>

        {onClose && (
          <button
            type="button"
            onClick={onClose}
            title="Close Pod Telemetry tab"
            aria-label="Close Pod Telemetry tab"
            className="shrink-0 p-1.5 rounded-md text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/70 dark:hover:bg-slate-800 transition-colors cursor-pointer"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        )}
      </div>

      {/* Main Content Split */}
      <div className="flex-1 min-h-0 flex flex-col lg:flex-row divide-y lg:divide-y-0 lg:divide-x divide-slate-200 dark:divide-slate-800 overflow-hidden">
        {(paneMode === 'split' || paneMode === 'metrics') && (
          <div
            className={`${
              paneMode === 'split' ? 'lg:w-[42%] shrink-0' : 'w-full'
            } p-3 overflow-y-auto flex flex-col gap-3 bg-white dark:bg-[#0F1624]`}
          >
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-1 gap-3">
              <MetricSparkChart
                title="CPU Utilization"
                unit="m"
                currentValue={selectedPod.cpuCurrentMillicores}
                requestValue={selectedPod.cpuRequestMillicores}
                limitValue={selectedPod.cpuLimitMillicores}
                series={history.map((h) => h.cpuMillicores)}
                colorHex={isDark ? '#60A5FA' : '#2563EB'}
                fillHex={isDark ? 'rgba(96, 165, 250, 0.16)' : 'rgba(37, 99, 235, 0.12)'}
                isDark={isDark}
              />
              <MetricSparkChart
                title="Memory RSS"
                unit="Mi"
                currentValue={selectedPod.memCurrentMiB}
                requestValue={selectedPod.memRequestMiB}
                limitValue={selectedPod.memLimitMiB}
                series={history.map((h) => h.memMiB)}
                colorHex={
                  selectedPod.status === 'CrashLoopBackOff'
                    ? isDark
                      ? '#FB7185'
                      : '#E11D48'
                    : isDark
                    ? '#A78BFA'
                    : '#7C3AED'
                }
                fillHex={
                  selectedPod.status === 'CrashLoopBackOff'
                    ? isDark
                      ? 'rgba(251, 113, 133, 0.16)'
                      : 'rgba(225, 29, 72, 0.12)'
                    : isDark
                    ? 'rgba(167, 139, 250, 0.16)'
                    : 'rgba(124, 58, 237, 0.12)'
                }
                isDark={isDark}
              />
            </div>

            <div className="grid grid-cols-3 gap-2 pt-1 text-xs bg-gradient-to-r from-teal-50/60 via-indigo-50/50 to-violet-50/60 dark:from-[#0A0F1A] dark:via-[#0D1322] dark:to-[#111326] border border-slate-200 dark:border-slate-800 rounded-lg p-2.5 tabular-nums">
              <div>
                <div className="text-[11px] text-teal-700/80 dark:text-teal-400/80 font-medium">Net Rx</div>
                <div className="font-mono text-teal-700 dark:text-teal-400 font-semibold mt-0.5">
                  {latestPoint?.networkRxKBps ?? 0} KB/s
                </div>
              </div>
              <div>
                <div className="text-[11px] text-indigo-700/80 dark:text-indigo-400/80 font-medium">Net Tx</div>
                <div className="font-mono text-indigo-700 dark:text-indigo-400 font-semibold mt-0.5">
                  {latestPoint?.networkTxKBps ?? 0} KB/s
                </div>
              </div>
              <div>
                <div className="text-[11px] text-violet-700/80 dark:text-violet-400/80 font-medium">Node</div>
                <div
                  className="font-mono text-slate-900 dark:text-slate-200 font-medium mt-0.5 truncate"
                  title={selectedPod.nodeName}
                >
                  {selectedPod.nodeName.split('.')[0]}
                </div>
              </div>
            </div>

            {selectedPod.lastEvent && (
              <div className="rounded-lg border border-amber-300 dark:border-amber-500/40 bg-amber-50 dark:bg-amber-950/40 px-3 py-2 text-xs text-amber-900 dark:text-amber-200">
                <span className="font-semibold">Pod Event:</span> {selectedPod.lastEvent}
              </div>
            )}
          </div>
        )}

        {(paneMode === 'split' || paneMode === 'logs') && (
          <div className="flex-1 min-w-0 min-h-0 flex flex-col bg-[#F8FAFC] dark:bg-[#080C15]">
            {/* Logs Toolbar */}
            <div className="shrink-0 px-3 py-2 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-[#0F1624] flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <div className="inline-flex items-center gap-1.5 text-xs text-slate-600 dark:text-slate-400">
                  <Activity
                    className={`w-3.5 h-3.5 ${
                      paused
                        ? 'text-amber-600 dark:text-amber-400'
                        : 'text-emerald-600 dark:text-emerald-400'
                    }`}
                    aria-hidden="true"
                  />
                  <span>{paused ? 'Paused' : 'Streaming'}</span>
                </div>

                <select
                  aria-label="Container filter"
                  value={selectedContainer}
                  onChange={(e) => setSelectedContainer(e.target.value)}
                  className="bg-slate-50 dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded px-2 py-1 text-xs font-mono text-slate-800 dark:text-slate-200 focus:outline-none cursor-pointer"
                >
                  <option value="all">all containers</option>
                  {selectedPod.containers.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>

                <div className="flex items-center gap-0.5 p-0.5 bg-slate-100 dark:bg-[#0A0F1A] border border-slate-200 dark:border-slate-800 rounded">
                  {(['ALL', 'INFO', 'WARN', 'ERROR'] as const).map((lvl) => (
                    <button
                      key={lvl}
                      type="button"
                      onClick={() => setLevelFilter(lvl)}
                      className={`px-1.5 py-0.5 rounded text-[11px] font-mono cursor-pointer ${
                        levelFilter === lvl
                          ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 font-semibold shadow-2xs'
                          : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
                      }`}
                    >
                      {lvl}
                    </button>
                  ))}
                </div>
              </div>

              <div className="flex items-center gap-1.5">
                <div className="relative">
                  <Search
                    className="w-3 h-3 text-slate-400 absolute left-2 top-1/2 -translate-y-1/2"
                    aria-hidden="true"
                  />
                  <input
                    type="text"
                    value={logSearch}
                    onChange={(e) => setLogSearch(e.target.value)}
                    placeholder="Grep logs..."
                    className="w-28 sm:w-36 bg-slate-50 dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded pl-6 pr-2 py-1 text-xs font-mono text-slate-800 dark:text-slate-200 placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:outline-none focus-visible:ring-1 focus-visible:ring-blue-600"
                  />
                </div>

                <button
                  type="button"
                  onClick={togglePause}
                  className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-300 dark:border-slate-700 bg-white dark:bg-[#0A0F1A] hover:bg-slate-50 dark:hover:bg-slate-800 text-xs text-slate-700 dark:text-slate-300 cursor-pointer"
                >
                  {paused ? <Play className="w-3 h-3" /> : <Pause className="w-3 h-3" />}
                  {paused ? 'Resume' : 'Pause'}
                </button>

                <button
                  type="button"
                  onClick={() => {
                    const last = activeLogs[activeLogs.length - 1];
                    if (last) setClearedBeforeId(last.id);
                  }}
                  title="Clear visible logs"
                  aria-label="Clear visible logs"
                  className="p-1.5 rounded border border-slate-300 dark:border-slate-700 bg-white dark:bg-[#0A0F1A] hover:bg-slate-50 dark:hover:bg-slate-800 text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 cursor-pointer"
                >
                  <Trash2 className="w-3 h-3" />
                </button>
              </div>
            </div>

            {/* Log Lines */}
            <div
              ref={logScrollRef}
              className="flex-1 overflow-y-auto p-3 font-mono text-xs leading-relaxed space-y-1"
            >
              {filteredLogs.length === 0 ? (
                <div className="text-slate-500 py-6 text-center">
                  No matching log lines in buffer.
                </div>
              ) : (
                filteredLogs.map((entry) => {
                  const lvlColor =
                    entry.level === 'ERROR'
                      ? 'text-rose-700 dark:text-rose-400'
                      : entry.level === 'WARN'
                      ? 'text-amber-700 dark:text-amber-400'
                      : entry.level === 'DEBUG'
                      ? 'text-sky-600 dark:text-sky-400'
                      : 'text-emerald-700 dark:text-emerald-400';

                  const rowTint =
                    entry.level === 'ERROR'
                      ? 'bg-rose-50/70 dark:bg-rose-950/25 hover:bg-rose-100/70 dark:hover:bg-rose-950/40'
                      : entry.level === 'WARN'
                      ? 'bg-amber-50/70 dark:bg-amber-950/25 hover:bg-amber-100/70 dark:hover:bg-amber-950/40'
                      : 'hover:bg-slate-200/50 dark:hover:bg-slate-800/40';

                  return (
                    <div
                      key={entry.id}
                      className={`flex items-start gap-2.5 px-1.5 py-0.5 rounded ${rowTint}`}
                    >
                      <span className="text-slate-400 dark:text-slate-500 shrink-0 tabular-nums">
                        {formatTimeShort(entry.timestamp)}
                      </span>
                      <span className={`shrink-0 w-11 font-semibold ${lvlColor}`}>
                        {entry.level}
                      </span>
                      <span className="text-blue-700 dark:text-sky-400 shrink-0">
                        [{entry.container}]
                      </span>
                      <span className="text-slate-800 dark:text-slate-200 break-words">
                        {entry.message}
                      </span>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
