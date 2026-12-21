import type { OpenPanesState, ThemeMode, WorkspaceFocus } from '../components/Sidebar';

export type ChatDock = 'right' | 'left' | 'bottom';
export type TopologyFilterMode = 'all' | 'linked' | 'issues';
export type TopologyCompactPreference = 'auto' | 'compact' | 'expanded';
export type TelemetryPaneMode = 'split' | 'metrics' | 'logs';
export type LogLevelFilter = 'ALL' | 'INFO' | 'WARN' | 'ERROR';

export interface WorkspacePreferences {
  activeClusterId: string;
  activeNamespace: string;
  activeFocus: WorkspaceFocus;
  openPanes: OpenPanesState;
  topPanePct: number;
  chatWidthPx: number;
  chatHeightPx: number;
  chatDock: ChatDock;
  desktopSidebarOpen: boolean;
}

export interface TopologyPreferences {
  showNodes: boolean;
  showConfigs: boolean;
  showPvcs: boolean;
  showLegend: boolean;
  showMinimap: boolean;
  compactPreference: TopologyCompactPreference;
  filterMode: TopologyFilterMode;
}

export interface TelemetryPreferences {
  paneMode: TelemetryPaneMode;
  levelFilter: LogLevelFilter;
}

const STORAGE_KEYS = {
  theme: 'kubecontext-theme',
  workspace: 'kubecontext-workspace-prefs-v1',
  topology: 'kubecontext-topology-prefs-v1',
  telemetry: 'kubecontext-telemetry-prefs-v1',
} as const;

export const DEFAULT_WORKSPACE_PREFS: WorkspacePreferences = {
  activeClusterId: 'prod-us-east-1',
  activeNamespace: 'production',
  activeFocus: 'split',
  openPanes: {
    topology: true,
    telemetry: true,
    chat: true,
  },
  topPanePct: 54,
  chatWidthPx: 400,
  chatHeightPx: 320,
  chatDock: 'right',
  desktopSidebarOpen: true,
};

export const DEFAULT_TOPOLOGY_PREFS: TopologyPreferences = {
  showNodes: true,
  showConfigs: true,
  showPvcs: true,
  showLegend: true,
  showMinimap: true,
  compactPreference: 'auto',
  filterMode: 'all',
};

export const DEFAULT_TELEMETRY_PREFS: TelemetryPreferences = {
  paneMode: 'split',
  levelFilter: 'ALL',
};

function readStorageJson<T>(key: string): Partial<T> | null {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? (parsed as Partial<T>) : null;
  } catch {
    return null;
  }
}

function writeStorageJson<T>(key: string, value: T): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // ignore storage quota or privacy-mode failures
  }
}

function clampNumber(value: unknown, min: number, max: number, fallback: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback;
  return Math.max(min, Math.min(max, value));
}

export function loadThemePreference(): ThemeMode {
  try {
    return localStorage.getItem(STORAGE_KEYS.theme) === 'dark' ? 'dark' : 'light';
  } catch {
    return 'light';
  }
}

export function saveThemePreference(theme: ThemeMode): void {
  try {
    localStorage.setItem(STORAGE_KEYS.theme, theme);
  } catch {
    // ignore storage failure
  }
}

export function loadWorkspacePreferences(): WorkspacePreferences {
  const saved = readStorageJson<WorkspacePreferences>(STORAGE_KEYS.workspace);
  if (!saved) return DEFAULT_WORKSPACE_PREFS;

  const validFocus =
    saved.activeFocus === 'split' ||
    saved.activeFocus === 'topology' ||
    saved.activeFocus === 'telemetry' ||
    saved.activeFocus === 'chat'
      ? saved.activeFocus
      : DEFAULT_WORKSPACE_PREFS.activeFocus;

  const validDock =
    saved.chatDock === 'right' || saved.chatDock === 'left' || saved.chatDock === 'bottom'
      ? saved.chatDock
      : DEFAULT_WORKSPACE_PREFS.chatDock;

  const rawPanes = saved.openPanes;
  const openPanes: OpenPanesState =
    rawPanes && typeof rawPanes === 'object'
      ? {
          topology:
            typeof rawPanes.topology === 'boolean'
              ? rawPanes.topology
              : DEFAULT_WORKSPACE_PREFS.openPanes.topology,
          telemetry:
            typeof rawPanes.telemetry === 'boolean'
              ? rawPanes.telemetry
              : DEFAULT_WORKSPACE_PREFS.openPanes.telemetry,
          chat:
            typeof rawPanes.chat === 'boolean'
              ? rawPanes.chat
              : DEFAULT_WORKSPACE_PREFS.openPanes.chat,
        }
      : { ...DEFAULT_WORKSPACE_PREFS.openPanes };

  return {
    activeClusterId:
      typeof saved.activeClusterId === 'string' && saved.activeClusterId.trim()
        ? saved.activeClusterId
        : DEFAULT_WORKSPACE_PREFS.activeClusterId,
    activeNamespace:
      typeof saved.activeNamespace === 'string' && saved.activeNamespace.trim()
        ? saved.activeNamespace
        : DEFAULT_WORKSPACE_PREFS.activeNamespace,
    activeFocus: validFocus,
    openPanes,
    topPanePct: clampNumber(saved.topPanePct, 22, 78, DEFAULT_WORKSPACE_PREFS.topPanePct),
    chatWidthPx: clampNumber(saved.chatWidthPx, 260, 760, DEFAULT_WORKSPACE_PREFS.chatWidthPx),
    chatHeightPx: clampNumber(saved.chatHeightPx, 190, 640, DEFAULT_WORKSPACE_PREFS.chatHeightPx),
    chatDock: validDock,
    desktopSidebarOpen:
      typeof saved.desktopSidebarOpen === 'boolean'
        ? saved.desktopSidebarOpen
        : DEFAULT_WORKSPACE_PREFS.desktopSidebarOpen,
  };
}

export function saveWorkspacePreferences(prefs: WorkspacePreferences): void {
  writeStorageJson(STORAGE_KEYS.workspace, prefs);
}

export function loadTopologyPreferences(): TopologyPreferences {
  const saved = readStorageJson<TopologyPreferences>(STORAGE_KEYS.topology);
  if (!saved) return DEFAULT_TOPOLOGY_PREFS;

  const validCompact =
    saved.compactPreference === 'auto' ||
    saved.compactPreference === 'compact' ||
    saved.compactPreference === 'expanded'
      ? saved.compactPreference
      : DEFAULT_TOPOLOGY_PREFS.compactPreference;

  const validFilter =
    saved.filterMode === 'all' || saved.filterMode === 'linked' || saved.filterMode === 'issues'
      ? saved.filterMode
      : DEFAULT_TOPOLOGY_PREFS.filterMode;

  return {
    showNodes:
      typeof saved.showNodes === 'boolean' ? saved.showNodes : DEFAULT_TOPOLOGY_PREFS.showNodes,
    showConfigs:
      typeof saved.showConfigs === 'boolean'
        ? saved.showConfigs
        : DEFAULT_TOPOLOGY_PREFS.showConfigs,
    showPvcs:
      typeof saved.showPvcs === 'boolean' ? saved.showPvcs : DEFAULT_TOPOLOGY_PREFS.showPvcs,
    showLegend:
      typeof saved.showLegend === 'boolean' ? saved.showLegend : DEFAULT_TOPOLOGY_PREFS.showLegend,
    showMinimap:
      typeof saved.showMinimap === 'boolean'
        ? saved.showMinimap
        : DEFAULT_TOPOLOGY_PREFS.showMinimap,
    compactPreference: validCompact,
    filterMode: validFilter,
  };
}

export function saveTopologyPreferences(prefs: TopologyPreferences): void {
  writeStorageJson(STORAGE_KEYS.topology, prefs);
}

export function loadTelemetryPreferences(): TelemetryPreferences {
  const saved = readStorageJson<TelemetryPreferences>(STORAGE_KEYS.telemetry);
  if (!saved) return DEFAULT_TELEMETRY_PREFS;

  const validPaneMode =
    saved.paneMode === 'split' || saved.paneMode === 'metrics' || saved.paneMode === 'logs'
      ? saved.paneMode
      : DEFAULT_TELEMETRY_PREFS.paneMode;

  const validLevel =
    saved.levelFilter === 'ALL' ||
    saved.levelFilter === 'INFO' ||
    saved.levelFilter === 'WARN' ||
    saved.levelFilter === 'ERROR'
      ? saved.levelFilter
      : DEFAULT_TELEMETRY_PREFS.levelFilter;

  return {
    paneMode: validPaneMode,
    levelFilter: validLevel,
  };
}

export function saveTelemetryPreferences(prefs: TelemetryPreferences): void {
  writeStorageJson(STORAGE_KEYS.telemetry, prefs);
}
