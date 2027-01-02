import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, LayoutGrid, Loader2, Plus, RotateCcw } from 'lucide-react';
import { ContextSwitchModal } from './components/ContextSwitchModal';
import { McpChatWindow } from './components/McpChatWindow';
import { McpInputModal } from './components/McpInputModal';
import { NamespaceQuotaBar } from './components/NamespaceQuotaBar';
import { PodTelemetryWindow } from './components/PodTelemetryWindow';
import {
  Sidebar,
  type OpenPanesState,
  type ThemeMode,
  type WorkbenchPaneKey,
  type WorkspaceFocus,
} from './components/Sidebar';
import { TopologyGraph } from './components/TopologyGraph';
import { TopBar } from './components/TopBar';
import type {
  ChatMessage,
  K8sClusterState,
  K8sClusterSummary,
  McpElicitationRequest,
  McpServerStatus,
  PodLogEntry,
} from './types/k8s';
import {
  type ChatDock,
  loadThemePreference,
  loadWorkspacePreferences,
  saveThemePreference,
  saveWorkspacePreferences,
} from './utils/preferences';

function pickInitialPodId(cluster: K8sClusterState | null, namespace: string): string | null {
  const pods = cluster?.namespaces[namespace]?.pods ?? [];
  if (pods.length === 0) return null;
  const unhealthy = pods.find((p) => p.status !== 'Running');
  return unhealthy?.id ?? pods[0].id;
}

function pickDefaultNamespace(summary: K8sClusterSummary | undefined): string {
  if (!summary || summary.namespaces.length === 0) return 'default';
  const counts = summary.namespacePodCounts ?? {};
  const nonSystemActive = summary.namespaces.find(
    (ns) => !ns.startsWith('kube-') && (counts[ns] ?? 0) > 0
  );
  if (nonSystemActive) return nonSystemActive;
  if (summary.namespaces.includes('default')) return 'default';
  const anyActive = summary.namespaces.find((ns) => (counts[ns] ?? 0) > 0);
  return anyActive ?? summary.namespaces[0];
}

async function fetchWithTimeout(
  url: string,
  options: RequestInit = {},
  timeoutMs = 15000
): Promise<Response> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    window.clearTimeout(timer);
  }
}

type ResizeDragKind = 'workspace-vertical' | 'chat-horizontal' | 'chat-vertical';

export default function App() {
  const sessionIdRef = useRef(`sess-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`);
  const initialWorkspacePrefs = useMemo(() => loadWorkspacePreferences(), []);

  const [theme, setTheme] = useState<ThemeMode>(() => loadThemePreference());

  useEffect(() => {
    document.documentElement.classList.toggle('dark', theme === 'dark');
    saveThemePreference(theme);
  }, [theme]);

  const [clusters, setClusters] = useState<K8sClusterSummary[]>([]);
  const [activeClusterId, setActiveClusterId] = useState<string>(initialWorkspacePrefs.activeClusterId);
  const [activeNamespace, setActiveNamespace] = useState<string>(initialWorkspacePrefs.activeNamespace);
  const [clusterState, setClusterState] = useState<K8sClusterState | null>(null);

  const [selectedPodId, setSelectedPodId] = useState<string | null>(() =>
    initialWorkspacePrefs.activeClusterId === 'prod-us-east-1' &&
    initialWorkspacePrefs.activeNamespace === 'production'
      ? 'pod-checkout-3'
      : null
  );
  const [podLogs, setPodLogs] = useState<PodLogEntry[]>([]);

  const [activeFocus, setActiveFocus] = useState<WorkspaceFocus>(initialWorkspacePrefs.activeFocus);
  const [openPanes, setOpenPanes] = useState<OpenPanesState>(initialWorkspacePrefs.openPanes);

  // Drag-resizable split dimensions & MCP Chat dock position
  const [topPanePct, setTopPanePct] = useState<number>(initialWorkspacePrefs.topPanePct);
  const [chatWidthPx, setChatWidthPx] = useState<number>(initialWorkspacePrefs.chatWidthPx);
  const [chatHeightPx, setChatHeightPx] = useState<number>(initialWorkspacePrefs.chatHeightPx);
  const [chatDock, setChatDock] = useState<ChatDock>(initialWorkspacePrefs.chatDock);
  const [activeDrag, setActiveDrag] = useState<ResizeDragKind | null>(null);
  const [dockDrag, setDockDrag] = useState<{
    active: boolean;
    startX: number;
    startY: number;
    target: ChatDock;
  } | null>(null);
  const [mainWidth, setMainWidth] = useState<number>(1000);

  const mainAreaRef = useRef<HTMLElement | null>(null);
  const leftColumnRef = useRef<HTMLDivElement | null>(null);

  const [desktopSidebarOpen, setDesktopSidebarOpen] = useState(
    initialWorkspacePrefs.desktopSidebarOpen
  );
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const [contextModalOpen, setContextModalOpen] = useState(false);

  useEffect(() => {
    saveWorkspacePreferences({
      activeClusterId,
      activeNamespace,
      activeFocus,
      openPanes,
      topPanePct,
      chatWidthPx,
      chatHeightPx,
      chatDock,
      desktopSidebarOpen,
    });
  }, [
    activeClusterId,
    activeNamespace,
    activeFocus,
    openPanes,
    topPanePct,
    chatWidthPx,
    chatHeightPx,
    chatDock,
    desktopSidebarOpen,
  ]);

  const handleToggleSidebar = () => {
    if (window.innerWidth >= 1024) {
      setDesktopSidebarOpen((v) => !v);
    } else {
      setMobileSidebarOpen((v) => !v);
    }
  };

  const [chatLoading, setChatLoading] = useState(false);
  const [elicitationSubmitting, setElicitationSubmitting] = useState(false);
  const [activeElicitation, setActiveElicitation] = useState<McpElicitationRequest | null>(null);
  const [mcpStatus, setMcpStatus] = useState<McpServerStatus | null>(null);
  const [mcpSyncing, setMcpSyncing] = useState(false);

  const [messages, setMessages] = useState<ChatMessage[]>(() => [
    {
      id: 'welcome-1',
      role: 'assistant',
      content:
        'MCP Client ready (`http://localhost:8000/mcp`). Ask me to inspect workloads, analyze pod logs, or run tools from your connected MCP server. Any mutating or ambiguous action will open an explicit confirmation popup.',
      timestamp: new Date().toISOString(),
      clusterContext: 'prod-us-east-1',
      namespaceContext: 'production',
    },
  ]);

  const fetchMcpStatus = useCallback(async () => {
    try {
      const res = await fetch('/api/mcp/status');
      if (!res.ok) return;
      const data = (await res.json()) as McpServerStatus;
      setMcpStatus(data);
    } catch {
      // Ignore transient polling failures
    }
  }, []);

  const handleConnectMcp = useCallback(async (url: string) => {
    setMcpSyncing(true);
    try {
      const res = await fetch('/api/mcp/connect', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url }),
      });
      if (res.ok) {
        const data = (await res.json()) as McpServerStatus;
        setMcpStatus(data);
      }
    } finally {
      setMcpSyncing(false);
    }
  }, []);

  const handleRefreshMcp = useCallback(async () => {
    setMcpSyncing(true);
    try {
      const res = await fetch('/api/mcp/refresh', { method: 'POST' });
      if (res.ok) {
        const data = (await res.json()) as McpServerStatus;
        setMcpStatus(data);
      }
    } finally {
      setMcpSyncing(false);
    }
  }, []);

  useEffect(() => {
    void fetchMcpStatus();
  }, [fetchMcpStatus]);

  // Track <main> container width so split-view resizing works smoothly at any viewport size
  useEffect(() => {
    const el = mainAreaRef.current;
    if (!el) return;
    const updateSize = () => {
      setMainWidth(el.getBoundingClientRect().width);
    };
    updateSize();
    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        setMainWidth(entry.contentRect.width);
      }
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const canSideBySide = mainWidth >= 680;
  const isChatStacked = !canSideBySide || chatDock === 'bottom';
  const effectiveHorizontalDock: 'left' | 'right' = chatDock === 'left' ? 'left' : 'right';

  // Global pointer handlers for resizing split pane dividers
  useEffect(() => {
    if (!activeDrag) return;
    const cursorCls = activeDrag === 'chat-horizontal' ? 'is-cursor-col-resize' : 'is-cursor-row-resize';
    document.body.classList.add(cursorCls);
    const onPointerMove = (e: PointerEvent) => {
      if (activeDrag === 'workspace-vertical' && leftColumnRef.current) {
        const rect = leftColumnRef.current.getBoundingClientRect();
        if (rect.height > 0) {
          const rawPct = ((e.clientY - rect.top) / rect.height) * 100;
          setTopPanePct(Math.max(22, Math.min(78, Math.round(rawPct * 10) / 10)));
        }
      } else if (activeDrag === 'chat-horizontal' && mainAreaRef.current) {
        const rect = mainAreaRef.current.getBoundingClientRect();
        const rawWidth =
          effectiveHorizontalDock === 'left'
            ? e.clientX - rect.left - 12
            : rect.right - e.clientX - 12;
        const maxAllowed = Math.max(320, Math.min(760, rect.width - 260));
        setChatWidthPx(Math.max(260, Math.min(maxAllowed, Math.round(rawWidth))));
      } else if (activeDrag === 'chat-vertical' && mainAreaRef.current) {
        const rect = mainAreaRef.current.getBoundingClientRect();
        const rawHeight = rect.bottom - e.clientY - 12;
        const maxAllowed = Math.max(240, rect.height - 200);
        setChatHeightPx(Math.max(190, Math.min(maxAllowed, Math.round(rawHeight))));
      }
    };
    const onPointerUp = () => {
      setActiveDrag(null);
      document.body.classList.remove(cursorCls);
    };
    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerUp);
    window.addEventListener('pointercancel', onPointerUp);
    window.addEventListener('blur', onPointerUp);
    return () => {
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
      window.removeEventListener('pointercancel', onPointerUp);
      window.removeEventListener('blur', onPointerUp);
      document.body.classList.remove(cursorCls);
    };
  }, [activeDrag, effectiveHorizontalDock]);

  // Global pointer handlers for dragging MCP Chat to dock Left, Right, or Bottom in Split View
  useEffect(() => {
    if (!dockDrag) return;
    if (dockDrag.active) {
      document.body.classList.add('is-cursor-grabbing');
    }
    const onPointerMove = (e: PointerEvent) => {
      const dx = e.clientX - dockDrag.startX;
      const dy = e.clientY - dockDrag.startY;
      const movedEnough = dockDrag.active || Math.hypot(dx, dy) > 8;
      if (!movedEnough) return;

      let nextTarget: ChatDock = dockDrag.target;
      if (mainAreaRef.current) {
        const rect = mainAreaRef.current.getBoundingClientRect();
        const relX = (e.clientX - rect.left) / Math.max(1, rect.width);
        const relY = (e.clientY - rect.top) / Math.max(1, rect.height);
        if (relY > 0.65 || !canSideBySide) {
          nextTarget = 'bottom';
        } else if (relX < 0.45) {
          nextTarget = 'left';
        } else {
          nextTarget = 'right';
        }
      }
      setDockDrag((prev) => (prev ? { ...prev, active: true, target: nextTarget } : null));
    };
    const onPointerUp = () => {
      setDockDrag((prev) => {
        if (prev?.active) {
          setChatDock(prev.target);
        }
        return null;
      });
      document.body.classList.remove('is-cursor-grabbing');
    };
    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerUp);
    window.addEventListener('pointercancel', onPointerUp);
    window.addEventListener('blur', onPointerUp);
    return () => {
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
      window.removeEventListener('pointercancel', onPointerUp);
      window.removeEventListener('blur', onPointerUp);
      document.body.classList.remove('is-cursor-grabbing');
    };
  }, [dockDrag, canSideBySide]);

  const activeClusterIdRef = useRef(activeClusterId);
  const activeNamespaceRef = useRef(activeNamespace);
  const selectedPodIdRef = useRef(selectedPodId);
  const wsRef = useRef<WebSocket | null>(null);
  const lastPodSubKeyRef = useRef<string>('');

  useEffect(() => {
    activeClusterIdRef.current = activeClusterId;
  }, [activeClusterId]);

  useEffect(() => {
    activeNamespaceRef.current = activeNamespace;
  }, [activeNamespace]);

  useEffect(() => {
    selectedPodIdRef.current = selectedPodId;
  }, [selectedPodId]);

  const stateRequestSeqRef = useRef(0);
  const [retryingCluster, setRetryingCluster] = useState(false);

  const fetchClusterSummaries = useCallback(async () => {
    try {
      const res = await fetchWithTimeout('/api/clusters', {}, 15000);
      if (!res.ok) return;
      const data = await res.json();
      const list = (data.clusters ?? []) as K8sClusterSummary[];
      setClusters(list);
      if (list.length > 0) {
        const matched = list.find((c) => c.id === activeClusterIdRef.current);
        if (!matched) {
          const first = list[0];
          setActiveClusterId(first.id);
          setActiveNamespace(pickDefaultNamespace(first));
          setSelectedPodId(null);
          setPodLogs([]);
        } else if (
          matched.watcherState !== 'idle' &&
          !matched.syncing &&
          matched.namespaces.length > 0 &&
          !matched.namespaces.includes(activeNamespaceRef.current)
        ) {
          setActiveNamespace(pickDefaultNamespace(matched));
          setSelectedPodId(null);
          setPodLogs([]);
        }
      }
    } catch {
      // ignore transient network/timeout errors; WebSocket & Retry remain available
    }
  }, []);

  const fetchClusterState = useCallback(async (clusterId: string, namespace?: string) => {
    const seq = ++stateRequestSeqRef.current;
    try {
      const nsQuery = namespace ? `?namespace=${encodeURIComponent(namespace)}` : '';
      const res = await fetchWithTimeout(
        `/api/clusters/${encodeURIComponent(clusterId)}${nsQuery}`,
        {},
        20000
      );
      if (!res.ok) return null;
      const data = await res.json();
      if (seq !== stateRequestSeqRef.current || clusterId !== activeClusterIdRef.current) {
        return null;
      }
      const cluster = data.cluster as K8sClusterState;
      setClusterState(cluster);
      return cluster;
    } catch {
      return null;
    }
  }, []);

  const sendWsSubscribe = useCallback((clusterId: string, namespace: string, podId: string | null) => {
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN || !clusterId) return;
    ws.send(
      JSON.stringify({
        type: 'subscribe',
        clusterId,
        namespace,
        podId,
      })
    );
  }, []);

  useEffect(() => {
    fetchClusterSummaries();
  }, [fetchClusterSummaries]);

  // Persistent WebSocket stream (/api/ws) backed by shared Kubernetes Watch caches
  useEffect(() => {
    let disposed = false;
    let reconnectTimer: number | null = null;
    let pingTimer: number | null = null;
    let retryDelayMs = 1000;

    const connect = () => {
      if (disposed) return;
      const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const wsUrl = `${wsProtocol}//${window.location.host}/api/ws`;
      const ws = new WebSocket(wsUrl);
      wsRef.current = ws;

      ws.onopen = () => {
        if (disposed) {
          ws.close();
          return;
        }
        retryDelayMs = 1000;
        fetchClusterSummaries();
        sendWsSubscribe(
          activeClusterIdRef.current,
          activeNamespaceRef.current,
          selectedPodIdRef.current
        );
        if (pingTimer !== null) window.clearInterval(pingTimer);
        pingTimer = window.setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: 'ping' }));
          }
        }, 25000);
      };

      ws.onmessage = (event) => {
        if (disposed) return;
        let msg: Record<string, unknown>;
        try {
          msg = JSON.parse(String(event.data));
        } catch {
          return;
        }

        const msgType = msg.type;
        if (msgType === 'clusters:update') {
          const list = (msg.clusters ?? []) as K8sClusterSummary[];
          setClusters(list);
          if (list.length > 0) {
            const matched = list.find((c) => c.id === activeClusterIdRef.current);
            if (!matched) {
              const first = list[0];
              const nextNs = pickDefaultNamespace(first);
              setActiveClusterId(first.id);
              setActiveNamespace(nextNs);
              setSelectedPodId(null);
              setPodLogs([]);
            } else if (
              matched.watcherState !== 'idle' &&
              !matched.syncing &&
              matched.namespaces.length > 0 &&
              !matched.namespaces.includes(activeNamespaceRef.current)
            ) {
              setActiveNamespace(pickDefaultNamespace(matched));
              setSelectedPodId(null);
              setPodLogs([]);
            }
          }
          return;
        }

        if (msgType === 'cluster:state') {
          const cluster = msg.cluster as K8sClusterState | undefined;
          if (!cluster || cluster.id !== activeClusterIdRef.current) return;
          setClusterState(cluster);

          const curNs = activeNamespaceRef.current;
          const nsPods = cluster.namespaces[curNs]?.pods ?? [];
          const curPodId = selectedPodIdRef.current;
          if (!curPodId || !nsPods.some((p) => p.id === curPodId)) {
            const nextPodId = pickInitialPodId(cluster, curNs);
            if (nextPodId !== curPodId) {
              setSelectedPodId(nextPodId);
              if (!nextPodId) {
                setPodLogs([]);
              }
            }
          }
          return;
        }

        if (msgType === 'pod:logs:init') {
          if (
            msg.clusterId !== activeClusterIdRef.current ||
            msg.namespace !== activeNamespaceRef.current ||
            (msg.podId ?? null) !== selectedPodIdRef.current
          ) {
            return;
          }
          setPodLogs((msg.logs ?? []) as PodLogEntry[]);
          return;
        }

        if (msgType === 'pod:logs:append') {
          if (
            msg.clusterId !== activeClusterIdRef.current ||
            msg.namespace !== activeNamespaceRef.current ||
            (msg.podId ?? null) !== selectedPodIdRef.current
          ) {
            return;
          }
          const incoming = (msg.logs ?? []) as PodLogEntry[];
          if (incoming.length === 0) return;
          setPodLogs((prev) => {
            const existingIds = new Set(prev.map((item) => item.id));
            const additions = incoming.filter((item) => !existingIds.has(item.id));
            if (additions.length === 0) return prev;
            return [...prev, ...additions].slice(-400);
          });
        }
      };

      ws.onclose = () => {
        if (pingTimer !== null) {
          window.clearInterval(pingTimer);
          pingTimer = null;
        }
        if (wsRef.current === ws) {
          wsRef.current = null;
        }
        if (!disposed) {
          reconnectTimer = window.setTimeout(connect, retryDelayMs);
          retryDelayMs = Math.min(8000, Math.round(retryDelayMs * 1.5));
        }
      };

      ws.onerror = () => {
        // onclose will trigger exponential-backoff reconnect
      };
    };

    const handlePageUnload = () => {
      disposed = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      if (pingTimer !== null) window.clearInterval(pingTimer);
      if (wsRef.current) {
        try {
          wsRef.current.close(1001, 'page unload');
        } catch {
          // ignore close failure during unload
        }
        wsRef.current = null;
      }
    };

    window.addEventListener('pagehide', handlePageUnload);
    window.addEventListener('beforeunload', handlePageUnload);

    connect();

    return () => {
      window.removeEventListener('pagehide', handlePageUnload);
      window.removeEventListener('beforeunload', handlePageUnload);
      handlePageUnload();
    };
  }, [fetchClusterSummaries, sendWsSubscribe]);

  // Push subscription changes (cluster, namespace, or selected pod) over the open WebSocket
  useEffect(() => {
    const podKey = `${activeClusterId}::${activeNamespace}::${selectedPodId ?? ''}`;
    if (lastPodSubKeyRef.current !== podKey) {
      lastPodSubKeyRef.current = podKey;
      setPodLogs([]);
    }
    sendWsSubscribe(activeClusterId, activeNamespace, selectedPodId);
  }, [activeClusterId, activeNamespace, selectedPodId, sendWsSubscribe]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setContextModalOpen((o) => !o);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const handleSelectCluster = (clusterId: string) => {
    if (clusterId === activeClusterId) return;
    const summary = clusters.find((c) => c.id === clusterId);
    const defaultNs = pickDefaultNamespace(summary);
    setActiveClusterId(clusterId);
    setActiveNamespace(defaultNs);
    setSelectedPodId(null);
    setPodLogs([]);
  };

  const handleSelectNamespace = (ns: string) => {
    if (ns === activeNamespace) return;
    setActiveNamespace(ns);
    const nextPod = pickInitialPodId(clusterState, ns);
    setSelectedPodId(nextPod);
    setPodLogs([]);
  };

  const handleSelectContext = (clusterId: string, namespace: string) => {
    setActiveClusterId(clusterId);
    setActiveNamespace(namespace);
    setSelectedPodId(null);
    setPodLogs([]);
  };

  const handleActivateCluster = useCallback(async (clusterId: string) => {
    setClusters((prev) =>
      prev.map((c) =>
        c.id === clusterId ? { ...c, watcherState: 'syncing', syncing: true } : c
      )
    );
    try {
      const res = await fetchWithTimeout(
        `/api/clusters/${encodeURIComponent(clusterId)}/activate`,
        { method: 'POST' },
        20000
      );
      if (!res.ok) return;
      const data = await res.json();
      if (Array.isArray(data.clusters)) {
        setClusters(data.clusters as K8sClusterSummary[]);
      }
    } catch {
      // watcher updates will arrive over WebSocket once connected
    }
  }, []);

  const handleRetryCluster = useCallback(
    async (clusterId: string) => {
      setRetryingCluster(true);
      try {
        const nsQuery =
          clusterId === activeClusterIdRef.current && activeNamespaceRef.current
            ? `?namespace=${encodeURIComponent(activeNamespaceRef.current)}`
            : '';
        const res = await fetchWithTimeout(
          `/api/clusters/${encodeURIComponent(clusterId)}/retry${nsQuery}`,
          { method: 'POST' },
          20000
        );
        if (res.ok) {
          const data = await res.json();
          if (Array.isArray(data.clusters)) {
            setClusters(data.clusters as K8sClusterSummary[]);
          }
        }
        if (clusterId === activeClusterIdRef.current) {
          await fetchClusterState(clusterId, activeNamespaceRef.current);
        }
      } catch {
        // retry stays non-blocking; background watchers continue backing off
      } finally {
        setRetryingCluster(false);
      }
    },
    [fetchClusterState]
  );

  const handleClosePane = (pane: WorkbenchPaneKey) => {
    setOpenPanes((prev) => ({ ...prev, [pane]: false }));
    if (activeFocus !== 'split') {
      setActiveFocus('split');
    }
  };

  const handleTogglePane = (pane: WorkbenchPaneKey) => {
    setOpenPanes((prev) => ({ ...prev, [pane]: !prev[pane] }));
  };

  const handleReopenPane = (pane: WorkbenchPaneKey) => {
    setActiveFocus('split');
    setOpenPanes((prev) => ({ ...prev, [pane]: true }));
  };

  const handleRestoreAllPanes = () => {
    setActiveFocus('split');
    setOpenPanes({ topology: true, telemetry: true, chat: true });
    setTopPanePct(54);
    setChatWidthPx(400);
    setChatHeightPx(320);
    setChatDock('right');
  };

  const handleSelectFocus = (focus: WorkspaceFocus) => {
    setActiveFocus(focus);
    if (focus === 'split' && !openPanes.topology && !openPanes.telemetry && !openPanes.chat) {
      setOpenPanes({ topology: true, telemetry: true, chat: true });
    }
  };

  const handleSendMessage = async (text: string) => {
    const userMsg: ChatMessage = {
      id: `msg-${Date.now()}-u`,
      role: 'user',
      content: text,
      timestamp: new Date().toISOString(),
      clusterContext: activeClusterId,
      namespaceContext: activeNamespace,
    };
    setMessages((prev) => [...prev, userMsg]);
    setChatLoading(true);

    try {
      const res = await fetch('/api/mcp/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          sessionId: sessionIdRef.current,
          clusterId: activeClusterId,
          namespace: activeNamespace,
          selectedPodId,
          message: text,
        }),
      });

      const data = await res.json();
      if (data.mcpStatus) {
        setMcpStatus(data.mcpStatus as McpServerStatus);
      }
      if (!res.ok) {
        throw new Error(data.error || 'MCP server request failed.');
      }

      const assistantMsg: ChatMessage = {
        id: `msg-${Date.now()}-a`,
        role: 'assistant',
        content: data.reply,
        timestamp: new Date().toISOString(),
        clusterContext: activeClusterId,
        namespaceContext: activeNamespace,
        toolTraces: data.toolTraces,
        elicitation: data.elicitation,
        elicitationStatus: data.elicitation ? 'pending' : undefined,
      };
      setMessages((prev) => [...prev, assistantMsg]);

      if (data.elicitation) {
        setActiveElicitation(data.elicitation);
      }
    } catch (err: unknown) {
      const errText = err instanceof Error ? err.message : 'Unable to reach Kubernetes MCP server.';
      setMessages((prev) => [
        ...prev,
        {
          id: `msg-${Date.now()}-err`,
          role: 'assistant',
          content: errText,
          timestamp: new Date().toISOString(),
          clusterContext: activeClusterId,
          namespaceContext: activeNamespace,
          error: true,
        },
      ]);
    } finally {
      setChatLoading(false);
    }
  };

  const handleRespondElicitation = async (
    requestId: string,
    submitted: boolean,
    values?: Record<string, unknown>
  ) => {
    setElicitationSubmitting(true);
    try {
      const res = await fetch('/api/mcp/respond', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          sessionId: sessionIdRef.current,
          requestId,
          submitted,
          values,
        }),
      });
      const data = await res.json();
      if (data.mcpStatus) {
        setMcpStatus(data.mcpStatus as McpServerStatus);
      }
      if (!res.ok) {
        throw new Error(data.error || 'Failed to submit input to MCP server.');
      }

      setMessages((prev) =>
        prev.map((m) =>
          m.elicitation?.requestId === requestId
            ? { ...m, elicitationStatus: submitted ? 'submitted' : 'cancelled' }
            : m
        )
      );

      setActiveElicitation(null);

      setMessages((prev) => [
        ...prev,
        {
          id: `msg-${Date.now()}-res`,
          role: 'assistant',
          content: data.reply,
          timestamp: new Date().toISOString(),
          clusterContext: activeClusterId,
          namespaceContext: activeNamespace,
          toolTraces: data.toolTraces,
          elicitation: data.elicitation,
          elicitationStatus: data.elicitation ? 'pending' : undefined,
        },
      ]);

      if (data.elicitation) {
        setActiveElicitation(data.elicitation);
      }

      if (data.clusterMutated) {
        await Promise.all([
          fetchClusterSummaries(),
          fetchClusterState(activeClusterId, activeNamespace),
        ]);
      }
    } catch (err: unknown) {
      const errText = err instanceof Error ? err.message : 'Failed to process MCP input.';
      setActiveElicitation(null);
      setMessages((prev) => [
        ...prev,
        {
          id: `msg-${Date.now()}-rerr`,
          role: 'assistant',
          content: errText,
          timestamp: new Date().toISOString(),
          clusterContext: activeClusterId,
          namespaceContext: activeNamespace,
          error: true,
        },
      ]);
    } finally {
      setElicitationSubmitting(false);
    }
  };

  const activeNsPods = useMemo(
    () => clusterState?.namespaces[activeNamespace]?.pods ?? [],
    [clusterState, activeNamespace]
  );

  const selectedPod = useMemo(
    () => activeNsPods.find((p) => p.id === selectedPodId) ?? null,
    [activeNsPods, selectedPodId]
  );

  const handleAskMcpFromWorkspace = (prompt: string) => {
    setOpenPanes((prev) => ({ ...prev, chat: true }));
    if (activeFocus === 'topology' || activeFocus === 'telemetry') {
      setActiveFocus('split');
    }
    handleSendMessage(prompt);
  };

  const showTopology =
    activeFocus === 'topology' || (activeFocus === 'split' && openPanes.topology);
  const showTelemetry =
    activeFocus === 'telemetry' || (activeFocus === 'split' && openPanes.telemetry);
  const showChat =
    activeFocus === 'chat' || (activeFocus === 'split' && openPanes.chat);

  const showLeftColumn = showTopology || showTelemetry;
  const bothLeftOpen = showTopology && showTelemetry;
  const hasClosedSplitPanes =
    activeFocus === 'split' && (!openPanes.topology || !openPanes.telemetry || !openPanes.chat);

  const closedPanesList: Array<{ key: WorkbenchPaneKey; label: string; toneClass: string }> = [];
  if (activeFocus === 'split') {
    if (!openPanes.topology) {
      closedPanesList.push({
        key: 'topology',
        label: 'Cluster Topology',
        toneClass:
          'border-indigo-200 dark:border-indigo-800 bg-indigo-50/80 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-900/60',
      });
    }
    if (!openPanes.telemetry) {
      closedPanesList.push({
        key: 'telemetry',
        label: 'Pod Logs & Metrics',
        toneClass:
          'border-emerald-200 dark:border-emerald-800 bg-emerald-50/80 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-100 dark:hover:bg-emerald-900/60',
      });
    }
    if (!openPanes.chat) {
      closedPanesList.push({
        key: 'chat',
        label: 'Kubernetes MCP Chat',
        toneClass:
          'border-violet-200 dark:border-violet-800 bg-violet-50/80 dark:bg-violet-950/50 text-violet-700 dark:text-violet-300 hover:bg-violet-100 dark:hover:bg-violet-900/60',
      });
    }
  }

  const handleStartChatDockDrag = (e: React.PointerEvent<HTMLElement>) => {
    e.preventDefault();
    setDockDrag({
      active: false,
      startX: e.clientX,
      startY: e.clientY,
      target: chatDock,
    });
  };

  return (
    <div
      className={`h-screen w-screen flex bg-slate-100/90 dark:bg-[#070B14] text-slate-900 dark:text-slate-100 overflow-hidden ${
        activeDrag === 'chat-horizontal'
          ? 'cursor-col-resize select-none'
          : activeDrag === 'workspace-vertical' || activeDrag === 'chat-vertical'
          ? 'cursor-row-resize select-none'
          : dockDrag?.active
          ? 'cursor-grabbing select-none'
          : ''
      }`}
    >
      {/* Left Navigation & Context Sidebar */}
      <Sidebar
        clusters={clusters}
        activeCluster={clusterState}
        activeClusterId={activeClusterId}
        activeNamespace={activeNamespace}
        activeFocus={activeFocus}
        openPanes={openPanes}
        theme={theme}
        desktopOpen={desktopSidebarOpen}
        mobileOpen={mobileSidebarOpen}
        onCloseDesktop={() => setDesktopSidebarOpen(false)}
        onCloseMobile={() => setMobileSidebarOpen(false)}
        onSelectCluster={handleSelectCluster}
        onSelectNamespace={handleSelectNamespace}
        onSelectFocus={handleSelectFocus}
        onTogglePane={handleTogglePane}
        onChangeTheme={setTheme}
        onOpenContextModal={() => setContextModalOpen(true)}
        onGoHome={handleRestoreAllPanes}
      />

      {/* Right Content Column */}
      <div className="flex-1 min-w-0 flex flex-col overflow-hidden">
        <TopBar
          activeClusterId={activeClusterId}
          activeNamespace={activeNamespace}
          activeFocus={activeFocus}
          desktopSidebarOpen={desktopSidebarOpen}
          isHomeActive={
            activeFocus === 'split' &&
            openPanes.topology &&
            openPanes.telemetry &&
            openPanes.chat &&
            chatDock === 'right' &&
            topPanePct === 54 &&
            chatWidthPx === 400 &&
            chatHeightPx === 320
          }
          onToggleSidebar={handleToggleSidebar}
          onGoHome={handleRestoreAllPanes}
          onOpenContextModal={() => setContextModalOpen(true)}
        />

        <NamespaceQuotaBar
          cluster={clusterState}
          clusterId={activeClusterId}
          namespace={activeNamespace}
          onAskMcp={handleAskMcpFromWorkspace}
        />

        {/* Conditional Loading / Slow-Cluster / Sync-Retry Notice */}
        {(() => {
          const summary = clusters.find((c) => c.id === activeClusterId);
          const matchingState = clusterState?.id === activeClusterId ? clusterState : null;
          const syncStatus = matchingState?.syncStatus ?? summary?.syncStatus;
          const isSlow = Boolean(matchingState?.slow || summary?.slow || syncStatus?.slow);
          const lastError = matchingState?.lastError ?? summary?.lastError ?? syncStatus?.lastError;
          const isSyncing = Boolean(matchingState?.syncing || summary?.syncing);
          const allSynced = syncStatus
            ? Boolean(syncStatus.allSynced ?? syncStatus.syncedKinds >= syncStatus.totalKinds)
            : !isSyncing;
          const isFullyLoading = Boolean(syncStatus ? !allSynced : isSyncing);
          const showNotice = isSlow || Boolean(lastError) || isFullyLoading;
          if (!showNotice) return null;

          const pendingCore = syncStatus?.pendingCoreKinds ?? [];
          const pendingAll = syncStatus?.pendingKinds ?? [];
          const pendingLabelList = pendingCore.length > 0 ? pendingCore : pendingAll;
          const shownPending = pendingLabelList.slice(0, 4).join(', ');
          const extraPendingCount = Math.max(0, pendingLabelList.length - 4);
          const waitingSuffix = shownPending
            ? ` · waiting on ${shownPending}${extraPendingCount > 0 ? ` +${extraPendingCount}` : ''}`
            : '';
          const progressLabel = syncStatus
            ? pendingCore.length > 0
              ? ` (${syncStatus.syncedCore}/${syncStatus.totalCore} core · ${syncStatus.syncedKinds}/${syncStatus.totalKinds} total${waitingSuffix})`
              : ` (${syncStatus.syncedKinds}/${syncStatus.totalKinds} synced${waitingSuffix})`
            : '';

          const showRetryButton = isSlow || Boolean(lastError);

          return (
            <div
              role="status"
              className={`shrink-0 mx-3 mt-2.5 px-3 py-2 rounded-lg border flex flex-wrap items-center justify-between gap-2 text-xs ${
                isSlow || lastError
                  ? 'bg-amber-50/90 dark:bg-amber-950/35 border-amber-200 dark:border-amber-800/70 text-amber-900 dark:text-amber-200'
                  : 'bg-blue-50/80 dark:bg-blue-950/30 border-blue-200 dark:border-blue-800/70 text-blue-900 dark:text-blue-200'
              }`}
            >
              <div className="flex items-center gap-2 min-w-0">
                {isSlow || lastError ? (
                  <AlertTriangle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                ) : (
                  <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" aria-hidden="true" />
                )}
                <span className="truncate">
                  {lastError
                    ? `${activeClusterId}: ${lastError}${progressLabel}`
                    : `Loading ${activeClusterId}${progressLabel} — resources appear automatically as they arrive.`}
                </span>
              </div>
              {showRetryButton ? (
                <button
                  type="button"
                  disabled={retryingCluster}
                  onClick={() => handleRetryCluster(activeClusterId)}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-current/25 bg-white/70 dark:bg-[#0F1624]/70 hover:bg-white dark:hover:bg-[#0F1624] font-medium transition-colors cursor-pointer disabled:opacity-60"
                >
                  <RotateCcw className={`w-3 h-3 ${retryingCluster ? 'animate-spin' : ''}`} aria-hidden="true" />
                  {retryingCluster ? 'Retrying...' : 'Retry now'}
                </button>
              ) : (
                <button
                  type="button"
                  disabled
                  aria-busy="true"
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-current/25 bg-white/60 dark:bg-[#0F1624]/60 font-medium opacity-85 cursor-wait whitespace-nowrap shrink-0"
                >
                  <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" />
                  Loading...
                </button>
              )}
            </div>
          );
        })()}

        {/* Instant Restore Bar for Closed Split-View Tabs */}
        {hasClosedSplitPanes && (showTopology || showTelemetry || showChat) && (
          <div className="shrink-0 px-3 pt-2.5 flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
                Closed tabs:
              </span>
              {closedPanesList.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  onClick={() => handleReopenPane(item.key)}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border text-xs font-medium transition-colors cursor-pointer ${item.toneClass}`}
                >
                  <Plus className="w-3.5 h-3.5" aria-hidden="true" />
                  {item.label}
                </button>
              ))}
            </div>

            <button
              type="button"
              onClick={handleRestoreAllPanes}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-slate-300 dark:border-slate-700 bg-white dark:bg-[#0F1624] hover:bg-slate-50 dark:hover:bg-slate-800 text-xs font-medium text-slate-700 dark:text-slate-300 transition-colors cursor-pointer"
            >
              <RotateCcw className="w-3 h-3" aria-hidden="true" />
              Restore All
            </button>
          </div>
        )}

        <main
          ref={mainAreaRef}
          className={`relative flex-1 min-h-0 p-3 flex overflow-hidden ${
            showLeftColumn && showChat
              ? isChatStacked
                ? 'flex-col'
                : effectiveHorizontalDock === 'left'
                ? 'flex-row-reverse'
                : 'flex-row'
              : 'flex-col'
          }`}
        >
          {/* Drop zones overlay while dragging MCP Chat header in Split View */}
          {dockDrag?.active && showLeftColumn && showChat && (
            <div className="pointer-events-none absolute inset-3 z-30 flex flex-col gap-2">
              {canSideBySide && (
                <div className="flex-1 flex gap-2">
                  <div
                    className={`flex-1 rounded-lg border-2 border-dashed flex items-center justify-center text-xs font-semibold transition-colors ${
                      dockDrag.target === 'left'
                        ? 'border-violet-500 bg-violet-500/15 text-violet-700 dark:text-violet-300'
                        : 'border-slate-300/80 dark:border-slate-700/80 bg-slate-900/5 dark:bg-slate-950/30 text-slate-500 dark:text-slate-400'
                    }`}
                  >
                    Dock MCP Chat Left
                  </div>
                  <div
                    className={`flex-1 rounded-lg border-2 border-dashed flex items-center justify-center text-xs font-semibold transition-colors ${
                      dockDrag.target === 'right'
                        ? 'border-violet-500 bg-violet-500/15 text-violet-700 dark:text-violet-300'
                        : 'border-slate-300/80 dark:border-slate-700/80 bg-slate-900/5 dark:bg-slate-950/30 text-slate-500 dark:text-slate-400'
                    }`}
                  >
                    Dock MCP Chat Right
                  </div>
                </div>
              )}
              <div
                className={`h-24 rounded-lg border-2 border-dashed flex items-center justify-center text-xs font-semibold transition-colors ${
                  dockDrag.target === 'bottom'
                    ? 'border-violet-500 bg-violet-500/15 text-violet-700 dark:text-violet-300'
                    : 'border-slate-300/80 dark:border-slate-700/80 bg-slate-900/5 dark:bg-slate-950/30 text-slate-500 dark:text-slate-400'
                }`}
              >
                Dock MCP Chat Bottom
              </div>
            </div>
          )}

          {!showTopology && !showTelemetry && !showChat ? (
            <div className="flex-1 bg-white dark:bg-[#0F1624] border border-slate-200 dark:border-slate-800 rounded-lg flex flex-col items-center justify-center p-8 text-center">
              <LayoutGrid className="w-8 h-8 text-slate-400 dark:text-slate-500 mb-3" aria-hidden="true" />
              <h2 className="font-display text-sm font-semibold text-slate-900 dark:text-slate-100">
                All Split View Tabs Closed
              </h2>
              <p className="text-xs text-slate-500 dark:text-slate-400 mt-1 max-w-sm">
                Reopen individual panels below or restore the full workbench layout.
              </p>
              <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
                {closedPanesList.map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    onClick={() => handleReopenPane(item.key)}
                    className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border text-xs font-medium transition-colors cursor-pointer ${item.toneClass}`}
                  >
                    <Plus className="w-3.5 h-3.5" aria-hidden="true" />
                    {item.label}
                  </button>
                ))}
                <button
                  type="button"
                  onClick={handleRestoreAllPanes}
                  className="px-4 py-1.5 rounded-md bg-blue-600 hover:bg-blue-700 text-xs font-semibold text-white transition-colors cursor-pointer"
                >
                  Restore All Tabs
                </button>
              </div>
            </div>
          ) : (
            <>
              {showLeftColumn && (
                <div
                  ref={leftColumnRef}
                  className="flex-1 min-w-0 min-h-0 flex flex-col overflow-hidden"
                >
                  {showTopology && (
                    <div
                      style={bothLeftOpen ? { height: `${topPanePct}%` } : undefined}
                      className={`${bothLeftOpen ? 'shrink-0 min-h-[140px]' : 'flex-1'} min-h-0`}
                    >
                      <TopologyGraph
                        cluster={clusterState}
                        namespace={activeNamespace}
                        selectedPodId={selectedPodId}
                        isDark={theme === 'dark'}
                        onSelectPod={(podId) => setSelectedPodId(podId)}
                        onAskMcp={handleAskMcpFromWorkspace}
                        onClose={() => handleClosePane('topology')}
                      />
                    </div>
                  )}

                  {/* Vertical Resize Handle between Topology & Telemetry */}
                  {bothLeftOpen && (
                    <div
                      role="separator"
                      aria-orientation="horizontal"
                      aria-label="Resize topology and telemetry panes"
                      onPointerDown={(e) => {
                        e.preventDefault();
                        setActiveDrag('workspace-vertical');
                      }}
                      className="h-3.5 shrink-0 flex items-center justify-center cursor-row-resize touch-none group"
                    >
                      <div
                        className={`h-1 w-16 rounded-full transition-colors ${
                          activeDrag === 'workspace-vertical'
                            ? 'bg-blue-600 dark:bg-blue-400'
                            : 'bg-slate-300 dark:bg-slate-700 group-hover:bg-blue-500 dark:group-hover:bg-blue-400'
                        }`}
                      />
                    </div>
                  )}

                  {showTelemetry && (
                    <div className="flex-1 min-h-[140px]">
                      <PodTelemetryWindow
                        pods={activeNsPods}
                        selectedPod={selectedPod}
                        logs={podLogs}
                        isDark={theme === 'dark'}
                        onSelectPod={(podId) => setSelectedPodId(podId)}
                        onAskMcp={handleAskMcpFromWorkspace}
                        onClose={() => handleClosePane('telemetry')}
                      />
                    </div>
                  )}
                </div>
              )}

              {/* Resize Handle between Workspace & MCP Chat (works in BOTH side-by-side & stacked layouts) */}
              {showLeftColumn && showChat && (
                <div
                  role="separator"
                  aria-orientation={isChatStacked ? 'horizontal' : 'vertical'}
                  aria-label="Resize MCP chat window"
                  onPointerDown={(e) => {
                    e.preventDefault();
                    setActiveDrag(isChatStacked ? 'chat-vertical' : 'chat-horizontal');
                  }}
                  className={
                    isChatStacked
                      ? 'h-3.5 w-full shrink-0 flex items-center justify-center cursor-row-resize touch-none group'
                      : 'w-3.5 h-full shrink-0 flex items-center justify-center cursor-col-resize touch-none group'
                  }
                >
                  <div
                    className={`rounded-full transition-colors ${
                      isChatStacked ? 'h-1 w-16' : 'w-1 h-16'
                    } ${
                      activeDrag === 'chat-horizontal' || activeDrag === 'chat-vertical'
                        ? 'bg-violet-600 dark:bg-violet-400'
                        : 'bg-slate-300 dark:bg-slate-600 group-hover:bg-violet-500 dark:group-hover:bg-violet-400'
                    }`}
                  />
                </div>
              )}

              {showChat && (
                <div
                  style={
                    showLeftColumn
                      ? isChatStacked
                        ? { height: `${chatHeightPx}px` }
                        : { width: `${chatWidthPx}px` }
                      : undefined
                  }
                  className={
                    showLeftColumn
                      ? isChatStacked
                        ? 'w-full shrink-0 min-h-[190px]'
                        : 'h-full shrink-0 min-w-[260px]'
                      : 'flex-1 h-full w-full min-h-0'
                  }
                >
                  <McpChatWindow
                    clusterId={activeClusterId}
                    namespace={activeNamespace}
                    messages={messages}
                    loading={chatLoading}
                    mcpStatus={mcpStatus}
                    mcpSyncing={mcpSyncing}
                    canDragDock={showLeftColumn && activeFocus === 'split'}
                    isDraggingDock={Boolean(dockDrag?.active)}
                    onStartDragDock={handleStartChatDockDrag}
                    onConnectMcp={handleConnectMcp}
                    onRefreshMcp={handleRefreshMcp}
                    onSendMessage={handleSendMessage}
                    onClearChat={() =>
                      setMessages([
                        {
                          id: `welcome-${Date.now()}`,
                          role: 'assistant',
                          content: `Started a fresh MCP session scoped to \`${activeClusterId}\` / \`${activeNamespace}\`${
                            mcpStatus?.connected && mcpStatus.serverName
                              ? ` on \`${mcpStatus.serverName}\` (${mcpStatus.toolCount} tools)`
                              : ''
                          }.`,
                          timestamp: new Date().toISOString(),
                          clusterContext: activeClusterId,
                          namespaceContext: activeNamespace,
                        },
                      ])
                    }
                    onReopenElicitation={(req) => setActiveElicitation(req)}
                    onClose={() => handleClosePane('chat')}
                  />
                </div>
              )}
            </>
          )}
        </main>
      </div>

      <McpInputModal
        request={activeElicitation}
        submitting={elicitationSubmitting}
        onSubmit={(reqId, vals) => handleRespondElicitation(reqId, true, vals)}
        onCancel={(reqId) => handleRespondElicitation(reqId, false)}
        onMinimize={() => setActiveElicitation(null)}
      />

      <ContextSwitchModal
        open={contextModalOpen}
        clusters={clusters}
        activeClusterId={activeClusterId}
        activeNamespace={activeNamespace}
        onSelectContext={handleSelectContext}
        onActivateCluster={handleActivateCluster}
        onRetryCluster={handleRetryCluster}
        onClose={() => setContextModalOpen(false)}
      />
    </div>
  );
}
