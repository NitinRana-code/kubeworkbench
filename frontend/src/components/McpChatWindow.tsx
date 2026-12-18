import { useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  GripVertical,
  Loader2,
  Send,
  TerminalSquare,
  Trash2,
  Wrench,
  X,
} from 'lucide-react';
import type { ChatMessage, McpElicitationRequest } from '../types/k8s';
import { formatTimeShort } from '../utils/format';

interface McpChatWindowProps {
  clusterId: string;
  namespace: string;
  messages: ChatMessage[];
  loading: boolean;
  canDragDock?: boolean;
  isDraggingDock?: boolean;
  onStartDragDock?: (e: React.PointerEvent<HTMLElement>) => void;
  onSendMessage: (text: string) => void;
  onClearChat: () => void;
  onReopenElicitation: (request: McpElicitationRequest) => void;
  onClose?: () => void;
}

function renderFormattedText(text: string) {
  const lines = text.split('\n');
  return lines.map((line, i) => {
    const parts = line.split(/(`[^`]+`|\*\*[^*]+\*\*)/g);
    return (
      <div key={i} className={line.trim() === '' ? 'h-2' : 'leading-relaxed'}>
        {parts.map((part, j) => {
          if (part.startsWith('`') && part.endsWith('`')) {
            return (
              <code
                key={j}
                className="px-1.5 py-0.5 mx-0.5 rounded bg-slate-200/80 dark:bg-slate-800 text-violet-800 dark:text-sky-300 font-mono text-[11px]"
              >
                {part.slice(1, -1)}
              </code>
            );
          }
          if (part.startsWith('**') && part.endsWith('**')) {
            return (
              <strong key={j} className="font-semibold text-slate-900 dark:text-slate-100">
                {part.slice(2, -2)}
              </strong>
            );
          }
          return <span key={j}>{part}</span>;
        })}
      </div>
    );
  });
}

export function McpChatWindow({
  clusterId,
  namespace,
  messages,
  loading,
  canDragDock = false,
  isDraggingDock = false,
  onStartDragDock,
  onSendMessage,
  onClearChat,
  onReopenElicitation,
  onClose,
}: McpChatWindowProps) {
  const [input, setInput] = useState('');
  const [expandedTraces, setExpandedTraces] = useState<Record<string, boolean>>({});
  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages.length, loading]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = input.trim();
    if (!trimmed || loading) return;
    onSendMessage(trimmed);
    setInput('');
  };

  const quickPrompts = [
    {
      label: 'Diagnose pods',
      prompt: `Inspect pods in ${namespace} and diagnose any unhealthy or restarting containers.`,
    },
    {
      label: 'Scale deployment',
      prompt: `Scale a deployment in ${namespace} — ask me for the target deployment and replica count.`,
    },
    {
      label: 'Restart pod',
      prompt: `Restart an unhealthy or selected pod in ${namespace} after confirming with me.`,
    },
  ];

  return (
    <aside
      aria-label="Kubernetes MCP Chat Window"
      className={`flex flex-col h-full bg-white dark:bg-[#0F1624] border rounded-lg overflow-hidden shadow-xs transition-shadow ${
        isDraggingDock
          ? 'border-violet-500 ring-2 ring-violet-500/50 shadow-lg'
          : 'border-slate-200 dark:border-slate-800'
      }`}
    >
      {/* Chat Window Header */}
      <div className="shrink-0 px-3.5 py-2 border-b border-slate-200 dark:border-slate-800 bg-gradient-to-r from-violet-50/80 via-indigo-50/50 to-slate-50/80 dark:from-[#16152B] dark:via-[#121A2B] dark:to-[#121A2B] flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          {canDragDock && (
            <button
              type="button"
              onPointerDown={onStartDragDock}
              title="Drag to move MCP Chat (Left, Right, or Bottom) in Split View"
              aria-label="Drag to reposition MCP Chat in split view"
              className="p-1 -ml-1 rounded text-slate-400 hover:text-violet-600 dark:hover:text-violet-400 hover:bg-slate-200/70 dark:hover:bg-slate-800 cursor-grab active:cursor-grabbing touch-none shrink-0 transition-colors"
            >
              <GripVertical className="w-4 h-4" />
            </button>
          )}
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <TerminalSquare
                className="w-4 h-4 text-violet-600 dark:text-violet-400 shrink-0"
                aria-hidden="true"
              />
              <h2 className="font-display text-sm font-semibold text-slate-900 dark:text-slate-100 truncate">
                Kubernetes MCP Chat
              </h2>
            </div>
            <div className="text-[11px] font-mono text-slate-500 dark:text-slate-400 truncate mt-0.5">
              {clusterId} / {namespace}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            onClick={onClearChat}
            title="Clear conversation"
            aria-label="Clear conversation"
            className="p-1.5 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-[#0A0F1A] hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200 transition-colors cursor-pointer"
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>

          {onClose && (
            <button
              type="button"
              onClick={onClose}
              title="Close Kubernetes MCP Chat tab"
              aria-label="Close Kubernetes MCP Chat tab"
              className="p-1.5 rounded-md text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/70 dark:hover:bg-slate-800 transition-colors cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Messages */}
      <div
        ref={scrollRef}
        className="flex-1 overflow-y-auto p-3.5 space-y-3.5 bg-[#F8FAFC]/60 dark:bg-[#0A0F1A]/70"
      >
        {messages.map((msg) => {
          const isUser = msg.role === 'user';
          const traceOpen = expandedTraces[msg.id] ?? false;

          return (
            <div
              key={msg.id}
              className={`flex flex-col gap-1.5 ${isUser ? 'items-end' : 'items-start'}`}
            >
              <div className="flex items-center gap-2 text-[11px] text-slate-500 dark:text-slate-400 px-1 tabular-nums">
                <span
                  className={`font-semibold ${
                    isUser
                      ? 'text-blue-700 dark:text-blue-400'
                      : 'text-violet-700 dark:text-violet-400'
                  }`}
                >
                  {isUser ? 'Operator' : 'MCP Server'}
                </span>
                <span aria-hidden="true">·</span>
                <span className="font-mono">{msg.namespaceContext}</span>
                <span aria-hidden="true">·</span>
                <span>{formatTimeShort(msg.timestamp)}</span>
              </div>

              <div
                className={`max-w-[95%] rounded-lg px-3.5 py-2.5 text-xs ${
                  isUser
                    ? 'bg-blue-50 dark:bg-blue-950/60 border border-blue-200 dark:border-blue-800 text-slate-900 dark:text-slate-100'
                    : msg.error
                    ? 'bg-rose-50 dark:bg-rose-950/50 border border-rose-200 dark:border-rose-700/60 text-rose-900 dark:text-rose-200'
                    : 'bg-white dark:bg-[#121A2B] border border-slate-200 dark:border-slate-800 text-slate-800 dark:text-slate-200 shadow-2xs'
                }`}
              >
                <div className="space-y-1">{renderFormattedText(msg.content)}</div>

                {msg.toolTraces && msg.toolTraces.length > 0 && (
                  <div className="mt-2.5 pt-2 border-t border-slate-200 dark:border-slate-800">
                    <button
                      type="button"
                      onClick={() =>
                        setExpandedTraces((prev) => ({ ...prev, [msg.id]: !traceOpen }))
                      }
                      className="flex items-center gap-1.5 text-[11px] font-mono text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 cursor-pointer"
                    >
                      {traceOpen ? (
                        <ChevronDown className="w-3 h-3" />
                      ) : (
                        <ChevronRight className="w-3 h-3" />
                      )}
                      <Wrench className="w-3 h-3 text-violet-500 dark:text-violet-400" aria-hidden="true" />
                      <span>
                        {msg.toolTraces.length} MCP tool{' '}
                        {msg.toolTraces.length === 1 ? 'call' : 'calls'}
                      </span>
                    </button>

                    {traceOpen && (
                      <div className="mt-2 space-y-1.5">
                        {msg.toolTraces.map((trace) => (
                          <div
                            key={trace.id}
                            className="rounded bg-slate-50 dark:bg-[#0A0F1A] border border-slate-200 dark:border-slate-800 p-2 font-mono text-[11px]"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-violet-700 dark:text-sky-300 font-semibold">
                                {trace.name}
                              </span>
                              <span
                                className={
                                  trace.status === 'completed'
                                    ? 'text-emerald-700 dark:text-emerald-400 font-medium'
                                    : trace.status === 'awaiting_input'
                                    ? 'text-amber-700 dark:text-amber-400 font-medium'
                                    : 'text-rose-700 dark:text-rose-400 font-medium'
                                }
                              >
                                {trace.status}
                              </span>
                            </div>
                            {trace.resultSummary && (
                              <div className="text-slate-600 dark:text-slate-400 mt-1 break-words">
                                {trace.resultSummary}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {msg.elicitation && (
                  <div className="mt-2.5 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-[#0A0F1A] p-2.5 flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      {msg.elicitationStatus === 'submitted' ? (
                        <CheckCircle2
                          className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0"
                          aria-hidden="true"
                        />
                      ) : msg.elicitationStatus === 'cancelled' ? (
                        <AlertCircle
                          className="w-4 h-4 text-slate-400 shrink-0"
                          aria-hidden="true"
                        />
                      ) : (
                        <Clock
                          className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0"
                          aria-hidden="true"
                        />
                      )}
                      <div className="min-w-0">
                        <div className="font-medium text-slate-900 dark:text-slate-100 truncate">
                          {msg.elicitation.title}
                        </div>
                        <div className="text-[11px] text-slate-500 dark:text-slate-400">
                          {msg.elicitationStatus === 'submitted'
                            ? 'Input submitted to MCP'
                            : msg.elicitationStatus === 'cancelled'
                            ? 'Cancelled by operator'
                            : 'Waiting for popup input'}
                        </div>
                      </div>
                    </div>

                    {msg.elicitationStatus === 'pending' && (
                      <button
                        type="button"
                        onClick={() => onReopenElicitation(msg.elicitation!)}
                        className="px-2.5 py-1 rounded bg-amber-50 dark:bg-amber-950/60 hover:bg-amber-100 dark:hover:bg-amber-900/60 border border-amber-300 dark:border-amber-600/60 text-[11px] font-medium text-amber-800 dark:text-amber-300 shrink-0 cursor-pointer"
                      >
                        Open Popup
                      </button>
                    )}
                  </div>
                )}
              </div>
            </div>
          );
        })}

        {loading && (
          <div className="flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400 px-1 py-1">
            <Loader2 className="w-3.5 h-3.5 animate-spin text-violet-600 dark:text-violet-400" aria-hidden="true" />
            <span>Querying Kubernetes MCP server...</span>
          </div>
        )}
      </div>

      {/* Quick MCP Action Prompts */}
      <div className="shrink-0 px-3 pt-2 pb-1.5 border-t border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-[#0F1624] flex flex-wrap gap-1.5">
        {quickPrompts.map((item, idx) => {
          const btnTone =
            idx === 0
              ? 'border-emerald-200 dark:border-emerald-800/70 bg-emerald-50/70 dark:bg-emerald-950/30 hover:bg-emerald-100 dark:hover:bg-emerald-900/50 text-emerald-800 dark:text-emerald-300'
              : idx === 1
              ? 'border-blue-200 dark:border-blue-800/70 bg-blue-50/70 dark:bg-blue-950/30 hover:bg-blue-100 dark:hover:bg-blue-900/50 text-blue-800 dark:text-blue-300'
              : 'border-amber-200 dark:border-amber-800/70 bg-amber-50/70 dark:bg-amber-950/30 hover:bg-amber-100 dark:hover:bg-amber-900/50 text-amber-800 dark:text-amber-300';
          return (
            <button
              key={item.label}
              type="button"
              disabled={loading}
              onClick={() => onSendMessage(item.prompt)}
              className={`px-2.5 py-1 rounded border text-[11px] font-medium transition-colors cursor-pointer disabled:opacity-50 ${btnTone}`}
            >
              {item.label}
            </button>
          );
        })}
      </div>

      {/* Composer */}
      <form
        onSubmit={handleSubmit}
        className="shrink-0 p-3 border-t border-slate-200 dark:border-slate-800 bg-white dark:bg-[#121A2B] flex items-end gap-2"
      >
        <textarea
          rows={2}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              handleSubmit(e);
            }
          }}
          placeholder={`Ask MCP about ${clusterId} / ${namespace}...`}
          className="flex-1 resize-none bg-slate-50 dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-md px-3 py-2 text-xs text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:outline-none focus-visible:ring-2 focus-visible:ring-violet-600"
        />
        <button
          type="submit"
          disabled={loading || !input.trim()}
          aria-label="Send message to MCP server"
          className="h-9 px-3.5 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 hover:from-violet-700 hover:to-indigo-700 disabled:from-slate-200 disabled:to-slate-200 dark:disabled:from-slate-800 dark:disabled:to-slate-800 disabled:text-slate-400 dark:disabled:text-slate-500 text-xs font-semibold text-white inline-flex items-center gap-1.5 transition-all cursor-pointer shrink-0"
        >
          <Send className="w-3.5 h-3.5" aria-hidden="true" />
          Send
        </button>
      </form>
    </aside>
  );
}
