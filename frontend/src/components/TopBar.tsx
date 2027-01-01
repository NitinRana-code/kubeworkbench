import { ArrowLeftRight, LayoutGrid, Menu, PanelLeftOpen } from 'lucide-react';
import type { WorkspaceFocus } from './Sidebar';

interface TopBarProps {
  activeClusterId: string;
  activeNamespace: string;
  activeFocus: WorkspaceFocus;
  desktopSidebarOpen: boolean;
  isHomeActive: boolean;
  onToggleSidebar: () => void;
  onGoHome: () => void;
  onOpenContextModal: () => void;
}

const FOCUS_META: Record<WorkspaceFocus, { label: string; colorClass: string }> = {
  split: {
    label: 'Workbench Overview',
    colorClass: 'text-blue-700 dark:text-blue-400',
  },
  topology: {
    label: 'Cluster Topology',
    colorClass: 'text-indigo-700 dark:text-indigo-400',
  },
  telemetry: {
    label: 'Pod Telemetry',
    colorClass: 'text-emerald-700 dark:text-emerald-400',
  },
  chat: {
    label: 'MCP Console',
    colorClass: 'text-violet-700 dark:text-violet-400',
  },
};

export function TopBar({
  activeClusterId,
  activeNamespace,
  activeFocus,
  desktopSidebarOpen,
  isHomeActive,
  onToggleSidebar,
  onGoHome,
  onOpenContextModal,
}: TopBarProps) {
  const focusInfo = FOCUS_META[activeFocus];

  return (
    <header className="h-14 shrink-0 border-b border-slate-200 dark:border-slate-800 bg-white/95 dark:bg-[#0F1624] px-4 sm:px-5 flex items-center justify-between gap-4 sm:gap-8">
      {/* Zone 1: Universal Sidebar Toggle, Home Button & Contextual Breadcrumb */}
      <div className="flex items-center gap-2.5 sm:gap-3 min-w-0">
        <button
          type="button"
          onClick={onToggleSidebar}
          title={desktopSidebarOpen ? 'Open navigation sidebar' : 'Expand sidebar'}
          aria-label="Toggle navigation sidebar"
          className={`p-1.5 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-[#0A0F1A] text-slate-600 dark:text-slate-300 hover:text-indigo-700 dark:hover:text-indigo-300 hover:border-indigo-300 dark:hover:border-indigo-700 hover:bg-indigo-50 dark:hover:bg-slate-800 cursor-pointer shrink-0 transition-colors ${
            desktopSidebarOpen ? 'lg:hidden' : ''
          }`}
        >
          <Menu className="lg:hidden w-4 h-4" />
          {!desktopSidebarOpen && <PanelLeftOpen className="hidden lg:block w-4 h-4" />}
        </button>

        <button
          type="button"
          onClick={onGoHome}
          disabled={isHomeActive}
          title={isHomeActive ? 'You are on the default view' : 'Return to default view'}
          aria-label="Return to default view"
          className={`inline-flex items-center gap-1.5 rounded-md text-xs font-medium transition-colors whitespace-nowrap shrink-0 ${
            isHomeActive
              ? 'p-1.5 text-slate-400 dark:text-slate-500 cursor-default'
              : 'px-2 py-1.5 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-blue-700 dark:hover:text-blue-300 cursor-pointer'
          }`}
        >
          <LayoutGrid className="w-4 h-4 shrink-0" aria-hidden="true" />
          {!isHomeActive && <span className="hidden sm:inline">Default view</span>}
        </button>

        <span className="h-4 w-px bg-slate-200 dark:bg-slate-800 shrink-0" aria-hidden="true" />

        <div className="flex items-center gap-2 text-xs min-w-0 whitespace-nowrap">
          <span className="font-mono font-medium text-sky-700 dark:text-sky-400 truncate">
            {activeClusterId}
          </span>
          <span className="text-slate-300 dark:text-slate-600" aria-hidden="true">
            /
          </span>
          <span className="font-mono font-semibold text-indigo-700 dark:text-indigo-400 truncate">
            {activeNamespace}
          </span>
        </div>
      </div>

      {/* Zone 2: Active Workspace Title */}
      <div className={`hidden sm:block text-xs font-semibold whitespace-nowrap shrink-0 ${focusInfo.colorClass}`}>
        {focusInfo.label}
      </div>

      {/* Zone 3: Single Primary Action */}
      <div className="flex items-center shrink-0">
        <button
          type="button"
          onClick={onOpenContextModal}
          className="inline-flex items-center gap-2 px-3.5 py-2 rounded-md bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-700 hover:to-indigo-700 text-xs font-semibold text-white shadow-xs transition-all whitespace-nowrap shrink-0 cursor-pointer"
        >
          <ArrowLeftRight className="w-3.5 h-3.5" aria-hidden="true" />
          Switch Context
        </button>
      </div>
    </header>
  );
}
