import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Box,
  ChevronRight,
  Clock,
  Cpu,
  Database,
  ExternalLink,
  Globe,
  HardDrive,
  Info,
  KeyRound,
  Layers,
  Loader2,
  Map as MapIcon,
  Maximize2,
  MessageSquare,
  Minus,
  Network,
  Plus,
  RotateCcw,
  Search,
  ShieldCheck,
  X,
} from 'lucide-react';
import type {
  K8sClusterState,
  ResourceKind,
  ResourceStatus,
  TopologyEdge,
  TopologyNode,
} from '../types/k8s';
import { buildTopologyGraph, getStatusTone } from '../utils/format';
import {
  type TopologyCompactPreference,
  type TopologyFilterMode,
  loadTopologyPreferences,
  saveTopologyPreferences,
} from '../utils/preferences';

interface TopologyGraphProps {
  cluster: K8sClusterState | null;
  namespace: string;
  selectedPodId: string | null;
  isDark?: boolean;
  onSelectPod: (podId: string) => void;
  onAskMcp: (prompt: string) => void;
  onClose?: () => void;
}

type ViewFilterMode = TopologyFilterMode;

const PADDING_X = 44;
const PADDING_Y = 58;
const NODE_ZONE_EXTRA_GAP = 48;
const MIN_ZOOM = 0.25;
const MAX_ZOOM = 1.65;
const DRAG_THRESHOLD_PX = 5;

function getHeadlampUrl(clusterId: string, namespace: string, kind: string, name: string): string {
  const kindMap: Record<string, string> = {
    Deployment: 'deployments',
    StatefulSet: 'statefulsets',
    DaemonSet: 'daemonsets',
    Pod: 'pods',
    Service: 'services',
    Ingress: 'ingresses',
    ConfigMap: 'configmaps',
    Secret: 'secrets',
    PersistentVolumeClaim: 'persistentvolumeclaims',
    Node: 'nodes',
    Job: 'jobs',
    CronJob: 'cronjobs',
  };
  const kindKey = kindMap[kind] || `${kind.toLowerCase()}s`;
  return `https://demo.headlamp.dev/c/${encodeURIComponent(clusterId)}/namespaces/${encodeURIComponent(namespace)}/${encodeURIComponent(kindKey)}/${encodeURIComponent(name)}`;
}

const NODE_PALETTE = [
  {
    name: 'Violet',
    lightHex: '#7C3AED',
    darkHex: '#A78BFA',
    swatchCls: 'bg-violet-500',
    iconCls: 'text-violet-600 dark:text-violet-400',
    cardCls:
      'border-t-2 border-t-violet-500 bg-violet-50/70 dark:bg-violet-950/30 border-violet-300/80 dark:border-violet-700/70 hover:border-violet-400',
    tagCls: 'text-violet-700 dark:text-violet-300',
  },
  {
    name: 'Sky',
    lightHex: '#0284C7',
    darkHex: '#38BDF8',
    swatchCls: 'bg-sky-500',
    iconCls: 'text-sky-600 dark:text-sky-400',
    cardCls:
      'border-t-2 border-t-sky-500 bg-sky-50/70 dark:bg-sky-950/30 border-sky-300/80 dark:border-sky-700/70 hover:border-sky-400',
    tagCls: 'text-sky-700 dark:text-sky-300',
  },
  {
    name: 'Emerald',
    lightHex: '#059669',
    darkHex: '#34D399',
    swatchCls: 'bg-emerald-500',
    iconCls: 'text-emerald-600 dark:text-emerald-400',
    cardCls:
      'border-t-2 border-t-emerald-500 bg-emerald-50/70 dark:bg-emerald-950/30 border-emerald-300/80 dark:border-emerald-700/70 hover:border-emerald-400',
    tagCls: 'text-emerald-700 dark:text-emerald-300',
  },
  {
    name: 'Rose',
    lightHex: '#DB2777',
    darkHex: '#F472B6',
    swatchCls: 'bg-pink-500',
    iconCls: 'text-pink-600 dark:text-pink-400',
    cardCls:
      'border-t-2 border-t-pink-500 bg-pink-50/70 dark:bg-pink-950/30 border-pink-300/80 dark:border-pink-700/70 hover:border-pink-400',
    tagCls: 'text-pink-700 dark:text-pink-300',
  },
  {
    name: 'Orange',
    lightHex: '#EA580C',
    darkHex: '#FB923C',
    swatchCls: 'bg-orange-500',
    iconCls: 'text-orange-600 dark:text-orange-400',
    cardCls:
      'border-t-2 border-t-orange-500 bg-orange-50/70 dark:bg-orange-950/30 border-orange-300/80 dark:border-orange-700/70 hover:border-orange-400',
    tagCls: 'text-orange-700 dark:text-orange-300',
  },
  {
    name: 'Teal',
    lightHex: '#0D9488',
    darkHex: '#2DD4BF',
    swatchCls: 'bg-teal-500',
    iconCls: 'text-teal-600 dark:text-teal-400',
    cardCls:
      'border-t-2 border-t-teal-500 bg-teal-50/70 dark:bg-teal-950/30 border-teal-300/80 dark:border-teal-700/70 hover:border-teal-400',
    tagCls: 'text-teal-700 dark:text-teal-300',
  },
] as const;

const BASE_COLUMNS = [
  {
    title: 'Ingress',
    cls: 'text-sky-700 dark:text-sky-400 border-sky-200 dark:border-sky-800/70',
  },
  {
    title: 'Services',
    cls: 'text-indigo-700 dark:text-indigo-400 border-indigo-200 dark:border-indigo-800/70',
  },
  {
    title: 'Workloads',
    cls: 'text-blue-700 dark:text-blue-400 border-blue-200 dark:border-blue-800/70',
  },
  {
    title: 'Pods',
    cls: 'text-emerald-700 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800/70',
  },
];

const LEGEND_EDGES = [
  {
    label: 'Routes traffic',
    relation: 'Ingress -> Service',
    lightColor: '#0284C7',
    darkColor: '#38BDF8',
    dashed: false,
  },
  {
    label: 'Selects target',
    relation: 'Service -> Pod',
    lightColor: '#4F46E5',
    darkColor: '#818CF8',
    dashed: false,
  },
  {
    label: 'Controller owns',
    relation: 'Workload -> Pod',
    lightColor: '#2563EB',
    darkColor: '#60A5FA',
    dashed: false,
  },
  {
    label: 'Mounts / uses',
    relation: 'Config, Secret, PVC, SA',
    lightColor: '#0D9488',
    darkColor: '#2DD4BF',
    dashed: true,
  },
  {
    label: 'Scheduled on',
    relation: 'Colored by target Node',
    lightColor: '#7C3AED',
    darkColor: '#A78BFA',
    dashed: false,
  },
] as const;

const LEGEND_KINDS: Array<{ kind: ResourceKind; label: string; swatchCls: string }> = [
  { kind: 'Ingress', label: 'Ingress', swatchCls: 'bg-sky-500' },
  { kind: 'Service', label: 'Service', swatchCls: 'bg-indigo-500' },
  { kind: 'Deployment', label: 'Deployment', swatchCls: 'bg-blue-600' },
  { kind: 'StatefulSet', label: 'StatefulSet', swatchCls: 'bg-violet-600' },
  { kind: 'DaemonSet', label: 'DaemonSet', swatchCls: 'bg-fuchsia-600' },
  { kind: 'Job', label: 'Job', swatchCls: 'bg-orange-500' },
  { kind: 'CronJob', label: 'CronJob', swatchCls: 'bg-lime-600' },
  { kind: 'Pod', label: 'Pod', swatchCls: 'bg-emerald-500' },
  { kind: 'ConfigMap', label: 'ConfigMap', swatchCls: 'bg-cyan-500' },
  { kind: 'Secret', label: 'Secret', swatchCls: 'bg-amber-500' },
  { kind: 'PVC', label: 'PVC', swatchCls: 'bg-teal-500' },
  { kind: 'ServiceAccount', label: 'ServiceAcct', swatchCls: 'bg-pink-500' },
];

const LEGEND_STATUSES = [
  { label: 'Running / Ready', swatchCls: 'bg-emerald-500', textCls: 'text-emerald-700 dark:text-emerald-400' },
  { label: 'Pending / Degraded', swatchCls: 'bg-amber-500', textCls: 'text-amber-700 dark:text-amber-400' },
  { label: 'Error / Terminating', swatchCls: 'bg-rose-500', textCls: 'text-rose-700 dark:text-rose-400' },
];

function KindIcon({ kind, className }: { kind: ResourceKind; className?: string }) {
  const cls = 'w-3.5 h-3.5 shrink-0';
  switch (kind) {
    case 'Ingress':
      return <Globe className={`${cls} ${className ?? 'text-sky-600 dark:text-sky-400'}`} aria-hidden="true" />;
    case 'Service':
      return <Network className={`${cls} ${className ?? 'text-indigo-600 dark:text-indigo-400'}`} aria-hidden="true" />;
    case 'Deployment':
      return <Layers className={`${cls} ${className ?? 'text-blue-600 dark:text-blue-400'}`} aria-hidden="true" />;
    case 'StatefulSet':
      return <Layers className={`${cls} ${className ?? 'text-violet-600 dark:text-violet-400'}`} aria-hidden="true" />;
    case 'DaemonSet':
      return <Layers className={`${cls} ${className ?? 'text-fuchsia-600 dark:text-fuchsia-400'}`} aria-hidden="true" />;
    case 'Job':
      return <Clock className={`${cls} ${className ?? 'text-orange-600 dark:text-orange-400'}`} aria-hidden="true" />;
    case 'CronJob':
      return <Clock className={`${cls} ${className ?? 'text-lime-600 dark:text-lime-400'}`} aria-hidden="true" />;
    case 'Pod':
      return <Box className={`${cls} ${className ?? 'text-emerald-600 dark:text-emerald-400'}`} aria-hidden="true" />;
    case 'ConfigMap':
      return <Database className={`${cls} ${className ?? 'text-cyan-600 dark:text-cyan-400'}`} aria-hidden="true" />;
    case 'Secret':
      return <KeyRound className={`${cls} ${className ?? 'text-amber-600 dark:text-amber-400'}`} aria-hidden="true" />;
    case 'PVC':
    case 'PersistentVolumeClaim':
      return <HardDrive className={`${cls} ${className ?? 'text-teal-600 dark:text-teal-400'}`} aria-hidden="true" />;
    case 'ServiceAccount':
      return <ShieldCheck className={`${cls} ${className ?? 'text-pink-600 dark:text-pink-400'}`} aria-hidden="true" />;
    case 'Node':
      return <Cpu className={`${cls} ${className ?? 'text-violet-600 dark:text-violet-400'}`} aria-hidden="true" />;
  }
}

function getKindMinimapColor(kind: ResourceKind, status: ResourceStatus, nodePaletteIdx?: number): string {
  if (kind === 'Node' && nodePaletteIdx !== undefined) {
    return NODE_PALETTE[nodePaletteIdx % NODE_PALETTE.length].lightHex;
  }
  if (kind === 'Pod') {
    if (status === 'CrashLoopBackOff' || status === 'Terminating') return '#E11D48';
    if (status === 'Pending' || status === 'Degraded') return '#D97706';
    return '#10B981';
  }
  switch (kind) {
    case 'Ingress':
      return '#0EA5E9';
    case 'Service':
      return '#6366F1';
    case 'Deployment':
      return '#2563EB';
    case 'StatefulSet':
      return '#7C3AED';
    case 'DaemonSet':
      return '#C026D3';
    case 'Job':
      return '#F97316';
    case 'CronJob':
      return '#65A30D';
    case 'ConfigMap':
      return '#06B6D4';
    case 'Secret':
      return '#F59E0B';
    case 'PVC':
    case 'PersistentVolumeClaim':
      return '#14B8A6';
    case 'ServiceAccount':
      return '#EC4899';
    default:
      return '#64748B';
  }
}

function getKindCardStyle(
  kind: ResourceKind,
  status: ResourceStatus,
  isSelected: boolean,
  nodePaletteIdx?: number
): string {
  if (isSelected) {
    return 'border-t-2 border-t-blue-600 bg-blue-50/95 dark:bg-[#16233D] border-blue-600 dark:border-blue-500 shadow-sm';
  }
  if (kind === 'Node' && nodePaletteIdx !== undefined) {
    return NODE_PALETTE[nodePaletteIdx % NODE_PALETTE.length].cardCls;
  }
  if (kind === 'Pod') {
    if (status === 'CrashLoopBackOff' || status === 'Terminating') {
      return 'border-t-2 border-t-rose-500 bg-rose-50/75 dark:bg-rose-950/30 border-rose-300 dark:border-rose-800/70 hover:border-rose-400';
    }
    if (status === 'Pending' || status === 'Degraded') {
      return 'border-t-2 border-t-amber-500 bg-amber-50/75 dark:bg-amber-950/30 border-amber-300 dark:border-amber-800/70 hover:border-amber-400';
    }
    return 'border-t-2 border-t-emerald-500 bg-emerald-50/55 dark:bg-emerald-950/25 border-emerald-200/90 dark:border-emerald-800/60 hover:border-emerald-400';
  }
  switch (kind) {
    case 'Ingress':
      return 'border-t-2 border-t-sky-500 bg-sky-50/65 dark:bg-sky-950/25 border-sky-200/90 dark:border-sky-800/60 hover:border-sky-400';
    case 'Service':
      return 'border-t-2 border-t-indigo-500 bg-indigo-50/65 dark:bg-indigo-950/25 border-indigo-200/90 dark:border-indigo-800/60 hover:border-indigo-400';
    case 'Deployment':
      return 'border-t-2 border-t-blue-600 bg-blue-50/60 dark:bg-blue-950/25 border-blue-200/90 dark:border-blue-800/60 hover:border-blue-400';
    case 'StatefulSet':
      return 'border-t-2 border-t-violet-600 bg-violet-50/60 dark:bg-violet-950/25 border-violet-200/90 dark:border-violet-800/60 hover:border-violet-400';
    case 'DaemonSet':
      return 'border-t-2 border-t-fuchsia-600 bg-fuchsia-50/60 dark:bg-fuchsia-950/25 border-fuchsia-200/90 dark:border-fuchsia-800/60 hover:border-fuchsia-400';
    case 'Job':
      return 'border-t-2 border-t-orange-500 bg-orange-50/60 dark:bg-orange-950/25 border-orange-200/90 dark:border-orange-800/60 hover:border-orange-400';
    case 'CronJob':
      return 'border-t-2 border-t-lime-600 bg-lime-50/60 dark:bg-lime-950/25 border-lime-200/90 dark:border-lime-800/60 hover:border-lime-400';
    case 'ConfigMap':
      return 'border-t-2 border-t-cyan-500 bg-cyan-50/60 dark:bg-cyan-950/25 border-cyan-200/90 dark:border-cyan-800/60 hover:border-cyan-400';
    case 'Secret':
      return 'border-t-2 border-t-amber-500 bg-amber-50/65 dark:bg-amber-950/25 border-amber-200/90 dark:border-amber-800/60 hover:border-amber-400';
    case 'PVC':
    case 'PersistentVolumeClaim':
      return 'border-t-2 border-t-teal-500 bg-teal-50/65 dark:bg-teal-950/25 border-teal-200/90 dark:border-teal-800/60 hover:border-teal-400';
    case 'ServiceAccount':
      return 'border-t-2 border-t-pink-500 bg-pink-50/60 dark:bg-pink-950/25 border-pink-200/90 dark:border-pink-800/60 hover:border-pink-400';
    case 'Node':
      return 'border-t-2 border-t-violet-500 bg-violet-50/60 dark:bg-violet-950/25 border-violet-200/90 dark:border-violet-800/60 hover:border-violet-400';
    default:
      return 'border-t-2 border-t-slate-400 bg-white dark:bg-[#121A2B] border-slate-200 dark:border-slate-800 hover:border-slate-400';
  }
}

function getEdgeStroke(
  edge: TopologyEdge,
  isDark: boolean,
  nodePaletteMap: Map<string, number>
): { color: string; markerId: string } {
  if (edge.relation === 'scheduled-on') {
    const nodeIdx = nodePaletteMap.get(edge.target);
    if (nodeIdx !== undefined) {
      const pal = NODE_PALETTE[nodeIdx % NODE_PALETTE.length];
      return {
        color: isDark ? pal.darkHex : pal.lightHex,
        markerId: `arrow-node-${nodeIdx % NODE_PALETTE.length}`,
      };
    }
    return { color: isDark ? '#A78BFA' : '#7C3AED', markerId: 'arrow-violet' };
  }
  switch (edge.relation) {
    case 'routes-to':
      return { color: isDark ? '#38BDF8' : '#0284C7', markerId: 'arrow-sky' };
    case 'selects':
      return { color: isDark ? '#818CF8' : '#4F46E5', markerId: 'arrow-indigo' };
    case 'owns':
      return { color: isDark ? '#60A5FA' : '#2563EB', markerId: 'arrow-blue' };
    case 'mounts':
      return { color: isDark ? '#2DD4BF' : '#0D9488', markerId: 'arrow-teal' };
    default:
      return { color: isDark ? '#475569' : '#94A3B8', markerId: 'arrow-muted' };
  }
}

function isIssueStatus(status: ResourceStatus): boolean {
  return (
    status === 'CrashLoopBackOff' ||
    status === 'Terminating' ||
    status === 'Pending' ||
    status === 'Degraded' ||
    status === 'SchedulingDisabled'
  );
}

export function TopologyGraph({
  cluster,
  namespace,
  selectedPodId,
  isDark = false,
  onSelectPod,
  onAskMcp,
  onClose,
}: TopologyGraphProps) {
  const initialPrefs = useMemo(() => loadTopologyPreferences(), []);

  const [showNodes, setShowNodes] = useState(initialPrefs.showNodes);
  const [showConfigs, setShowConfigs] = useState(initialPrefs.showConfigs);
  const [showPvcs, setShowPvcs] = useState(initialPrefs.showPvcs);
  const [showLegend, setShowLegend] = useState(initialPrefs.showLegend);
  const [showMinimap, setShowMinimap] = useState(initialPrefs.showMinimap);
  const [compactPreference, setCompactPreference] = useState<TopologyCompactPreference>(
    initialPrefs.compactPreference
  );
  const [filterMode, setFilterMode] = useState<ViewFilterMode>(initialPrefs.filterMode);
  const [searchQuery, setSearchQuery] = useState('');
  const [matchCursor, setMatchCursor] = useState(0);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null);

  useEffect(() => {
    saveTopologyPreferences({
      showNodes,
      showConfigs,
      showPvcs,
      showLegend,
      showMinimap,
      compactPreference,
      filterMode,
    });
  }, [showNodes, showConfigs, showPvcs, showLegend, showMinimap, compactPreference, filterMode]);

  const [zoom, setZoom] = useState(0.88);
  const [pan, setPan] = useState({ x: 18, y: 12 });
  const [customPositions, setCustomPositions] = useState<Record<string, { x: number; y: number }>>({});
  const [pointerAction, setPointerAction] = useState<'pan' | 'node' | null>(null);
  const [draggingNodeId, setDraggingNodeId] = useState<string | null>(null);
  const [viewportSize, setViewportSize] = useState({ width: 960, height: 540 });

  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasInnerRef = useRef<HTMLDivElement | null>(null);
  const zoomLabelRef = useRef<HTMLSpanElement | null>(null);
  const minimapViewportRef = useRef<SVGRectElement | null>(null);
  const minimapSvgRef = useRef<SVGSVGElement | null>(null);

  const zoomRef = useRef(zoom);
  const panRef = useRef(pan);
  zoomRef.current = zoom;
  panRef.current = pan;

  const panRafRef = useRef<number | null>(null);
  const nodeRafRef = useRef<number | null>(null);
  const zoomSyncTimerRef = useRef<number | null>(null);
  const pendingNodePosRef = useRef<{ nodeId: string; x: number; y: number } | null>(null);
  const minimapDragRef = useRef<{ pointerId: number } | null>(null);
  const suppressNextClickRef = useRef(false);
  const hoverTimeoutRef = useRef<number | null>(null);

  const handleNodeMouseEnter = (nodeId: string) => {
    if (pointerAction) return;
    setHoveredNodeId(nodeId);
  };

  const handleNodeMouseLeave = () => {
    setHoveredNodeId(null);
  };

  const dragStateRef = useRef<{
    pointerId: number;
    type: 'pan' | 'node';
    nodeId?: string;
    startX: number;
    startY: number;
    origX: number;
    origY: number;
    origZoom: number;
    moved: boolean;
  } | null>(null);
  const [minimapDragging, setMinimapDragging] = useState(false);

  const { nodes: rawNodes, edges: rawEdges } = useMemo(() => {
    if (!cluster) return { nodes: [], edges: [] };
    return buildTopologyGraph(cluster, namespace, { showNodes, showConfigs, showPvcs });
  }, [cluster, namespace, showNodes, showConfigs, showPvcs]);

  const compactMode =
    compactPreference === 'compact'
      ? true
      : compactPreference === 'expanded'
      ? false
      : rawNodes.length > 18;

  const prevContextKeyRef = useRef<string | null>(null);
  useEffect(() => {
    const contextKey = `${cluster?.id ?? ''}::${namespace}`;
    const isInitialMount = prevContextKeyRef.current === null;
    const contextChanged = prevContextKeyRef.current !== contextKey;
    prevContextKeyRef.current = contextKey;

    if (!isInitialMount && contextChanged) {
      setCustomPositions({});
      setSelectedNodeId(null);
      setHoveredNodeId(null);
      setMatchCursor(0);
      const initialZoom = compactMode ? 0.86 : 0.88;
      const initialPan = { x: 18, y: 12 };
      setZoom(initialZoom);
      setPan(initialPan);
      zoomRef.current = initialZoom;
      panRef.current = initialPan;
      setPointerAction(null);
      setDraggingNodeId(null);
      dragStateRef.current = null;
      document.body.classList.remove('is-cursor-grabbing');
    }
  }, [cluster?.id, namespace, compactMode]);

  useEffect(() => {
    if (selectedPodId) {
      setSelectedNodeId(selectedPodId);
    }
  }, [selectedPodId]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const updateSize = () => {
      const rect = el.getBoundingClientRect();
      setViewportSize({ width: Math.max(120, rect.width), height: Math.max(120, rect.height) });
    };
    updateSize();
    const obs = new ResizeObserver(updateSize);
    obs.observe(el);
    return () => obs.disconnect();
  }, []);

  const nodeWidth = compactMode ? 186 : 204;
  const nodeHeight = compactMode ? 54 : 70;
  const colGap = compactMode ? 236 : 268;
  const rowGap = compactMode ? 66 : 94;

  // Deterministic per-node palette mapping
  const { clusterNodesList, nodePaletteMap, nodeColorByName } = useMemo(() => {
    const list = rawNodes
      .filter((n) => n.kind === 'Node')
      .sort((a, b) => a.name.localeCompare(b.name));
    const idMap = new Map<string, number>();
    const nameMap = new Map<string, number>();
    list.forEach((n, idx) => {
      idMap.set(n.id, idx);
      nameMap.set(n.name, idx);
    });
    return { clusterNodesList: list, nodePaletteMap: idMap, nodeColorByName: nameMap };
  }, [rawNodes]);

  const issueCount = useMemo(
    () => rawNodes.filter((n) => isIssueStatus(n.status)).length,
    [rawNodes]
  );

  // Filter nodes & repack rows/columns cleanly so PVCs, Configs, and Cluster Nodes never collide
  const { nodes, edges, visibleColumns, nodeZoneDividerX } = useMemo(() => {
    let activeSet: Set<string> | null = null;
    const isAuxiliaryConfigOrStorage = (kind: ResourceKind) =>
      kind === 'ConfigMap' ||
      kind === 'Secret' ||
      kind === 'PVC' ||
      kind === 'PersistentVolumeClaim' ||
      kind === 'ServiceAccount';

    if (filterMode === 'linked') {
      const linked = new Set<string>();
      for (const e of rawEdges) {
        linked.add(e.source);
        linked.add(e.target);
      }
      // Keep Ingress/Services/Workloads/Pods/Nodes even if standalone; filter unlinked Configs/Secrets/PVCs/SAs
      activeSet = new Set(
        rawNodes
          .filter((n) => linked.has(n.id) || !isAuxiliaryConfigOrStorage(n.kind))
          .map((n) => n.id)
      );
    } else if (filterMode === 'issues') {
      const issueSeeds = rawNodes.filter((n) => isIssueStatus(n.status)).map((n) => n.id);
      const connected = new Set<string>(issueSeeds);
      // Include upstream and downstream neighbors of every issue node
      const upQueue = [...issueSeeds];
      while (upQueue.length > 0) {
        const curr = upQueue.shift()!;
        for (const e of rawEdges) {
          if (e.target === curr && !connected.has(e.source)) {
            connected.add(e.source);
            upQueue.push(e.source);
          }
        }
      }
      const downQueue = [...issueSeeds];
      while (downQueue.length > 0) {
        const curr = downQueue.shift()!;
        for (const e of rawEdges) {
          if (e.source === curr && !connected.has(e.target)) {
            connected.add(e.target);
            downQueue.push(e.target);
          }
        }
      }
      activeSet = connected;
    }

    const filtered = activeSet ? rawNodes.filter((n) => activeSet!.has(n.id)) : rawNodes;
    const hasConfigGroup = filtered.some(
      (n) => n.kind === 'ConfigMap' || n.kind === 'Secret' || n.kind === 'ServiceAccount'
    );
    const hasPvcGroup = filtered.some(
      (n) => n.kind === 'PVC' || n.kind === 'PersistentVolumeClaim'
    );
    const hasNodeGroup = filtered.some((n) => n.kind === 'Node');

    let nextDynCol = 4;
    const dynConfigCol = hasConfigGroup ? nextDynCol++ : -1;
    const dynPvcCol = hasPvcGroup ? nextDynCol++ : -1;
    const dynNodeCol = hasNodeGroup ? nextDynCol++ : -1;

    const colRowCounter = new Map<number, number>();
    const repackedNodes: TopologyNode[] = filtered.map((n) => {
      let targetCol = n.column;
      if (n.kind === 'ConfigMap' || n.kind === 'Secret' || n.kind === 'ServiceAccount') {
        targetCol = dynConfigCol;
      } else if (n.kind === 'PVC' || n.kind === 'PersistentVolumeClaim') {
        targetCol = dynPvcCol;
      } else if (n.kind === 'Node') {
        targetCol = dynNodeCol;
      }
      const nextRow = colRowCounter.get(targetCol) ?? 0;
      colRowCounter.set(targetCol, nextRow + 1);
      return activeSet || targetCol !== n.column ? { ...n, column: targetCol, row: nextRow } : n;
    });

    const nodeIds = new Set(repackedNodes.map((n) => n.id));
    const filteredEdges = rawEdges.filter((e) => nodeIds.has(e.source) && nodeIds.has(e.target));

    const cols: Array<{ title: string; cls: string; x: number }> = BASE_COLUMNS.map((c, idx) => ({
      ...c,
      x: PADDING_X + idx * colGap,
    }));

    if (dynConfigCol >= 0) {
      cols.push({
        title: 'Config, Secrets & RBAC',
        cls: 'text-cyan-700 dark:text-cyan-400 border-cyan-200 dark:border-cyan-800/70',
        x: PADDING_X + dynConfigCol * colGap,
      });
    }
    if (dynPvcCol >= 0) {
      cols.push({
        title: 'Storage (PVCs)',
        cls: 'text-teal-700 dark:text-teal-400 border-teal-200 dark:border-teal-800/70',
        x: PADDING_X + dynPvcCol * colGap,
      });
    }

    let dividerX: number | null = null;
    if (dynNodeCol >= 0) {
      const nodeX = PADDING_X + dynNodeCol * colGap + NODE_ZONE_EXTRA_GAP;
      const prevColRightX = PADDING_X + (dynNodeCol - 1) * colGap + nodeWidth;
      dividerX = Math.round((prevColRightX + nodeX) / 2);
      cols.push({
        title: 'Cluster Nodes',
        cls: 'text-violet-700 dark:text-violet-400 border-violet-200 dark:border-violet-800/70',
        x: nodeX,
      });
    }

    return {
      nodes: repackedNodes,
      edges: filteredEdges,
      visibleColumns: cols,
      nodeZoneDividerX: dividerX,
    };
  }, [rawNodes, rawEdges, filterMode, colGap, nodeWidth]);

  const nodePositions = useMemo(() => {
    const map: Record<string, { x: number; y: number }> = {};
    const colCounts: Record<number, number> = {};
    for (const n of nodes) {
      colCounts[n.column] = Math.max(colCounts[n.column] ?? 0, n.row + 1);
    }
    const maxRows = Math.max(1, ...Object.values(colCounts));
    const totalH = maxRows * rowGap;

    for (const n of nodes) {
      if (customPositions[n.id]) {
        map[n.id] = customPositions[n.id];
      } else {
        const count = colCounts[n.column] ?? 1;
        const colH = count * rowGap;
        // For tall graphs (> 10 rows), keep columns top-aligned so users don't scroll down through empty air
        const offsetY = maxRows > 10 ? 0 : Math.max(0, (totalH - colH) / 2);
        const colX = visibleColumns[n.column]?.x ?? PADDING_X + n.column * colGap;
        map[n.id] = {
          x: colX,
          y: PADDING_Y + offsetY + n.row * rowGap,
        };
      }
    }
    return map;
  }, [nodes, customPositions, visibleColumns, colGap, rowGap]);

  const activeId = hoveredNodeId ?? selectedNodeId;
  const { highlightedNodes, highlightedEdges } = useMemo(() => {
    const nodeSet = new Set<string>();
    const edgeSet = new Set<string>();
    if (!activeId) return { highlightedNodes: nodeSet, highlightedEdges: edgeSet };

    nodeSet.add(activeId);

    const upQueue = [activeId];
    const upVisited = new Set([activeId]);
    while (upQueue.length > 0) {
      const curr = upQueue.shift()!;
      for (const e of edges) {
        if (e.target === curr) {
          edgeSet.add(e.id);
          nodeSet.add(e.source);
          if (!upVisited.has(e.source)) {
            upVisited.add(e.source);
            upQueue.push(e.source);
          }
        }
      }
    }

    const downQueue = [activeId];
    const downVisited = new Set([activeId]);
    while (downQueue.length > 0) {
      const curr = downQueue.shift()!;
      for (const e of edges) {
        if (e.source === curr) {
          edgeSet.add(e.id);
          nodeSet.add(e.target);
          if (!downVisited.has(e.target)) {
            downVisited.add(e.target);
            downQueue.push(e.target);
          }
        }
      }
    }

    return { highlightedNodes: nodeSet, highlightedEdges: edgeSet };
  }, [activeId, edges]);

  const { matchingSearchIds, matchingOrderedNodes } = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return { matchingSearchIds: null, matchingOrderedNodes: [] as TopologyNode[] };
    const set = new Set<string>();
    const list: TopologyNode[] = [];
    for (const n of nodes) {
      if (
        n.name.toLowerCase().includes(q) ||
        n.kind.toLowerCase().includes(q) ||
        n.status.toLowerCase().includes(q) ||
        String(n.meta.Node ?? '').toLowerCase().includes(q)
      ) {
        set.add(n.id);
        list.push(n);
      }
    }
    return { matchingSearchIds: set, matchingOrderedNodes: list };
  }, [nodes, searchQuery]);

  const selectedNode: TopologyNode | undefined = nodes.find((n) => n.id === selectedNodeId);

  const hasCustomLayout = Object.keys(customPositions).length > 0;
  const { canvasWidth, canvasHeight } = useMemo(() => {
    let maxNodeX = PADDING_X * 2 + visibleColumns.length * colGap + NODE_ZONE_EXTRA_GAP;
    let maxNodeY = 520;
    for (const pos of Object.values(nodePositions)) {
      maxNodeX = Math.max(maxNodeX, pos.x + nodeWidth + 96);
      maxNodeY = Math.max(maxNodeY, pos.y + nodeHeight + 96);
    }
    return {
      canvasWidth: Math.max(1280, maxNodeX),
      canvasHeight: Math.max(520, maxNodeY),
    };
  }, [visibleColumns.length, nodePositions, colGap, nodeWidth, nodeHeight]);

  // Helper to apply transform directly to the GPU-composited layer & minimap box without React re-render
  const applyCanvasTransformImmediate = useCallback(
    (nextPan: { x: number; y: number }, nextZoom: number) => {
      panRef.current = nextPan;
      zoomRef.current = nextZoom;

      if (canvasInnerRef.current) {
        canvasInnerRef.current.style.transform = `translate3d(${nextPan.x}px, ${nextPan.y}px, 0) scale(${nextZoom})`;
      }
      if (zoomLabelRef.current) {
        zoomLabelRef.current.textContent = `${Math.round(nextZoom * 100)}%`;
      }
      if (minimapViewportRef.current) {
        const vx = Math.max(0, -nextPan.x / nextZoom);
        const vy = Math.max(0, -nextPan.y / nextZoom);
        const vw = viewportSize.width / nextZoom;
        const vh = viewportSize.height / nextZoom;
        minimapViewportRef.current.setAttribute('x', String(vx));
        minimapViewportRef.current.setAttribute('y', String(vy));
        minimapViewportRef.current.setAttribute('width', String(vw));
        minimapViewportRef.current.setAttribute('height', String(vh));
      }
    },
    [viewportSize.width, viewportSize.height]
  );

  const commitTransformState = useCallback(
    (nextPan: { x: number; y: number }, nextZoom: number) => {
      applyCanvasTransformImmediate(nextPan, nextZoom);
      setPan(nextPan);
      setZoom(nextZoom);
    },
    [applyCanvasTransformImmediate]
  );

  const zoomAtPoint = useCallback(
    (nextZoomRaw: number, clientX?: number, clientY?: number, immediateOnly = false) => {
      const clampedZoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Number(nextZoomRaw.toFixed(3))));
      const prevZoom = zoomRef.current;
      if (clampedZoom === prevZoom) return;

      const container = containerRef.current;
      let anchorX = viewportSize.width / 2;
      let anchorY = viewportSize.height / 2;
      if (container) {
        const rect = container.getBoundingClientRect();
        anchorX = clientX !== undefined ? clientX - rect.left : rect.width / 2;
        anchorY = clientY !== undefined ? clientY - rect.top : rect.height / 2;
      }

      const ratio = clampedZoom / prevZoom;
      const prevPan = panRef.current;
      const nextPan = {
        x: anchorX - (anchorX - prevPan.x) * ratio,
        y: anchorY - (anchorY - prevPan.y) * ratio,
      };

      if (immediateOnly) {
        applyCanvasTransformImmediate(nextPan, clampedZoom);
        if (zoomSyncTimerRef.current !== null) {
          window.clearTimeout(zoomSyncTimerRef.current);
        }
        zoomSyncTimerRef.current = window.setTimeout(() => {
          setPan(panRef.current);
          setZoom(zoomRef.current);
          zoomSyncTimerRef.current = null;
        }, 90);
      } else {
        commitTransformState(nextPan, clampedZoom);
      }
    },
    [applyCanvasTransformImmediate, commitTransformState, viewportSize.width, viewportSize.height]
  );

  const handleFitView = useCallback(() => {
    if (!containerRef.current || nodes.length === 0) return;
    const rect = containerRef.current.getBoundingClientRect();
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;

    for (const n of nodes) {
      const p = nodePositions[n.id];
      if (p) {
        minX = Math.min(minX, p.x);
        minY = Math.min(minY, Math.max(0, p.y - 36));
        maxX = Math.max(maxX, p.x + nodeWidth);
        maxY = Math.max(maxY, p.y + nodeHeight);
      }
    }

    if (!Number.isFinite(minX) || !Number.isFinite(minY)) return;

    const pad = 28;
    const bottomReserve = selectedNodeId ? 76 : 24;
    const contentW = Math.max(1, maxX - minX);
    const contentH = Math.max(1, maxY - minY);
    const availW = Math.max(120, rect.width - pad * 2);
    const availH = Math.max(120, rect.height - pad - bottomReserve);

    const nextZoom = Math.max(MIN_ZOOM, Math.min(1.05, Math.min(availW / contentW, availH / contentH)));
    const centeredX = (rect.width - contentW * nextZoom) / 2 - minX * nextZoom;
    const centeredY = Math.max(14, (rect.height - bottomReserve - contentH * nextZoom) / 2) - minY * nextZoom;

    commitTransformState({ x: Math.round(centeredX), y: Math.round(centeredY) }, Number(nextZoom.toFixed(3)));
  }, [nodes, nodePositions, nodeWidth, nodeHeight, selectedNodeId, commitTransformState]);

  const focusOnNode = useCallback(
    (node: TopologyNode) => {
      const pos = nodePositions[node.id];
      if (!pos) return;
      const targetZoom = Math.max(0.85, Math.min(1.05, zoomRef.current));
      const nextPan = {
        x: Math.round(viewportSize.width / 2 - (pos.x + nodeWidth / 2) * targetZoom),
        y: Math.round(viewportSize.height / 2 - (pos.y + nodeHeight / 2) * targetZoom),
      };
      commitTransformState(nextPan, targetZoom);
      setSelectedNodeId(node.id);
      if (node.podId) {
        onSelectPod(node.podId);
      }
    },
    [nodePositions, viewportSize.width, viewportSize.height, nodeWidth, nodeHeight, commitTransformState, onSelectPod]
  );

  const jumpToSearchMatch = useCallback(
    (step = 1) => {
      if (matchingOrderedNodes.length === 0) return;
      const idx = (matchCursor % matchingOrderedNodes.length + matchingOrderedNodes.length) % matchingOrderedNodes.length;
      const target = matchingOrderedNodes[idx];
      focusOnNode(target);
      setMatchCursor((idx + step) % matchingOrderedNodes.length);
    },
    [matchingOrderedNodes, matchCursor, focusOnNode]
  );

  // Window-scoped pointer move/up/cancel for zero-lag dragging & persistent palm cursor
  useEffect(() => {
    const handlePointerMove = (e: PointerEvent) => {
      if (minimapDragRef.current && e.pointerId === minimapDragRef.current.pointerId) {
        const svg = minimapSvgRef.current;
        if (!svg) return;
        const rect = svg.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return;
        const ratioX = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
        const ratioY = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
        const targetWorldX = ratioX * canvasWidth;
        const targetWorldY = ratioY * canvasHeight;
        const z = zoomRef.current;
        const nextPan = {
          x: Math.round(viewportSize.width / 2 - targetWorldX * z),
          y: Math.round(viewportSize.height / 2 - targetWorldY * z),
        };
        applyCanvasTransformImmediate(nextPan, z);
        return;
      }

      const d = dragStateRef.current;
      if (!d || e.pointerId !== d.pointerId) return;

      const dx = e.clientX - d.startX;
      const dy = e.clientY - d.startY;
      if (!d.moved && Math.hypot(dx, dy) > DRAG_THRESHOLD_PX) {
        d.moved = true;
        setPointerAction(d.type);
        document.body.classList.add('is-cursor-grabbing');
        if (d.type === 'node' && d.nodeId) {
          setDraggingNodeId(d.nodeId);
        }
      }

      if (!d.moved) return;

      if (d.type === 'pan') {
        const nextPan = { x: d.origX + dx, y: d.origY + dy };
        if (panRafRef.current !== null) {
          window.cancelAnimationFrame(panRafRef.current);
        }
        panRafRef.current = window.requestAnimationFrame(() => {
          applyCanvasTransformImmediate(nextPan, zoomRef.current);
          panRafRef.current = null;
        });
      } else if (d.type === 'node' && d.nodeId) {
        pendingNodePosRef.current = {
          nodeId: d.nodeId,
          x: Math.max(0, d.origX + dx / d.origZoom),
          y: Math.max(16, d.origY + dy / d.origZoom),
        };
        if (nodeRafRef.current === null) {
          nodeRafRef.current = window.requestAnimationFrame(() => {
            const pending = pendingNodePosRef.current;
            nodeRafRef.current = null;
            if (pending) {
              setCustomPositions((prev) => ({
                ...prev,
                [pending.nodeId]: { x: pending.x, y: pending.y },
              }));
            }
          });
        }
      }
    };

    const handlePointerUp = (e: PointerEvent) => {
      if (minimapDragRef.current && e.pointerId === minimapDragRef.current.pointerId) {
        minimapDragRef.current = null;
        setMinimapDragging(false);
        document.body.classList.remove('is-cursor-grabbing');
        setPan(panRef.current);
        return;
      }

      const d = dragStateRef.current;
      if (!d || e.pointerId !== d.pointerId) return;

      if (panRafRef.current !== null) {
        window.cancelAnimationFrame(panRafRef.current);
        panRafRef.current = null;
      }
      if (nodeRafRef.current !== null) {
        window.cancelAnimationFrame(nodeRafRef.current);
        nodeRafRef.current = null;
        if (pendingNodePosRef.current) {
          const pending = pendingNodePosRef.current;
          setCustomPositions((prev) => ({
            ...prev,
            [pending.nodeId]: { x: pending.x, y: pending.y },
          }));
          pendingNodePosRef.current = null;
        }
      }

      if (d.moved) {
        suppressNextClickRef.current = true;
        window.requestAnimationFrame(() => {
          suppressNextClickRef.current = false;
        });
        if (d.type === 'pan') {
          setPan(panRef.current);
        }
      } else if (d.type === 'pan') {
        setSelectedNodeId(null);
      }

      dragStateRef.current = null;
      setPointerAction(null);
      setDraggingNodeId(null);
      document.body.classList.remove('is-cursor-grabbing');
    };

    const handleWindowBlur = () => {
      if (panRafRef.current !== null) {
        window.cancelAnimationFrame(panRafRef.current);
        panRafRef.current = null;
      }
      if (nodeRafRef.current !== null) {
        window.cancelAnimationFrame(nodeRafRef.current);
        nodeRafRef.current = null;
      }
      if (minimapDragRef.current) {
        minimapDragRef.current = null;
        setMinimapDragging(false);
      }
      if (dragStateRef.current) {
        dragStateRef.current = null;
        setPointerAction(null);
        setDraggingNodeId(null);
      }
      document.body.classList.remove('is-cursor-grabbing');
    };

    window.addEventListener('pointermove', handlePointerMove);
    window.addEventListener('pointerup', handlePointerUp);
    window.addEventListener('pointercancel', handlePointerUp);
    window.addEventListener('blur', handleWindowBlur);
    return () => {
      window.removeEventListener('pointermove', handlePointerMove);
      window.removeEventListener('pointerup', handlePointerUp);
      window.removeEventListener('pointercancel', handlePointerUp);
      window.removeEventListener('blur', handleWindowBlur);
      if (panRafRef.current !== null) window.cancelAnimationFrame(panRafRef.current);
      if (nodeRafRef.current !== null) window.cancelAnimationFrame(nodeRafRef.current);
      document.body.classList.remove('is-cursor-grabbing');
    };
  }, [applyCanvasTransformImmediate, canvasWidth, canvasHeight, viewportSize.width, viewportSize.height]);

  // Smooth wheel zoom toward cursor on GPU (normalized across trackpads, optical & notched wheel mice)
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const handleWheel = (e: WheelEvent) => {
      e.preventDefault();
      if (Math.abs(e.deltaY) === 0 && Math.abs(e.deltaX) === 0) return;

      const lineScale =
        e.deltaMode === WheelEvent.DOM_DELTA_LINE
          ? 16
          : e.deltaMode === WheelEvent.DOM_DELTA_PAGE
          ? viewportSize.height
          : 1;
      const normY = e.deltaY * lineScale;
      const intensity = e.ctrlKey || e.metaKey ? 0.008 : 0.0014;
      const clampedDelta = Math.max(-140, Math.min(140, normY));
      const scaleFactor = 1 - clampedDelta * intensity;
      zoomAtPoint(zoomRef.current * scaleFactor, e.clientX, e.clientY, true);
    };

    el.addEventListener('wheel', handleWheel, { passive: false });
    return () => {
      el.removeEventListener('wheel', handleWheel);
      if (zoomSyncTimerRef.current !== null) window.clearTimeout(zoomSyncTimerRef.current);
    };
  }, [zoomAtPoint, viewportSize.height]);

  const showMinimapOverlay = showMinimap && nodes.length > 0;
  const minimapWidth = 176;
  const minimapHeight = Math.max(76, Math.min(136, Math.round((canvasHeight / canvasWidth) * minimapWidth)));

  return (
    <section
      aria-label="Cluster Topology Graph"
      className="flex flex-col h-full bg-white dark:bg-[#0F1624] border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden shadow-xs"
    >
      {/* Window Header */}
      <div className="shrink-0 px-4 py-2 border-b border-slate-200 dark:border-slate-800 bg-gradient-to-r from-indigo-50/70 via-slate-50/80 to-blue-50/60 dark:from-[#121A2B] dark:via-[#11192A] dark:to-[#131C33] flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex items-center gap-2.5 min-w-0">
          <Network className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0" aria-hidden="true" />
          <h2 className="font-display text-sm font-semibold text-slate-900 dark:text-slate-100 whitespace-nowrap">
            Cluster Topology
          </h2>
          <span className="text-xs text-slate-500 dark:text-slate-400 tabular-nums whitespace-nowrap">
            {nodes.length}
            {nodes.length !== rawNodes.length ? `/${rawNodes.length}` : ''} components · {edges.length} links
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Search + Jump to match */}
          <div className="flex items-center bg-white dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-md focus-within:ring-1 focus-within:ring-indigo-600 overflow-hidden">
            <div className="relative flex items-center">
              <Search
                className="w-3.5 h-3.5 text-slate-400 ml-2.5 shrink-0"
                aria-hidden="true"
              />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => {
                  setSearchQuery(e.target.value);
                  setMatchCursor(0);
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    jumpToSearchMatch(1);
                  }
                }}
                placeholder="Filter component..."
                className="w-32 sm:w-40 bg-transparent pl-2 pr-2 py-1 text-xs text-slate-800 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:outline-none"
              />
            </div>
            {matchingSearchIds && (
              <div className="flex items-center border-l border-slate-200 dark:border-slate-700 pr-1 pl-1.5 gap-1">
                <span className="text-[11px] font-mono tabular-nums text-slate-500 dark:text-slate-400">
                  {matchingOrderedNodes.length}
                </span>
                {matchingOrderedNodes.length > 0 && (
                  <button
                    type="button"
                    onClick={() => jumpToSearchMatch(1)}
                    title="Focus next matching component (Enter)"
                    aria-label="Focus next matching component"
                    className="p-0.5 rounded text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/60 cursor-pointer"
                  >
                    <ChevronRight className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>
            )}
          </div>

          {/* Large-Namespace Filter Controls */}
          <div
            role="group"
            aria-label="Resource visibility filter"
            className="flex items-center gap-0.5 p-0.5 bg-slate-100 dark:bg-[#0A0F1A] border border-slate-200 dark:border-slate-800 rounded-md"
          >
            <button
              type="button"
              onClick={() => setFilterMode('all')}
              className={`px-2 py-1 rounded text-xs transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                filterMode === 'all'
                  ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 font-medium shadow-2xs'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
              }`}
            >
              All
            </button>
            <button
              type="button"
              onClick={() => setFilterMode('linked')}
              title="Hide unmounted ConfigMaps, Secrets, and ServiceAccounts"
              className={`px-2 py-1 rounded text-xs transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                filterMode === 'linked'
                  ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 font-medium shadow-2xs'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
              }`}
            >
              Linked
            </button>
            <button
              type="button"
              onClick={() => setFilterMode('issues')}
              title="Isolate degraded or pending resources and their dependencies"
              className={`px-2 py-1 rounded text-xs transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                filterMode === 'issues'
                  ? 'bg-white dark:bg-slate-800 text-rose-700 dark:text-rose-300 font-medium shadow-2xs'
                  : issueCount > 0
                  ? 'text-amber-700 dark:text-amber-400 hover:text-amber-900 dark:hover:text-amber-200'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
              }`}
            >
              Issues{issueCount > 0 ? ` (${issueCount})` : ''}
            </button>
          </div>

          {/* Layer & Density Toggles */}
          <div className="flex items-center gap-0.5 p-0.5 bg-slate-100 dark:bg-[#0A0F1A] border border-slate-200 dark:border-slate-800 rounded-md">
            <button
              type="button"
              onClick={() => setShowNodes((v) => !v)}
              className={`px-2 py-1 rounded text-xs transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                showNodes
                  ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 font-medium shadow-2xs'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
              }`}
            >
              Nodes
            </button>
            <button
              type="button"
              onClick={() => setShowConfigs((v) => !v)}
              className={`px-2 py-1 rounded text-xs transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                showConfigs
                  ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 font-medium shadow-2xs'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
              }`}
            >
              Configs
            </button>
            <button
              type="button"
              onClick={() => setShowPvcs((v) => !v)}
              className={`px-2 py-1 rounded text-xs transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                showPvcs
                  ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 font-medium shadow-2xs'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
              }`}
            >
              PVCs
            </button>
            <button
              type="button"
              onClick={() => setCompactPreference(compactMode ? 'expanded' : 'compact')}
              title="Toggle compact card density for large namespaces"
              className={`px-2 py-1 rounded text-xs transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                compactMode
                  ? 'bg-white dark:bg-slate-800 text-indigo-700 dark:text-indigo-300 font-medium shadow-2xs'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200'
              }`}
            >
              Compact
            </button>
          </div>

          <button
            type="button"
            onClick={() => setShowMinimap((v) => !v)}
            aria-expanded={showMinimap}
            title="Toggle overview minimap"
            className={`inline-flex items-center gap-1 px-2 py-1 rounded-md border text-xs transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
              showMinimap
                ? 'bg-indigo-50 dark:bg-indigo-950/60 border-indigo-200 dark:border-indigo-700 text-indigo-700 dark:text-indigo-300 font-medium'
                : 'bg-white dark:bg-[#0A0F1A] border-slate-300 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-slate-100'
            }`}
          >
            <MapIcon className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
            Map
          </button>

          <button
            type="button"
            onClick={() => setShowLegend((v) => !v)}
            aria-expanded={showLegend}
            className={`inline-flex items-center gap-1 px-2 py-1 rounded-md border text-xs transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
              showLegend
                ? 'bg-indigo-50 dark:bg-indigo-950/60 border-indigo-200 dark:border-indigo-700 text-indigo-700 dark:text-indigo-300 font-medium'
                : 'bg-white dark:bg-[#0A0F1A] border-slate-300 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-slate-100'
            }`}
          >
            <Info className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
            Legend
          </button>

          <div className="flex items-center gap-1 bg-white dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-md px-1 py-0.5">
            <button
              type="button"
              onClick={() => zoomAtPoint(zoomRef.current - 0.12)}
              aria-label="Zoom out"
              className="p-1 text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 cursor-pointer"
            >
              <Minus className="w-3.5 h-3.5" />
            </button>
            <span
              ref={zoomLabelRef}
              className="text-[11px] font-mono tabular-nums text-slate-700 dark:text-slate-300 w-10 text-center"
            >
              {Math.round(zoom * 100)}%
            </span>
            <button
              type="button"
              onClick={() => zoomAtPoint(zoomRef.current + 0.12)}
              aria-label="Zoom in"
              className="p-1 text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={handleFitView}
              title="Fit graph to window"
              aria-label="Fit graph to window"
              className="p-1 text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 cursor-pointer"
            >
              <Maximize2 className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={() => {
                setCustomPositions({});
                commitTransformState({ x: 18, y: 12 }, compactMode ? 0.86 : 0.88);
              }}
              title={hasCustomLayout ? 'Reset dragged cards and view' : 'Reset layout'}
              aria-label="Reset layout"
              className={`p-1 transition-colors cursor-pointer ${
                hasCustomLayout
                  ? 'text-indigo-600 dark:text-indigo-400 hover:text-indigo-800 dark:hover:text-indigo-200'
                  : 'text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100'
              }`}
            >
              <RotateCcw className="w-3.5 h-3.5" />
            </button>
          </div>

          {onClose && (
            <button
              type="button"
              onClick={onClose}
              title="Close Cluster Topology tab"
              aria-label="Close Cluster Topology tab"
              className="p-1.5 rounded-md text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/70 dark:hover:bg-slate-800 transition-colors cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Interactive Pan/Zoom Canvas */}
      <div
        ref={containerRef}
        onPointerDown={(e) => {
          if (e.button !== 0 && e.button !== 1) return;
          const target = e.target as HTMLElement | null;
          if (target?.closest('[data-topology-node="true"], [data-topology-ui="true"]')) {
            return;
          }
          if (e.button === 1) {
            e.preventDefault();
          }
          try {
            e.currentTarget.setPointerCapture(e.pointerId);
          } catch {
            // Pointer capture optional
          }
          dragStateRef.current = {
            pointerId: e.pointerId,
            type: 'pan',
            startX: e.clientX,
            startY: e.clientY,
            origX: panRef.current.x,
            origY: panRef.current.y,
            origZoom: zoomRef.current,
            moved: false,
          };
        }}
        onDoubleClick={(e) => {
          const target = e.target as HTMLElement | null;
          if (target?.closest('[data-topology-node="true"], [data-topology-ui="true"]')) {
            return;
          }
          handleFitView();
        }}
        className={`relative flex-1 overflow-hidden bg-[#F8FAFC] dark:bg-[#0A0F1A] select-none touch-none ${
          pointerAction || minimapDragging ? 'cursor-grabbing' : 'cursor-grab'
        }`}
        style={{
          backgroundImage: isDark
            ? 'radial-gradient(rgba(148, 163, 184, 0.13) 1px, transparent 1px)'
            : 'radial-gradient(rgba(148, 163, 184, 0.36) 1px, transparent 1px)',
          backgroundSize: '20px 20px',
        }}
      >
        <div
          ref={canvasInnerRef}
          style={{
            transform: `translate3d(${pan.x}px, ${pan.y}px, 0) scale(${zoom})`,
            transformOrigin: '0 0',
            width: canvasWidth,
            height: canvasHeight,
            willChange: 'transform',
          }}
          className="relative"
        >
          {/* Column Headers */}
          {visibleColumns.map((col) => (
            <div
              key={col.title}
              style={{
                left: col.x,
                top: 16,
                width: nodeWidth,
              }}
              className={`absolute text-xs font-semibold border-b-2 pb-1.5 pointer-events-none ${col.cls}`}
            >
              {col.title}
            </div>
          ))}

          {/* Edges SVG */}
          <svg
            width={canvasWidth}
            height={canvasHeight}
            className="absolute inset-0 pointer-events-none"
          >
            {nodeZoneDividerX !== null && (
              <line
                x1={nodeZoneDividerX}
                y1={14}
                x2={nodeZoneDividerX}
                y2={canvasHeight - 28}
                stroke={isDark ? 'rgba(139, 92, 246, 0.28)' : 'rgba(124, 58, 237, 0.22)'}
                strokeWidth={1.5}
                strokeDasharray="6 6"
              />
            )}
            <defs>
              {[
                { id: 'arrow-muted', fill: isDark ? '#475569' : '#94A3B8' },
                { id: 'arrow-active', fill: isDark ? '#60A5FA' : '#2563EB' },
                { id: 'arrow-sky', fill: isDark ? '#38BDF8' : '#0284C7' },
                { id: 'arrow-indigo', fill: isDark ? '#818CF8' : '#4F46E5' },
                { id: 'arrow-blue', fill: isDark ? '#60A5FA' : '#2563EB' },
                { id: 'arrow-teal', fill: isDark ? '#2DD4BF' : '#0D9488' },
                { id: 'arrow-violet', fill: isDark ? '#A78BFA' : '#7C3AED' },
                ...NODE_PALETTE.map((pal, idx) => ({
                  id: `arrow-node-${idx}`,
                  fill: isDark ? pal.darkHex : pal.lightHex,
                })),
              ].map((m) => (
                <marker
                  key={m.id}
                  id={m.id}
                  markerWidth="6"
                  markerHeight="6"
                  refX="5"
                  refY="3"
                  orient="auto"
                >
                  <path d="M0,0 L6,3 L0,6 Z" fill={m.fill} />
                </marker>
              ))}
            </defs>

            {edges.map((edge) => {
              const src = nodePositions[edge.source];
              const dst = nodePositions[edge.target];
              if (!src || !dst) return null;

              const x1 = src.x + nodeWidth;
              const y1 = src.y + nodeHeight / 2;
              const x2 = dst.x;
              const y2 = dst.y + nodeHeight / 2;
              const cpx = Math.max(36, Math.abs(x2 - x1) * 0.46);
              const d = `M ${x1} ${y1} C ${x1 + cpx} ${y1}, ${x2 - cpx} ${y2}, ${x2} ${y2}`;

              const isHighlighted = activeId ? highlightedEdges.has(edge.id) : false;
              const isDimmed = activeId ? !isHighlighted : false;
              const edgeStyle = getEdgeStroke(edge, isDark, nodePaletteMap);

              return (
                <path
                  key={edge.id}
                  d={d}
                  fill="none"
                  stroke={edgeStyle.color}
                  strokeWidth={isHighlighted ? 2.4 : nodes.length > 25 ? 1.25 : 1.5}
                  strokeDasharray={edge.relation === 'mounts' ? '4 4' : undefined}
                  opacity={isDimmed ? 0.14 : isHighlighted ? 1 : nodes.length > 25 ? 0.65 : 0.8}
                  markerEnd={`url(#${edgeStyle.markerId})`}
                />
              );
            })}
          </svg>

          {/* Interactive Component Nodes */}
          {nodes.map((node) => {
            const pos = nodePositions[node.id];
            if (!pos) return null;
            const tone = getStatusTone(node.status);
            const isSelected = selectedNodeId === node.id || selectedPodId === node.id;
            const isBeingDragged = draggingNodeId === node.id;
            const isConnected = activeId ? highlightedNodes.has(node.id) : true;
            const matchesSearch = matchingSearchIds ? matchingSearchIds.has(node.id) : true;
            const dimmed = (!isConnected || !matchesSearch) && !isSelected && !isBeingDragged;
            const nodePaletteIdx =
              node.kind === 'Node' ? nodePaletteMap.get(node.id) : undefined;
            const nodePal =
              nodePaletteIdx !== undefined
                ? NODE_PALETTE[nodePaletteIdx % NODE_PALETTE.length]
                : undefined;
            const podTargetNodeIdx =
              node.kind === 'Pod' && node.meta.Node
                ? nodeColorByName.get(String(node.meta.Node))
                : undefined;
            const podTargetNodePal =
              podTargetNodeIdx !== undefined
                ? NODE_PALETTE[podTargetNodeIdx % NODE_PALETTE.length]
                : undefined;
            const cardStyle = getKindCardStyle(node.kind, node.status, isSelected, nodePaletteIdx);

            return (
              <div
                key={node.id}
                data-topology-node="true"
                role="button"
                tabIndex={0}
                onMouseEnter={() => handleNodeMouseEnter(node.id)}
                onMouseLeave={handleNodeMouseLeave}
                onPointerDown={(e) => {
                  if (e.button !== 0) return;
                  e.stopPropagation();
                  const target = e.target as HTMLElement | null;
                  if (target?.closest('button, a')) return;
                  try {
                    e.currentTarget.setPointerCapture(e.pointerId);
                  } catch {
                    // Pointer capture optional
                  }
                  dragStateRef.current = {
                    pointerId: e.pointerId,
                    type: 'node',
                    nodeId: node.id,
                    startX: e.clientX,
                    startY: e.clientY,
                    origX: pos.x,
                    origY: pos.y,
                    origZoom: zoomRef.current,
                    moved: false,
                  };
                }}
                onClick={(e) => {
                  e.stopPropagation();
                  if (suppressNextClickRef.current) return;
                  setSelectedNodeId(node.id);
                  if (node.podId) {
                    onSelectPod(node.podId);
                  }
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    setSelectedNodeId(node.id);
                    if (node.podId) onSelectPod(node.podId);
                  }
                }}
                style={{
                  left: pos.x,
                  top: pos.y,
                  width: nodeWidth,
                  height: nodeHeight,
                  opacity: dimmed ? 0.24 : 1,
                }}
                className={`absolute rounded-lg border flex flex-col justify-between touch-none focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                  compactMode ? 'px-2.5 py-1.5' : 'px-3 py-2'
                } ${
                  isBeingDragged || pointerAction ? 'cursor-grabbing' : 'cursor-grab'
                } ${
                  pointerAction === 'pan' ? 'pointer-events-none' : ''
                } ${
                  isBeingDragged
                    ? 'z-30 ring-2 ring-blue-500/50 shadow-md'
                    : 'transition-opacity duration-150 shadow-2xs'
                } ${cardStyle}`}
              >
                <div className="flex items-center justify-between gap-1.5">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <KindIcon kind={node.kind} className={nodePal?.iconCls} />
                    <span className="text-[11px] font-medium text-slate-600 dark:text-slate-300 truncate">
                      {node.kind}
                    </span>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {podTargetNodePal && (
                      <span
                        title={`Scheduled on ${String(node.meta.Node)}`}
                        className={`w-2 h-2 rounded-xs shrink-0 ${podTargetNodePal.swatchCls}`}
                      />
                    )}
                    <span className={`text-[11px] font-semibold ${tone.textClass}`}>
                      {node.status}
                    </span>
                  </div>
                </div>

                <div className="flex items-center justify-between gap-1 min-w-0">
                  <div className="font-mono text-xs font-semibold text-slate-900 dark:text-slate-100 truncate">
                    {node.name}
                  </div>
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      const clusterId = cluster?.id || 'prod-us-east-1';
                      const url = getHeadlampUrl(clusterId, node.namespace || namespace, node.kind, node.name);
                      window.open(url, '_blank', 'noopener,noreferrer');
                    }}
                    title="Open resource in Headlamp dashboard"
                    aria-label={`Open ${node.name} in Headlamp`}
                    className="p-1 rounded text-slate-400 hover:text-indigo-600 dark:hover:text-indigo-400 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer shrink-0"
                  >
                    <ExternalLink className="w-3 h-3" />
                  </button>
                </div>

                {!compactMode && (
                  <div className="text-[11px] text-slate-500 dark:text-slate-400 font-mono truncate tabular-nums">
                    {node.subtitle}
                  </div>
                )}
              </div>
            );
          })}

          {/* Hover Data Preview Popover */}
          {hoveredNodeId && !pointerAction && nodePositions[hoveredNodeId] && (() => {
            const hoveredNode = nodes.find((n) => n.id === hoveredNodeId);
            if (!hoveredNode) return null;
            const hPos = nodePositions[hoveredNode.id];
            const hTone = getStatusTone(hoveredNode.status);
            const clusterId = cluster?.id || 'prod-us-east-1';
            const headlampUrl = getHeadlampUrl(clusterId, hoveredNode.namespace || namespace, hoveredNode.kind, hoveredNode.name);
            return (
              <div
                key={`hover-preview-${hoveredNode.id}`}
                data-topology-ui="true"
                onMouseEnter={() => handleNodeMouseEnter(hoveredNode.id)}
                onMouseLeave={handleNodeMouseLeave}
                className="absolute z-40 pointer-events-auto w-72 bg-white/95 dark:bg-[#0F1624]/95 backdrop-blur-md border border-slate-200 dark:border-slate-800 rounded-xl p-3 shadow-xl text-left flex flex-col gap-2.5 animate-in fade-in zoom-in-95 duration-100"
                style={{
                  left: hPos.x + nodeWidth + 2,
                  top: hPos.y,
                }}
              >
                <div className="flex items-center justify-between gap-2 border-b border-slate-200 dark:border-slate-800 pb-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <KindIcon kind={hoveredNode.kind} className="w-4 h-4 text-slate-700 dark:text-slate-300" />
                    <span className="text-xs font-semibold text-slate-900 dark:text-slate-100 truncate">
                      {hoveredNode.name}
                    </span>
                  </div>
                  <span className={`text-[10px] font-bold px-1.5 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800 ${hTone.textClass}`}>
                    {hoveredNode.status}
                  </span>
                </div>

                <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[11px] font-mono">
                  <div>
                    <span className="text-slate-500 dark:text-slate-400">Kind:</span>{' '}
                    <span className="text-slate-800 dark:text-slate-200 font-medium">{hoveredNode.kind}</span>
                  </div>
                  <div>
                    <span className="text-slate-500 dark:text-slate-400">Namespace:</span>{' '}
                    <span className="text-slate-800 dark:text-slate-200 font-medium">{hoveredNode.namespace || namespace}</span>
                  </div>
                  {Object.entries(hoveredNode.meta).slice(0, 4).map(([k, v]) => (
                    <div key={k} className="col-span-2 truncate">
                      <span className="text-slate-500 dark:text-slate-400">{k}:</span>{' '}
                      <span className="text-slate-800 dark:text-slate-200 font-medium">{String(v)}</span>
                    </div>
                  ))}
                </div>

                <div className="flex items-center justify-between pt-1 border-t border-slate-100 dark:border-slate-800/80">
                  <span className="text-[10px] text-slate-600 dark:text-slate-400 font-mono">
                    {hoveredNode.subtitle}
                  </span>
                  <a
                    href={headlampUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="pointer-events-auto inline-flex items-center gap-1 text-[11px] font-medium text-indigo-600 dark:text-indigo-400 hover:underline cursor-pointer"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <span>Open in Headlamp</span>
                    <ExternalLink className="w-3 h-3" />
                  </a>
                </div>
              </div>
            );
          })()}
        </div>

        {/* Empty State */}
        {nodes.length === 0 && (
          <div
            data-topology-ui="true"
            className="absolute inset-0 flex items-center justify-center p-6 pointer-events-none cursor-default"
          >
            <div className="bg-white/95 dark:bg-[#0F1624]/95 border border-slate-200 dark:border-slate-800 rounded-lg px-5 py-4 text-center max-w-sm shadow-xs pointer-events-auto">
              {(cluster?.syncing || cluster?.slow) && filterMode === 'all' && (
                <Loader2
                  className="w-5 h-5 animate-spin text-blue-600 dark:text-blue-400 mx-auto mb-2"
                  aria-hidden="true"
                />
              )}
              <p className="text-sm font-medium text-slate-900 dark:text-slate-100">
                {filterMode === 'issues'
                  ? `No unhealthy resources in ${namespace}`
                  : cluster?.syncing || cluster?.slow
                  ? `Syncing resources in ${namespace}...`
                  : `No resources in ${namespace}`}
              </p>
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                {filterMode === 'issues'
                  ? 'All tracked components in this namespace are currently healthy.'
                  : cluster?.lastError
                  ? `${cluster.lastError}. Cached data appears automatically as pages finish.`
                  : cluster?.syncing
                  ? 'The cluster is still responding. Topology links will appear as soon as core resources arrive.'
                  : 'Deploy a workload or switch namespaces in the sidebar to inspect live topology links.'}
              </p>
              {filterMode !== 'all' && (
                <button
                  type="button"
                  onClick={() => setFilterMode('all')}
                  className="mt-3 px-3 py-1.5 rounded-md bg-indigo-600 hover:bg-indigo-700 text-xs font-medium text-white transition-colors cursor-pointer"
                >
                  Show All Components
                </button>
              )}
            </div>
          </div>
        )}

        {/* Collapsible Topology Legend */}
        {showLegend && (
          <aside
            data-topology-ui="true"
            aria-label="Topology legend"
            className="absolute top-3 right-3 z-20 w-72 max-h-[calc(100%-6rem)] overflow-y-auto cursor-default bg-white/95 dark:bg-[#0F1624]/95 backdrop-blur-xs border border-slate-200 dark:border-slate-700/90 rounded-lg p-3.5 shadow-sm text-xs"
          >
            <div className="flex items-center justify-between gap-2 pb-2 border-b border-slate-200 dark:border-slate-800">
              <h3 className="font-semibold text-slate-900 dark:text-slate-100">
                Topology Legend
              </h3>
              <button
                type="button"
                onClick={() => setShowLegend(false)}
                aria-label="Hide legend"
                className="p-0.5 rounded text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 cursor-pointer"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>

            <div className="mt-2.5 space-y-3">
              <div>
                <div className="text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1.5">
                  Relationships
                </div>
                <ul className="space-y-1.5">
                  {LEGEND_EDGES.map((item) => {
                    const color = isDark ? item.darkColor : item.lightColor;
                    return (
                      <li key={item.label} className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <svg width="26" height="10" viewBox="0 0 26 10" className="shrink-0" aria-hidden="true">
                            <line
                              x1="1"
                              y1="5"
                              x2="20"
                              y2="5"
                              stroke={color}
                              strokeWidth="1.75"
                              strokeDasharray={item.dashed ? '3 3' : undefined}
                            />
                            <polygon points="19,2 25,5 19,8" fill={color} />
                          </svg>
                          <span className="text-slate-800 dark:text-slate-200 font-medium truncate">
                            {item.label}
                          </span>
                        </div>
                        <span className="text-[11px] text-slate-500 dark:text-slate-400 shrink-0">
                          {item.relation}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              </div>

              <div className="pt-2 border-t border-slate-200/80 dark:border-slate-800">
                <div className="text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1.5">
                  Resource Colors
                </div>
                <div className="grid grid-cols-2 gap-x-2 gap-y-1.5">
                  {LEGEND_KINDS.map((item) => (
                    <div key={item.kind} className="flex items-center gap-1.5 min-w-0">
                      <span className={`w-2 h-2 rounded-xs shrink-0 ${item.swatchCls}`} aria-hidden="true" />
                      <KindIcon kind={item.kind} />
                      <span className="text-[11px] text-slate-700 dark:text-slate-300 truncate">
                        {item.label}
                      </span>
                    </div>
                  ))}
                </div>
              </div>

              {showNodes && clusterNodesList.length > 0 && (
                <div className="pt-2 border-t border-slate-200/80 dark:border-slate-800">
                  <div className="text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1.5">
                    Cluster Nodes
                  </div>
                  <div className="space-y-1">
                    {clusterNodesList.map((cn, idx) => {
                      const pal = NODE_PALETTE[idx % NODE_PALETTE.length];
                      return (
                        <button
                          key={cn.id}
                          type="button"
                          onClick={() => focusOnNode(cn)}
                          className="w-full flex items-center justify-between gap-2 text-left rounded px-1 py-0.5 hover:bg-slate-100 dark:hover:bg-slate-800/70 transition-colors cursor-pointer"
                        >
                          <div className="flex items-center gap-1.5 min-w-0">
                            <span className={`w-2.5 h-2 rounded-xs shrink-0 ${pal.swatchCls}`} aria-hidden="true" />
                            <span className="font-mono text-[11px] text-slate-700 dark:text-slate-200 truncate">
                              {cn.name}
                            </span>
                          </div>
                          <span className={`text-[10px] font-medium shrink-0 ${pal.tagCls}`}>
                            {pal.name}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              <div className="pt-2 border-t border-slate-200/80 dark:border-slate-800">
                <div className="text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1.5">
                  Health Status
                </div>
                <div className="space-y-1">
                  {LEGEND_STATUSES.map((st) => (
                    <div key={st.label} className="flex items-center gap-2">
                      <span className={`w-2.5 h-1.5 rounded-xs shrink-0 ${st.swatchCls}`} aria-hidden="true" />
                      <span className={`text-[11px] font-medium ${st.textCls}`}>{st.label}</span>
                    </div>
                  ))}
                </div>
              </div>

              <div className="pt-2 border-t border-slate-200/80 dark:border-slate-800 text-[11px] text-slate-500 dark:text-slate-400 leading-relaxed">
                Drag canvas to pan · Drag card to reposition · Scroll to zoom · Double-click canvas to fit
              </div>
            </div>
          </aside>
        )}

        {/* Interactive Overview Minimap */}
        {showMinimapOverlay && (
          <div
            data-topology-ui="true"
            className={`absolute left-3 z-20 cursor-default bg-white/95 dark:bg-[#0F1624]/95 backdrop-blur-xs border border-slate-200 dark:border-slate-700/90 rounded-lg p-2 shadow-sm ${
              selectedNode ? 'bottom-[74px]' : 'bottom-3'
            }`}
          >
            <div className="flex items-center justify-between gap-2 mb-1">
              <span className="text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                Overview Map
              </span>
              <span className="text-[10px] font-mono tabular-nums text-slate-400 dark:text-slate-500">
                {nodes.length}
              </span>
            </div>
            <svg
              ref={minimapSvgRef}
              width={minimapWidth}
              height={minimapHeight}
              viewBox={`0 0 ${canvasWidth} ${canvasHeight}`}
              preserveAspectRatio="xMidYMid meet"
              onPointerDown={(e) => {
                if (e.button !== 0) return;
                e.stopPropagation();
                try {
                  e.currentTarget.setPointerCapture(e.pointerId);
                } catch {
                  // Pointer capture optional
                }
                minimapDragRef.current = { pointerId: e.pointerId };
                setMinimapDragging(true);
                document.body.classList.add('is-cursor-grabbing');
                const rect = e.currentTarget.getBoundingClientRect();
                const ratioX = Math.max(0, Math.min(1, (e.clientX - rect.left) / Math.max(1, rect.width)));
                const ratioY = Math.max(0, Math.min(1, (e.clientY - rect.top) / Math.max(1, rect.height)));
                const z = zoomRef.current;
                applyCanvasTransformImmediate(
                  {
                    x: Math.round(viewportSize.width / 2 - ratioX * canvasWidth * z),
                    y: Math.round(viewportSize.height / 2 - ratioY * canvasHeight * z),
                  },
                  z
                );
              }}
              className={`block rounded bg-slate-100/80 dark:bg-[#0A0F1A] border border-slate-200/80 dark:border-slate-800 touch-none ${
                minimapDragging ? 'cursor-grabbing' : 'cursor-grab'
              }`}
            >
              {nodes.map((n) => {
                const pos = nodePositions[n.id];
                if (!pos) return null;
                const nodeIdx = n.kind === 'Node' ? nodePaletteMap.get(n.id) : undefined;
                const fill = getKindMinimapColor(n.kind, n.status, nodeIdx);
                return (
                  <rect
                    key={n.id}
                    x={pos.x}
                    y={pos.y}
                    width={nodeWidth}
                    height={nodeHeight}
                    rx={12}
                    fill={fill}
                    opacity={selectedNodeId === n.id ? 1 : 0.78}
                  />
                );
              })}
              <rect
                ref={minimapViewportRef}
                x={Math.max(0, -pan.x / zoom)}
                y={Math.max(0, -pan.y / zoom)}
                width={viewportSize.width / zoom}
                height={viewportSize.height / zoom}
                fill={isDark ? 'rgba(99, 102, 241, 0.14)' : 'rgba(79, 70, 229, 0.1)'}
                stroke={isDark ? '#818CF8' : '#4F46E5'}
                strokeWidth={Math.max(12, canvasWidth * 0.01)}
                rx={18}
              />
            </svg>
          </div>
        )}

        {/* Selected Component Inspector Strip */}
        {selectedNode && (
          <div
            data-topology-ui="true"
            className="absolute bottom-3 left-3 right-3 z-20 cursor-default bg-white/95 dark:bg-[#0F1624]/95 backdrop-blur-xs border border-slate-200 dark:border-slate-700 rounded-lg pl-4 pr-10 py-2.5 flex flex-wrap items-center justify-between gap-3 shadow-sm"
          >
            <button
              type="button"
              onClick={() => setSelectedNodeId(null)}
              aria-label="Close resource summary"
              title="Close"
              className="absolute top-2 right-2 p-1 rounded-md text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
            >
              <X className="w-3.5 h-3.5" aria-hidden="true" />
            </button>

            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 min-w-0">
              <div className="flex items-center gap-2 min-w-0">
                <KindIcon kind={selectedNode.kind} />
                <span className="font-mono text-xs font-semibold text-slate-900 dark:text-slate-100 truncate">
                  {selectedNode.kind}/{selectedNode.name}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-3 text-xs text-slate-500 dark:text-slate-400 tabular-nums">
                {Object.entries(selectedNode.meta).map(([k, v]) => (
                  <span key={k} className="truncate max-w-[220px]">
                    <span className="text-slate-400 dark:text-slate-500">{k}:</span>{' '}
                    <span className="font-mono text-slate-800 dark:text-slate-200">{String(v)}</span>
                  </span>
                ))}
              </div>
            </div>

            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() =>
                  onAskMcp(
                    `Inspect ${selectedNode.kind} "${selectedNode.name}" in namespace "${namespace}" and summarize its health and dependencies.`
                  )
                }
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md bg-indigo-50 dark:bg-indigo-950/60 hover:bg-indigo-100 dark:hover:bg-indigo-900/60 border border-indigo-200 dark:border-indigo-700 text-xs font-medium text-indigo-700 dark:text-indigo-300 transition-colors cursor-pointer whitespace-nowrap shrink-0"
              >
                <MessageSquare className="w-3.5 h-3.5" aria-hidden="true" />
                Inspect in MCP
              </button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
