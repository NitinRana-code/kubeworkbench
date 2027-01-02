import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, Search, X } from 'lucide-react';

export interface SearchableSelectOption {
  value: string;
  label: string;
  badge?: string;
  sublabel?: string;
  empty?: boolean;
}

interface SearchableSelectProps {
  id?: string;
  ariaLabel: string;
  value: string;
  displayLabel?: string;
  options: SearchableSelectOption[];
  placeholder?: string;
  accent?: 'blue' | 'indigo' | 'emerald';
  initialLimit?: number;
  allowHideEmpty?: boolean;
  emptyText?: string;
  footerActionLabel?: string;
  onFooterAction?: () => void;
  onChange: (value: string) => void;
  compact?: boolean;
  dropdownAlign?: 'left' | 'right';
  dropdownWidthClass?: string;
}

export function SearchableSelect({
  id,
  ariaLabel,
  value,
  displayLabel,
  options,
  placeholder = 'Filter...',
  accent = 'indigo',
  initialLimit = 60,
  allowHideEmpty = false,
  emptyText = 'No matches found.',
  footerActionLabel,
  onFooterAction,
  onChange,
  compact = false,
  dropdownAlign = 'left',
  dropdownWidthClass,
}: SearchableSelectProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [hideEmpty, setHideEmpty] = useState(false);
  const [visibleLimit, setVisibleLimit] = useState(initialLimit);
  const [highlightedIdx, setHighlightedIdx] = useState(0);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  const emptyCount = useMemo(
    () => (allowHideEmpty ? options.reduce((acc, o) => acc + (o.empty ? 1 : 0), 0) : 0),
    [allowHideEmpty, options]
  );
  const showHideEmptyToggle = allowHideEmpty && emptyCount > 0 && emptyCount < options.length;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return options.filter((opt) => {
      if (hideEmpty && opt.empty) return false;
      if (!q) return true;
      return (
        opt.label.toLowerCase().includes(q) ||
        opt.value.toLowerCase().includes(q) ||
        (opt.sublabel ? opt.sublabel.toLowerCase().includes(q) : false)
      );
    });
  }, [options, query, hideEmpty]);

  const visibleOptions = useMemo(
    () => filtered.slice(0, visibleLimit),
    [filtered, visibleLimit]
  );

  const selectedOption = useMemo(
    () => options.find((opt) => opt.value === value),
    [options, value]
  );

  useEffect(() => {
    if (!open) return;
    setVisibleLimit(initialLimit);
    setHighlightedIdx(0);
    const raf = window.requestAnimationFrame(() => inputRef.current?.focus());

    const onMouseDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onMouseDown);
    return () => {
      window.cancelAnimationFrame(raf);
      document.removeEventListener('mousedown', onMouseDown);
    };
  }, [open, initialLimit]);

  useEffect(() => {
    setHighlightedIdx(0);
    setVisibleLimit(initialLimit);
  }, [query, hideEmpty, initialLimit]);

  const commit = (val: string) => {
    onChange(val);
    setOpen(false);
    setQuery('');
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      setOpen(false);
      return;
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setHighlightedIdx((idx) => Math.min(visibleOptions.length - 1, idx + 1));
      return;
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault();
      setHighlightedIdx((idx) => Math.max(0, idx - 1));
      return;
    }
    if (e.key === 'Enter' && visibleOptions[highlightedIdx]) {
      e.preventDefault();
      commit(visibleOptions[highlightedIdx].value);
    }
  };

  useEffect(() => {
    if (!open || !listRef.current) return;
    const el = listRef.current.querySelector<HTMLElement>(`[data-opt-idx="${highlightedIdx}"]`);
    el?.scrollIntoView({ block: 'nearest' });
  }, [highlightedIdx, open]);

  const borderCls =
    accent === 'blue'
      ? 'border-blue-200/90 dark:border-slate-700 hover:border-blue-400 dark:hover:border-blue-500 focus-visible:ring-blue-600'
      : accent === 'emerald'
      ? 'border-slate-300 dark:border-slate-700 hover:border-emerald-400 dark:hover:border-emerald-500 focus-visible:ring-emerald-600'
      : 'border-indigo-200/90 dark:border-slate-700 hover:border-indigo-400 dark:hover:border-indigo-500 focus-visible:ring-indigo-600';

  const chevronCls =
    accent === 'blue'
      ? 'text-blue-600 dark:text-blue-400'
      : accent === 'emerald'
      ? 'text-slate-500 dark:text-slate-400'
      : 'text-indigo-600 dark:text-indigo-400';

  const activeItemCls =
    accent === 'blue'
      ? 'bg-blue-50 dark:bg-blue-950/60 text-blue-900 dark:text-blue-100'
      : accent === 'emerald'
      ? 'bg-emerald-50 dark:bg-emerald-950/60 text-emerald-900 dark:text-emerald-100'
      : 'bg-indigo-50 dark:bg-indigo-950/60 text-indigo-900 dark:text-indigo-100';

  const triggerText = displayLabel ?? selectedOption?.label ?? value ?? 'Select...';
  const remaining = Math.max(0, filtered.length - visibleOptions.length);

  return (
    <div ref={containerRef} className="relative w-full">
      <button
        id={id}
        type="button"
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className={`w-full flex items-center justify-between gap-2 bg-white dark:bg-[#0A0F1A] border rounded-md text-left font-mono text-xs text-slate-900 dark:text-slate-100 focus:outline-none focus-visible:ring-2 cursor-pointer transition-colors ${
          compact ? 'px-2.5 py-1 max-w-[240px]' : 'px-3 py-2 shadow-2xs'
        } ${borderCls}`}
      >
        <span className="truncate">{triggerText}</span>
        <ChevronDown
          className={`w-3.5 h-3.5 shrink-0 transition-transform ${open ? 'rotate-180' : ''} ${chevronCls}`}
          aria-hidden="true"
        />
      </button>

      {open && (
        <div
          role="listbox"
          aria-label={ariaLabel}
          onKeyDown={handleKeyDown}
          className={`absolute z-50 mt-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-[#0F1624] shadow-xl overflow-hidden ${
            dropdownAlign === 'right' ? 'right-0' : 'left-0'
          } ${dropdownWidthClass ?? 'w-full min-w-[220px]'}`}
        >
          <div className="p-2 border-b border-slate-200 dark:border-slate-800 space-y-1.5 bg-slate-50/70 dark:bg-[#11192B]">
            <div className="relative">
              <Search
                className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none"
                aria-hidden="true"
              />
              <input
                ref={inputRef}
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={placeholder}
                className="w-full bg-white dark:bg-[#0A0F1A] border border-slate-300 dark:border-slate-700 rounded-md pl-7 pr-7 py-1.5 text-xs font-mono text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:outline-none focus-visible:ring-1 focus-visible:ring-blue-600"
              />
              {query && (
                <button
                  type="button"
                  onClick={() => setQuery('')}
                  aria-label="Clear filter"
                  className="absolute right-1.5 top-1/2 -translate-y-1/2 p-0.5 rounded text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 cursor-pointer"
                >
                  <X className="w-3 h-3" />
                </button>
              )}
            </div>

            <div className="flex items-center justify-between gap-2 text-[11px] text-slate-500 dark:text-slate-400 px-0.5 tabular-nums">
              <span>
                {filtered.length === options.length
                  ? `${options.length} total`
                  : `${filtered.length} of ${options.length}`}
              </span>
              {showHideEmptyToggle && (
                <label className="inline-flex items-center gap-1 cursor-pointer select-none hover:text-slate-800 dark:hover:text-slate-200">
                  <input
                    type="checkbox"
                    checked={hideEmpty}
                    onChange={(e) => setHideEmpty(e.target.checked)}
                    className="rounded border-slate-300 dark:border-slate-600 text-indigo-600 focus:ring-indigo-500"
                  />
                  <span>Active only</span>
                </label>
              )}
            </div>
          </div>

          <div ref={listRef} className="max-h-60 overflow-y-auto p-1">
            {visibleOptions.length === 0 ? (
              <div className="px-3 py-4 text-center text-xs text-slate-500 dark:text-slate-400">
                {emptyText}
              </div>
            ) : (
              visibleOptions.map((opt, idx) => {
                const isSelected = opt.value === value;
                const isHighlighted = idx === highlightedIdx;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    role="option"
                    aria-selected={isSelected}
                    data-opt-idx={idx}
                    onMouseEnter={() => setHighlightedIdx(idx)}
                    onClick={() => commit(opt.value)}
                    className={`w-full flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-md text-left text-xs transition-colors cursor-pointer ${
                      isSelected
                        ? activeItemCls
                        : isHighlighted
                        ? 'bg-slate-100 dark:bg-slate-800/80 text-slate-900 dark:text-slate-100'
                        : 'text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800/60'
                    }`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className={`font-mono truncate ${opt.empty ? 'opacity-70' : 'font-medium'}`}>
                        {opt.label}
                      </div>
                      {opt.sublabel && (
                        <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate">
                          {opt.sublabel}
                        </div>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      {opt.badge && (
                        <span className="text-[11px] font-mono tabular-nums text-slate-500 dark:text-slate-400">
                          {opt.badge}
                        </span>
                      )}
                      {isSelected && <Check className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />}
                    </div>
                  </button>
                );
              })
            )}

            {remaining > 0 && (
              <button
                type="button"
                onClick={() => setVisibleLimit((prev) => prev + 100)}
                className="w-full mt-1 py-1.5 rounded-md text-[11px] font-medium text-blue-700 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-950/50 cursor-pointer"
              >
                Show {Math.min(100, remaining)} more ({remaining} remaining)
              </button>
            )}
          </div>

          {footerActionLabel && onFooterAction && (
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                onFooterAction();
              }}
              className="w-full px-3 py-2 border-t border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-[#11192B] text-[11px] font-medium text-indigo-700 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-slate-800 text-center cursor-pointer"
            >
              {footerActionLabel}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
