import { Activity, Eye, EyeOff, Focus, Layers, ScanSearch } from 'lucide-react';

const STATUS_BADGE = {
  passed: 'bg-emerald-100 text-emerald-800',
  repaired: 'bg-amber-100 text-amber-800',
  skipped: 'bg-slate-100 text-slate-600',
  failed: 'bg-rose-100 text-rose-800',
};

/**
 * Day 14–15 Pipeline Inspector:
 * Live Stage 2 Page Block Registry + Gate 1/2 diagnostics + persistent canvas overlay toggle
 * + live Stage 1–4 execution trace telemetry from GET /api/sessions/{id}/trace.
 */
export default function PipelineInspector({
  page = null,
  trace = null,
  overlayPinned = false,
  onToggleOverlay,
  onInspectBlock,
}) {
  const blocks = page?.blocks || [];
  const inkPct = Math.round((page?.ink_coverage || 0) * 100);
  const hiResCount = blocks.filter((b) => b?.needs_hires_read || b?.exact_content).length;
  const inkPass = inkPct >= 85;
  const events = trace?.events || [];

  return (
    <div className="space-y-3">
      <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 space-y-3">
        <div className="flex items-start justify-between gap-2">
          <div>
            <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Stage 2 Page Block Registry
            </p>
            <p className="text-[11px] text-slate-500 mt-0.5">
              {page ? `Page ${page.page_number} · ${page.width}×${page.height}px` : 'No page active'}
            </p>
          </div>
          {page && (
            <span
              className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                inkPass ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'
              }`}
            >
              Ink {inkPct}%
            </span>
          )}
        </div>

        {/* Persistent Overlay Toggle */}
        <button
          type="button"
          aria-pressed={overlayPinned}
          disabled={!page}
          onClick={() => onToggleOverlay?.()}
          className={`w-full inline-flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs font-medium transition-colors cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed ${
            overlayPinned
              ? 'border-indigo-300 bg-indigo-50 text-indigo-800'
              : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-100'
          }`}
        >
          <span className="inline-flex items-center gap-2">
            {overlayPinned ? (
              <Eye className="h-3.5 w-3.5 text-indigo-600" />
            ) : (
              <EyeOff className="h-3.5 w-3.5 text-slate-500" />
            )}
            <span>Pin Block Overlay on All Tabs</span>
          </span>
          <span className="text-[10px] font-semibold uppercase tracking-wide">
            {overlayPinned ? 'On' : 'Tab only'}
          </span>
        </button>

        {/* Gate 1 / 2 / 2.5 Summary Strip */}
        {page && (
          <div className="grid grid-cols-3 gap-1.5 text-center">
            <div className="rounded-lg border border-slate-200 bg-white px-2 py-1.5">
              <div className="text-[10px] font-medium text-slate-500 flex items-center justify-center gap-1">
                <Layers className="h-2.5 w-2.5" />
                <span>Blocks</span>
              </div>
              <div className="text-xs font-bold text-slate-900 tabular-nums">{blocks.length}</div>
            </div>
            <div className="rounded-lg border border-slate-200 bg-white px-2 py-1.5">
              <div className="text-[10px] font-medium text-slate-500 flex items-center justify-center gap-1">
                <ScanSearch className="h-2.5 w-2.5" />
                <span>Hi-Res</span>
              </div>
              <div className="text-xs font-bold text-slate-900 tabular-nums">{hiResCount}</div>
            </div>
            <div className="rounded-lg border border-slate-200 bg-white px-2 py-1.5">
              <div className="text-[10px] font-medium text-slate-500">Sharpness</div>
              <div
                className={`text-xs font-bold tabular-nums ${
                  page.is_blurry ? 'text-amber-700' : 'text-emerald-700'
                }`}
              >
                {page.sharpness_score ?? '—'}
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Live Execution Trace */}
      {events.length > 0 && (
        <div className="rounded-xl border border-slate-200 bg-white p-3 space-y-2">
          <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
            <Activity className="h-3 w-3 text-indigo-600" />
            <span>Pipeline Execution Trace</span>
          </div>
          <ul className="space-y-1.5">
            {events.map((evt, idx) => (
              <li
                key={`${evt.stage}-${idx}`}
                className="flex items-center justify-between gap-2 rounded-lg bg-slate-50 px-2.5 py-1.5 text-[11px]"
              >
                <div className="flex items-center gap-2 min-w-0">
                  <span
                    className={`rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${
                      STATUS_BADGE[evt.status] || STATUS_BADGE.skipped
                    }`}
                  >
                    {evt.status}
                  </span>
                  <span className="font-mono font-medium text-slate-800 truncate">{evt.stage}</span>
                </div>
                <div className="shrink-0 text-[10px] text-slate-500 tabular-nums">
                  {Math.round(evt.duration_ms || 0)}ms
                  {(evt.tokens?.total_tokens || 0) > 0 && ` · ${evt.tokens.total_tokens} tok`}
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Block List */}
      {blocks.length > 0 ? (
        <ul className="space-y-2">
          {blocks.map((block) => (
            <li
              key={block.block_id}
              className="rounded-lg border border-slate-200 bg-white p-2.5 text-xs space-y-1.5 hover:border-indigo-200 transition-colors"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono font-semibold text-indigo-700">{block.block_id}</span>
                <div className="flex items-center gap-1">
                  <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                    {block.type} · {block.spatial_anchor}
                  </span>
                  {onInspectBlock && (
                    <button
                      type="button"
                      onClick={() => onInspectBlock(block)}
                      title={`Focus ${block.block_id} on canvas`}
                      aria-label={`Focus ${block.block_id} on canvas`}
                      className="rounded p-0.5 text-slate-400 hover:bg-indigo-50 hover:text-indigo-700 cursor-pointer"
                    >
                      <Focus className="h-3 w-3" />
                    </button>
                  )}
                </div>
              </div>
              <p className="text-slate-700 line-clamp-2">{block.brief_content}</p>
              <div className="flex items-center justify-between gap-2 text-[10px] text-slate-400 font-mono">
                <span>[{block.box.join(', ')}]</span>
                {block.exact_content && (
                  <span className="font-sans font-semibold text-emerald-700">Stage 2.5 ✓</span>
                )}
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4">
          <p className="text-xs text-slate-500">
            No page blocks loaded yet. Detected regions (
            <code className="font-mono text-slate-700">P1_B1</code>, types, ink coverage %) appear
            here for live pipeline inspection.
          </p>
        </div>
      )}
    </div>
  );
}
