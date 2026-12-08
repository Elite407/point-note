import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  Bug,
  Compass,
  Crosshair,
  Focus,
  Footprints,
  Maximize2,
  MessageCircleQuestion,
  Plus,
  RotateCcw,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import {
  ensureAuthSession,
  fetchQuota,
  getSession,
  getSessionByokHint,
  getSessionByokKey,
  listSessions,
} from './api/client.js';
import PageStrip from './components/PageStrip.jsx';
import QuotaAndKeyModal from './components/QuotaAndKeyModal.jsx';
import TopBar from './components/TopBar.jsx';

const SIDEBAR_TABS = [
  { id: 'walkthrough', label: 'Walkthrough', icon: Footprints },
  { id: 'ask', label: 'Circle & Ask', icon: MessageCircleQuestion },
  { id: 'debug', label: 'Pipeline Debug', icon: Bug },
];

const MIN_ZOOM_PCT = 50;
const MAX_ZOOM_PCT = 300;

export default function App() {
  const [sessions, setSessions] = useState([]);
  const [activeSession, setActiveSession] = useState(null);
  const [activePageNumber, setActivePageNumber] = useState(1);
  const [sidebarTab, setSidebarTab] = useState('walkthrough');

  const [quota, setQuota] = useState(null);
  const [quotaLoading, setQuotaLoading] = useState(true);
  const [workspaceError, setWorkspaceError] = useState('');
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const [showNewNotesBanner, setShowNewNotesBanner] = useState(false);

  // Canvas toolbar state stubs (wired fully on Days 10-13)
  const [zoomPct, setZoomPct] = useState(100);
  const [autoZoom, setAutoZoom] = useState(true);
  const [circleMode, setCircleMode] = useState(false);

  const loadAbortRef = useRef(null);
  const selectAbortRef = useRef(null);

  const loadWorkspaceData = useCallback(async (sessionId = null) => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    setQuotaLoading(true);
    try {
      await ensureAuthSession({ signal: controller.signal });
      const [quotaRes, sessionsRes] = await Promise.allSettled([
        fetchQuota(sessionId, { signal: controller.signal }),
        listSessions({ signal: controller.signal }),
      ]);
      if (controller.signal.aborted) return;

      if (quotaRes.status === 'fulfilled') {
        setQuota(quotaRes.value);
      } else {
        setQuota(null);
      }

      if (sessionsRes.status === 'fulfilled') {
        setSessions(sessionsRes.value);
      }
    } catch (err) {
      if (err?.name !== 'AbortError') {
        setQuota(null);
      }
    } finally {
      if (!controller.signal.aborted) {
        setQuotaLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    loadWorkspaceData(null);
    return () => {
      loadAbortRef.current?.abort();
      selectAbortRef.current?.abort();
    };
  }, [loadWorkspaceData]);

  async function handleSelectSession(sessionId) {
    if (!sessionId) return;
    selectAbortRef.current?.abort();
    const controller = new AbortController();
    selectAbortRef.current = controller;

    setWorkspaceError('');
    try {
      const loaded = await getSession(sessionId, { signal: controller.signal });
      if (controller.signal.aborted) return;
      setActiveSession(loaded);
      setActivePageNumber(loaded.pages?.[0]?.page_number || 1);
      setShowNewNotesBanner(false);
      await loadWorkspaceData(sessionId);
    } catch (err) {
      if (err?.name !== 'AbortError') {
        setWorkspaceError(err?.message || 'Unable to load the selected study session.');
      }
    }
  }

  function handleNewNotesClick() {
    selectAbortRef.current?.abort();
    setActiveSession(null);
    setActivePageNumber(1);
    setShowNewNotesBanner(true);
    setWorkspaceError('');
    void loadWorkspaceData(null);
  }

  const activePage =
    activeSession?.pages?.find((p) => p.page_number === activePageNumber) ||
    activeSession?.pages?.[0] ||
    null;

  return (
    <div className="h-screen flex flex-col bg-slate-50 text-slate-900 overflow-hidden">
      <TopBar
        sessions={sessions}
        activeSession={activeSession}
        onSelectSession={handleSelectSession}
        quota={quota}
        quotaLoading={quotaLoading}
        hasLocalByok={Boolean(getSessionByokKey())}
        localByokHint={getSessionByokHint()}
        onOpenSettings={() => setIsSettingsOpen(true)}
        onNewNotes={handleNewNotesClick}
      />

      {workspaceError && (
        <div
          role="alert"
          className="shrink-0 bg-rose-50 border-b border-rose-200 px-4 py-2 text-xs text-rose-800 flex items-center justify-between gap-3"
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="h-3.5 w-3.5 shrink-0" />
            <span>{workspaceError}</span>
          </div>
          <button
            type="button"
            aria-label="Dismiss error"
            onClick={() => setWorkspaceError('')}
            className="rounded p-0.5 hover:bg-rose-100 cursor-pointer"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      <div className="flex-1 min-h-0 flex flex-col lg:flex-row">
        {/* Main 68%: NoteCanvas + toolbar + PageStrip */}
        <main className="flex-1 lg:w-[68%] min-w-0 min-h-0 flex flex-col bg-slate-100/80">
          <div className="h-11 shrink-0 border-b border-slate-200 bg-white/90 px-4 flex items-center justify-between gap-3">
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                aria-label="Zoom out"
                disabled={zoomPct <= MIN_ZOOM_PCT}
                onClick={() => setZoomPct((z) => Math.max(MIN_ZOOM_PCT, z - 15))}
                title="Zoom out"
                className="rounded-md p-1.5 text-slate-600 hover:bg-slate-100 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
              >
                <ZoomOut className="h-4 w-4" />
              </button>
              <span className="w-12 text-center text-xs font-semibold text-slate-700 tabular-nums">
                {zoomPct}%
              </span>
              <button
                type="button"
                aria-label="Zoom in"
                disabled={zoomPct >= MAX_ZOOM_PCT}
                onClick={() => setZoomPct((z) => Math.min(MAX_ZOOM_PCT, z + 15))}
                title="Zoom in"
                className="rounded-md p-1.5 text-slate-600 hover:bg-slate-100 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
              >
                <ZoomIn className="h-4 w-4" />
              </button>
              <button
                type="button"
                onClick={() => setZoomPct(100)}
                className="ml-1 inline-flex items-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 cursor-pointer"
              >
                <RotateCcw className="h-3 w-3" />
                <span>Reset View</span>
              </button>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                aria-pressed={autoZoom}
                onClick={() => setAutoZoom((v) => !v)}
                className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer ${
                  autoZoom
                    ? 'border-indigo-200 bg-indigo-50 text-indigo-700'
                    : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                }`}
              >
                {autoZoom ? <Focus className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
                <span>{autoZoom ? 'Auto-Zoom: On' : 'Full Page'}</span>
              </button>

              <button
                type="button"
                aria-pressed={circleMode}
                onClick={() => {
                  setCircleMode((v) => !v);
                  setSidebarTab('ask');
                }}
                className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer ${
                  circleMode
                    ? 'border-amber-300 bg-amber-50 text-amber-800'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                <Crosshair className="h-3.5 w-3.5" />
                <span>Circle a Spot</span>
              </button>
            </div>
          </div>

          <div className="flex-1 min-h-0 p-4 overflow-auto grid place-items-center">
            {activePage ? (
              <div className="m-auto rounded-xl border border-slate-200 bg-white shadow-sm p-2">
                {activePage.is_blurry && (
                  <div className="mb-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-xs text-amber-800 flex items-center gap-2">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                    <span>
                      Stage 1 flagged low sharpness ({activePage.sharpness_score}). Retake or
                      continue with grounded inspection.
                    </span>
                  </div>
                )}
                <div className="overflow-auto max-w-full">
                  <img
                    src={activePage.display_url}
                    alt={`Note page ${activePage.page_number}`}
                    style={{ height: `${Math.round((68 * zoomPct) / 100)}vh`, width: 'auto' }}
                    className="max-w-none object-contain rounded-lg transition-[height] duration-200"
                  />
                </div>
              </div>
            ) : (
              <div className="w-full max-w-xl rounded-2xl border-2 border-dashed border-slate-300 bg-white/90 p-8 text-center shadow-xs space-y-4">
                <div className="mx-auto h-12 w-12 rounded-2xl bg-indigo-50 text-indigo-600 flex items-center justify-center">
                  <Compass className="h-6 w-6" />
                </div>
                <div className="space-y-1.5">
                  <h1 className="text-base font-semibold text-slate-900">
                    Spatial Study Canvas Ready
                  </h1>
                  <p className="text-sm text-slate-500 max-w-md mx-auto">
                    {showNewNotesBanner
                      ? 'UploadDropzone arrives on Day 9 — connect handwritten photos, lecture PDFs, or PPTX slides to inspect grounded spots.'
                      : 'Select a saved session from the top bar or start new notes to view dual-layer spotlights and Circle & Ask highlights.'}
                  </p>
                </div>
                <div className="flex flex-wrap items-center justify-center gap-2 text-xs text-slate-500">
                  <span className="rounded-full bg-slate-100 px-3 py-1">68% NoteCanvas</span>
                  <span className="rounded-full bg-slate-100 px-3 py-1">32% Tutor Sidebar</span>
                  <span className="rounded-full bg-slate-100 px-3 py-1">BYOK &amp; Credit Guard</span>
                </div>
                <div>
                  <button
                    type="button"
                    onClick={handleNewNotesClick}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 cursor-pointer"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    <span>New Notes</span>
                  </button>
                </div>
              </div>
            )}
          </div>

          <PageStrip
            pages={activeSession?.pages || []}
            activePageNumber={activePage?.page_number || 1}
            onSelectPage={setActivePageNumber}
          />
        </main>

        {/* Sidebar 32%: Walkthrough, Circle & Ask, Pipeline Debug */}
        <aside className="lg:w-[32%] lg:min-w-[340px] lg:max-w-[460px] min-h-0 border-t lg:border-t-0 lg:border-l border-slate-200 bg-white flex flex-col">
          <div
            role="tablist"
            aria-label="Tutor sidebar sections"
            className="h-11 shrink-0 border-b border-slate-200 px-2 flex items-center gap-1 bg-slate-50/70"
          >
            {SIDEBAR_TABS.map((tab) => {
              const Icon = tab.icon;
              const active = sidebarTab === tab.id;
              return (
                <button
                  key={tab.id}
                  id={`tab-${tab.id}`}
                  role="tab"
                  type="button"
                  aria-selected={active}
                  aria-controls={`panel-${tab.id}`}
                  onClick={() => setSidebarTab(tab.id)}
                  className={`flex-1 inline-flex items-center justify-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors cursor-pointer ${
                    active
                      ? 'bg-white text-indigo-700 shadow-xs border border-slate-200/80'
                      : 'text-slate-600 hover:text-slate-900 hover:bg-white/60'
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </div>

          <div
            id={`panel-${sidebarTab}`}
            role="tabpanel"
            aria-labelledby={`tab-${sidebarTab}`}
            className="flex-1 min-h-0 overflow-y-auto p-4"
          >
            {sidebarTab === 'walkthrough' && (
              <div className="space-y-3">
                <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-1.5">
                  <p className="text-xs font-semibold uppercase tracking-wide text-indigo-600">
                    Walkthrough Panel
                  </p>
                  <h2 className="text-sm font-semibold text-slate-900">
                    Step-by-Step Grounded Explanations
                  </h2>
                  <p className="text-xs text-slate-600 leading-relaxed">
                    Once notes are uploaded, Teaching Beats from Stage 3 &amp; Stage 4 render here
                    with Friend / Prof / Exam Cram tones, KaTeX math, and auto page-flipping.
                  </p>
                </div>
              </div>
            )}

            {sidebarTab === 'ask' && (
              <div className="space-y-3">
                <div className="rounded-xl border border-slate-200 bg-amber-50/50 p-4 space-y-1.5">
                  <p className="text-xs font-semibold uppercase tracking-wide text-amber-700">
                    Circle &amp; Ask
                  </p>
                  <h2 className="text-sm font-semibold text-slate-900">
                    Targeted High-Res Region Q&amp;A
                  </h2>
                  <p className="text-xs text-slate-600 leading-relaxed">
                    Toggle <span className="font-medium">Circle a Spot</span> in the toolbar to drag
                    around any symbol, equation, or table cell—Stage 5 inspects a +15% high-res crop
                    plus connected DAG dependencies.
                  </p>
                </div>
              </div>
            )}

            {sidebarTab === 'debug' && (
              <div className="space-y-3">
                <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-2">
                  <div className="flex items-center justify-between">
                    <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                      Stage 2 Page Block Registry
                    </p>
                    {activePage && (
                      <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-semibold text-emerald-800">
                        Ink {Math.round((activePage.ink_coverage || 0) * 100)}%
                      </span>
                    )}
                  </div>
                  {activePage?.blocks?.length ? (
                    <ul className="space-y-2">
                      {activePage.blocks.map((block) => (
                        <li
                          key={block.block_id}
                          className="rounded-lg border border-slate-200 bg-white p-2.5 text-xs space-y-1"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-mono font-semibold text-indigo-700">
                              {block.block_id}
                            </span>
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                              {block.type} · {block.spatial_anchor}
                            </span>
                          </div>
                          <p className="text-slate-700 line-clamp-2">{block.brief_content}</p>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="text-xs text-slate-500">
                      No page blocks loaded yet. Detected regions (`P1_B1`, types, ink coverage %)
                      appear here for live pipeline inspection.
                    </p>
                  )}
                </div>
              </div>
            )}
          </div>
        </aside>
      </div>

      <QuotaAndKeyModal
        isOpen={isSettingsOpen}
        onClose={() => setIsSettingsOpen(false)}
        quota={quota}
        onQuotaUpdated={() => loadWorkspaceData(activeSession?.session_id || null)}
      />
    </div>
  );
}
