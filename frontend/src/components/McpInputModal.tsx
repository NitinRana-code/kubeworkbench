import { useEffect, useState } from 'react';
import { AlertTriangle, CheckCircle2, Info, ShieldAlert, X } from 'lucide-react';
import type { McpElicitationRequest } from '../types/k8s';

interface McpInputModalProps {
  request: McpElicitationRequest | null;
  submitting: boolean;
  onSubmit: (requestId: string, values: Record<string, unknown>) => void;
  onCancel: (requestId: string) => void;
  onMinimize: () => void;
}

export function McpInputModal({
  request,
  submitting,
  onSubmit,
  onCancel,
  onMinimize,
}: McpInputModalProps) {
  const [values, setValues] = useState<Record<string, unknown>>({});

  useEffect(() => {
    if (!request) return;
    const initial: Record<string, unknown> = {};
    for (const field of request.fields) {
      if (field.defaultValue !== undefined) {
        initial[field.key] = field.defaultValue;
      } else if (field.type === 'boolean') {
        initial[field.key] = false;
      } else if (field.type === 'number') {
        initial[field.key] = 1;
      } else if (field.type === 'select' && field.options && field.options.length > 0) {
        initial[field.key] = field.options[0].value;
      } else {
        initial[field.key] = '';
      }
    }
    setValues(initial);
  }, [request]);

  useEffect(() => {
    if (!request) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !submitting) {
        onMinimize();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [request, submitting, onMinimize]);

  if (!request) return null;

  const riskConfig =
    request.riskLevel === 'destructive'
      ? {
          icon: <ShieldAlert className="w-5 h-5 text-rose-600 dark:text-rose-400 shrink-0" aria-hidden="true" />,
          label: 'Destructive Action',
          badgeClass: 'text-rose-700 dark:text-rose-400',
          borderClass: 'border-rose-300 dark:border-rose-500/50',
          submitClass: 'bg-rose-600 hover:bg-rose-700',
        }
      : request.riskLevel === 'caution'
      ? {
          icon: <AlertTriangle className="w-5 h-5 text-amber-600 dark:text-amber-400 shrink-0" aria-hidden="true" />,
          label: 'Operator Confirmation',
          badgeClass: 'text-amber-700 dark:text-amber-400',
          borderClass: 'border-amber-300 dark:border-amber-500/50',
          submitClass: 'bg-indigo-600 hover:bg-indigo-700',
        }
      : {
          icon: <Info className="w-5 h-5 text-blue-600 dark:text-blue-400 shrink-0" aria-hidden="true" />,
          label: 'Input Requested',
          badgeClass: 'text-blue-700 dark:text-blue-400',
          borderClass: 'border-blue-300 dark:border-blue-500/50',
          submitClass: 'bg-blue-600 hover:bg-blue-700',
        };

  const handleFormSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    onSubmit(request.requestId, values);
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/45 dark:bg-black/75 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="mcp-input-dialog-title"
    >
      <div
        className={`w-full max-w-lg rounded-xl border ${riskConfig.borderClass} bg-white dark:bg-[#0F1624] shadow-2xl overflow-hidden`}
      >
        {/* Header */}
        <div className="px-5 py-4 border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-[#121A2B] flex items-start justify-between gap-4">
          <div className="flex items-start gap-3 min-w-0">
            <div className="mt-0.5">{riskConfig.icon}</div>
            <div className="min-w-0">
              <div className="flex items-center gap-2 text-xs">
                <span className={`font-semibold ${riskConfig.badgeClass}`}>
                  {riskConfig.label}
                </span>
                <span className="text-slate-300 dark:text-slate-600" aria-hidden="true">
                  ·
                </span>
                <span className="font-mono text-slate-500 dark:text-slate-400">
                  {request.serverName}
                </span>
              </div>
              <h2
                id="mcp-input-dialog-title"
                className="font-display text-base font-semibold text-slate-900 dark:text-slate-100 mt-1"
              >
                {request.title}
              </h2>
            </div>
          </div>

          <button
            type="button"
            disabled={submitting}
            onClick={onMinimize}
            title="Minimize popup (remains pending in chat)"
            aria-label="Minimize popup"
            className="p-1.5 rounded-md text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-200/70 dark:hover:bg-slate-800 transition-colors cursor-pointer disabled:opacity-50"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <form onSubmit={handleFormSubmit} className="p-5 space-y-4">
          <p className="text-sm text-slate-700 dark:text-slate-300 leading-relaxed">
            {request.description}
          </p>

          {/* Unboxed Context Metadata */}
          <div className="px-3 py-2 rounded-lg bg-slate-50 dark:bg-[#0A0F1A] border border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-2 text-xs text-slate-600 dark:text-slate-400">
            <span>
              Cluster:{' '}
              <strong className="font-mono text-slate-900 dark:text-slate-100">
                {request.clusterId}
              </strong>
            </span>
            <span aria-hidden="true">·</span>
            <span>
              Namespace:{' '}
              <strong className="font-mono text-slate-900 dark:text-slate-100">
                {request.namespace}
              </strong>
            </span>
            {request.targetResource && (
              <>
                <span aria-hidden="true">·</span>
                <span>
                  Target:{' '}
                  <strong className="font-mono text-slate-900 dark:text-slate-100">
                    {request.targetResource}
                  </strong>
                </span>
              </>
            )}
          </div>

          {/* Dynamic Fields */}
          <div className="space-y-3.5">
            {request.fields.map((field) => {
              const val = values[field.key];
              const fieldId = `mcp-field-${field.key}`;

              if (field.type === 'boolean') {
                return (
                  <label
                    key={field.key}
                    htmlFor={fieldId}
                    className="flex items-start gap-3 p-3 rounded-lg bg-slate-50 dark:bg-[#0A0F1A] border border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700 cursor-pointer"
                  >
                    <input
                      id={fieldId}
                      type="checkbox"
                      checked={Boolean(val)}
                      onChange={(e) =>
                        setValues((prev) => ({ ...prev, [field.key]: e.target.checked }))
                      }
                      className="mt-0.5 h-4 w-4 rounded border-slate-300 dark:border-slate-600 bg-white dark:bg-slate-900 text-blue-600 focus:ring-blue-600"
                    />
                    <div className="text-xs">
                      <div className="font-medium text-slate-900 dark:text-slate-100">
                        {field.label}
                        {field.required && (
                          <span className="text-rose-600 dark:text-rose-400 ml-1">*</span>
                        )}
                      </div>
                      {field.helpText && (
                        <div className="text-slate-500 dark:text-slate-400 mt-0.5">
                          {field.helpText}
                        </div>
                      )}
                    </div>
                  </label>
                );
              }

              return (
                <div key={field.key} className="space-y-1.5">
                  <label
                    htmlFor={fieldId}
                    className="block text-xs font-medium text-slate-700 dark:text-slate-300"
                  >
                    {field.label}
                    {field.required && (
                      <span className="text-rose-600 dark:text-rose-400 ml-1">*</span>
                    )}
                  </label>

                  {field.type === 'select' ? (
                    <select
                      id={fieldId}
                      required={field.required}
                      value={String(val ?? '')}
                      onChange={(e) =>
                        setValues((prev) => ({ ...prev, [field.key]: e.target.value }))
                      }
                      className="w-full bg-slate-50 dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-xs font-mono text-slate-900 dark:text-slate-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                    >
                      {(field.options ?? []).map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  ) : field.type === 'textarea' ? (
                    <textarea
                      id={fieldId}
                      required={field.required}
                      rows={3}
                      value={String(val ?? '')}
                      placeholder={field.placeholder}
                      onChange={(e) =>
                        setValues((prev) => ({ ...prev, [field.key]: e.target.value }))
                      }
                      className="w-full bg-slate-50 dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-xs font-mono text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                    />
                  ) : field.type === 'number' ? (
                    <input
                      id={fieldId}
                      type="number"
                      required={field.required}
                      min={0}
                      max={20}
                      value={val === undefined ? '' : Number(val)}
                      placeholder={field.placeholder}
                      onChange={(e) =>
                        setValues((prev) => ({
                          ...prev,
                          [field.key]: e.target.value === '' ? '' : Number(e.target.value),
                        }))
                      }
                      className="w-full bg-slate-50 dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-xs font-mono text-slate-900 dark:text-slate-100 tabular-nums focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                    />
                  ) : (
                    <input
                      id={fieldId}
                      type="text"
                      required={field.required}
                      value={String(val ?? '')}
                      placeholder={field.placeholder}
                      onChange={(e) =>
                        setValues((prev) => ({ ...prev, [field.key]: e.target.value }))
                      }
                      className="w-full bg-slate-50 dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2 text-xs font-mono text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                    />
                  )}

                  {field.helpText && (
                    <p className="text-[11px] text-slate-500 dark:text-slate-400">
                      {field.helpText}
                    </p>
                  )}
                </div>
              );
            })}
          </div>

          {/* Footer Actions */}
          <div className="pt-3 flex items-center justify-end gap-2.5 border-t border-slate-200 dark:border-slate-800">
            <button
              type="button"
              disabled={submitting}
              onClick={() => onCancel(request.requestId)}
              className="px-4 py-2 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-transparent hover:bg-slate-50 dark:hover:bg-slate-800 text-xs font-medium text-slate-700 dark:text-slate-300 transition-colors cursor-pointer disabled:opacity-50"
            >
              Cancel Action
            </button>
            <button
              type="submit"
              disabled={submitting}
              className={`inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold text-white transition-colors cursor-pointer disabled:opacity-50 ${riskConfig.submitClass}`}
            >
              <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
              {submitting ? 'Executing...' : 'Submit to MCP'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
