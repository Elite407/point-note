import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { AlertTriangle, ArrowLeft, Crosshair, Move, RotateCcw } from 'lucide-react';
import CircleSelector from './CircleSelector.jsx';
import { SpotlightAnnotations, SpotlightMaskSvg } from './SpotlightOverlay.jsx';
import {
  clientPointToNorm,
  createSelectedRegion,
  findSmallestContainingBlock,
} from '../utils/circle.js';
import {
  computeCenteredView,
  computeFocusTransform,
  resolveSamePageDependencies,
} from '../utils/spotlight.js';

export const MIN_ZOOM_SCALE = 0.5;
export const MAX_ZOOM_SCALE = 3.0;
const ZOOM_BUTTON_FACTOR = 1.15;
const FIT_PADDING_PX = 24;
const MIN_VISIBLE_PX = 72;
const DRAG_CLICK_THRESHOLD_PX = 5;
const MANUAL_TRANSITION_MS = 220;
const AUTO_ZOOM_TRANSITION_MS = 450;
const TRANSITION_EASING = 'cubic-bezier(0.22, 1, 0.36, 1)';

function prefersReducedMotion() {
  return (
    typeof window !== 'undefined' &&
    Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches)
  );
}

function clamp(val, min, max) {
  return Math.min(max, Math.max(min, val));
}

function clampPan(tx, ty, scale, fitSize, viewport) {
  if (!viewport.width || !viewport.height || !fitSize.width || !fitSize.height) {
    return { tx, ty };
  }
  const scaledW = fitSize.width * scale;
  const scaledH = fitSize.height * scale;
  const marginX = Math.min(MIN_VISIBLE_PX, scaledW / 2);
  const marginY = Math.min(MIN_VISIBLE_PX, scaledH / 2);
  return {
    tx: clamp(tx, marginX - scaledW, viewport.width - marginX),
    ty: clamp(ty, marginY - scaledH, viewport.height - marginY),
  };
}

function computeFitSize(natW, natH, vw, vh) {
  if (!natW || !natH || !vw || !vh) {
    return { width: 0, height: 0 };
  }
  const availW = Math.max(40, vw - FIT_PADDING_PX * 2);
  const availH = Math.max(40, vh - FIT_PADDING_PX * 2);
  const ratio = Math.min(availW / natW, availH / natH);
  return {
    width: Math.max(1, natW * ratio),
    height: Math.max(1, natH * ratio),
  };
}

const NoteCanvas = forwardRef(function NoteCanvas(
  {
    page,
    sessionKey = '',
    activeStep = null,
    highlightedRefs = [],
    spotlightEnabled = true,
    quickRecallEnabled = false,
    revealedSpotIndices = [],
    autoZoom = true,
    circleMode = false,
    selectedRegion = null,
    showDebugBlocks = false,
    onRevealSpot,
    onSelectRegion,
    onCancelCircleMode,
    onReturnToStep,
    onZoomChange,
    onResetNeededChange,
    children,
  },
  ref,
) {
  const viewportRef = useRef(null);
  const stageRef = useRef(null);
  const dragStateRef = useRef(null);

  const [viewport, setViewport] = useState({ width: 0, height: 0 });
  const [naturalSize, setNaturalSize] = useState({
    width: page?.width || 1000,
    height: page?.height || 1400,
  });
  const [view, setView] = useState({ scale: 1, tx: 0, ty: 0 });
  const [isDragging, setIsDragging] = useState(false);
  const [hoveredBlock, setHoveredBlock] = useState(null);
  const [transitionMs, setTransitionMs] = useState(0);
  const [imageError, setImageError] = useState(false);
  const hasUserMovedRef = useRef(false);
  const prevFocusMetaRef = useRef({ key: '', pageTag: '', autoZoom });
  const animTimerRef = useRef(null);

  const fitSize = useMemo(
    () => computeFitSize(naturalSize.width, naturalSize.height, viewport.width, viewport.height),
    [naturalSize.width, naturalSize.height, viewport.width, viewport.height],
  );

  // Sync natural dimensions immediately from page metadata when switching pages.
  useEffect(() => {
    setImageError(false);
    setHoveredBlock(null);
    hasUserMovedRef.current = false;
    setNaturalSize({
      width: page?.width || 1000,
      height: page?.height || 1400,
    });
  }, [sessionKey, page?.page_number, page?.display_url, page?.width, page?.height]);

  useEffect(() => {
    if (circleMode) {
      setHoveredBlock(null);
    }
  }, [circleMode]);

  // Track viewport size with ResizeObserver for exact aspect-ratio fit.
  useLayoutEffect(() => {
    const el = viewportRef.current;
    if (!el) return undefined;

    const updateSize = () => {
      const rect = el.getBoundingClientRect();
      setViewport((prev) =>
        prev.width === rect.width && prev.height === rect.height
          ? prev
          : { width: rect.width, height: rect.height },
      );
    };

    updateSize();
    const observer = new ResizeObserver(updateSize);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const triggerSmoothTransition = useCallback((durationMs = MANUAL_TRANSITION_MS) => {
    if (animTimerRef.current) {
      window.clearTimeout(animTimerRef.current);
      animTimerRef.current = null;
    }
    if (durationMs <= 0 || prefersReducedMotion()) {
      setTransitionMs(0);
      return;
    }
    setTransitionMs(durationMs);
    animTimerRef.current = window.setTimeout(() => {
      setTransitionMs(0);
      animTimerRef.current = null;
    }, durationMs);
  }, []);

  useEffect(() => {
    return () => {
      if (animTimerRef.current) {
        window.clearTimeout(animTimerRef.current);
      }
    };
  }, []);

  const pagePrimaryBoxes = useMemo(() => {
    if (!spotlightEnabled || !activeStep || !page) return [];
    if (activeStep.page_number !== page.page_number) return [];
    return activeStep.primary_boxes || [];
  }, [spotlightEnabled, activeStep, page]);

  const pageDependencyItems = useMemo(() => {
    if (!spotlightEnabled || !activeStep || !page) return [];
    return resolveSamePageDependencies(activeStep, page.page_number);
  }, [spotlightEnabled, activeStep, page]);

  const pageDependencyBoxes = useMemo(
    () => pageDependencyItems.map((item) => item.box),
    [pageDependencyItems],
  );

  const pageHighlightedRefs = useMemo(() => {
    if (!page || !highlightedRefs?.length) return [];
    return highlightedRefs.filter((item) => item?.page_number === page.page_number && item?.box);
  }, [highlightedRefs, page]);

  const pageHighlightBoxes = useMemo(
    () => pageHighlightedRefs.map((item) => item.box),
    [pageHighlightedRefs],
  );

  const pageTag = page ? `${sessionKey}::${page.page_number}` : '';
  const hasFocusTarget =
    pagePrimaryBoxes.length > 0 ||
    pageDependencyBoxes.length > 0 ||
    pageHighlightBoxes.length > 0;
  const focusKey = useMemo(() => {
    if (!pageTag) return '';
    const pKey = pagePrimaryBoxes.map((b) => b.join(',')).join('|');
    const dKey = pageDependencyBoxes.map((b) => b.join(',')).join('|');
    const hKey = pageHighlightBoxes.map((b) => b.join(',')).join('|');
    return `${pageTag}::${activeStep?.step_number ?? ''}::${spotlightEnabled ? 1 : 0}::${autoZoom ? 1 : 0}::${pKey}::${dKey}::${hKey}`;
  }, [
    pageTag,
    activeStep?.step_number,
    spotlightEnabled,
    autoZoom,
    pagePrimaryBoxes,
    pageDependencyBoxes,
    pageHighlightBoxes,
  ]);

  // Keep viewport framed on the active beat (or pulsed Circle & Ask highlight ref) when
  // Auto-Zoom is On, or centered Full Page when Off, without overriding manual pan/zoom.
  useEffect(() => {
    if (!fitSize.width || !fitSize.height || !viewport.width || !viewport.height) return;
    const prev = prevFocusMetaRef.current;
    const focusChanged = prev.key !== focusKey;
    const samePage = prev.pageTag !== '' && prev.pageTag === pageTag;
    const autoZoomToggled = prev.key !== '' && prev.autoZoom !== autoZoom;

    if (focusChanged) {
      hasUserMovedRef.current = false;
      prevFocusMetaRef.current = { key: focusKey, pageTag, autoZoom };
    }

    if (!hasUserMovedRef.current) {
      const shouldAnimate =
        focusChanged &&
        prev.key !== '' &&
        (autoZoomToggled || samePage || (autoZoom && hasFocusTarget));
      const nextView =
        autoZoom && hasFocusTarget
          ? pageHighlightBoxes.length > 0
            ? computeFocusTransform(pageHighlightBoxes, [], fitSize, viewport)
            : computeFocusTransform(pagePrimaryBoxes, pageDependencyBoxes, fitSize, viewport)
          : computeCenteredView(fitSize, viewport, 1);

      triggerSmoothTransition(shouldAnimate ? AUTO_ZOOM_TRANSITION_MS : 0);
      setView(nextView);
    } else {
      setView((curr) => {
        const clamped = clampPan(curr.tx, curr.ty, curr.scale, fitSize, viewport);
        if (clamped.tx === curr.tx && clamped.ty === curr.ty) return curr;
        return { ...curr, ...clamped };
      });
    }
  }, [
    fitSize,
    viewport,
    focusKey,
    pageTag,
    autoZoom,
    hasFocusTarget,
    pagePrimaryBoxes,
    pageDependencyBoxes,
    pageHighlightBoxes,
    triggerSmoothTransition,
  ]);

  const zoomAtPoint = useCallback(
    (scaleOrUpdater, anchorX, anchorY, { smooth = false } = {}) => {
      hasUserMovedRef.current = true;
      triggerSmoothTransition(smooth ? MANUAL_TRANSITION_MS : 0);

      setView((prev) => {
        const rawScale =
          typeof scaleOrUpdater === 'function' ? scaleOrUpdater(prev.scale) : scaleOrUpdater;
        const nextScale = clamp(rawScale, MIN_ZOOM_SCALE, MAX_ZOOM_SCALE);
        if (!fitSize.width || !viewport.width) {
          return { ...prev, scale: nextScale };
        }
        const ax = anchorX ?? viewport.width / 2;
        const ay = anchorY ?? viewport.height / 2;
        const worldX = (ax - prev.tx) / prev.scale;
        const worldY = (ay - prev.ty) / prev.scale;
        const rawTx = ax - worldX * nextScale;
        const rawTy = ay - worldY * nextScale;
        const clamped = clampPan(rawTx, rawTy, nextScale, fitSize, viewport);
        return { scale: nextScale, tx: clamped.tx, ty: clamped.ty };
      });
    },
    [fitSize, viewport, triggerSmoothTransition],
  );

  const resetView = useCallback(() => {
    // Mark as manual override so Auto-Zoom stays on Full Page until the next step/toggle.
    hasUserMovedRef.current = true;
    triggerSmoothTransition(MANUAL_TRANSITION_MS);
    setView(computeCenteredView(fitSize, viewport, 1));
  }, [fitSize, viewport, triggerSmoothTransition]);

  const focusOnBoxes = useCallback(
    (primaryBoxes = [], dependencyBoxes = [], options = {}) => {
      if (!fitSize.width || !fitSize.height || !viewport.width || !viewport.height) return;
      hasUserMovedRef.current = true;
      const nextView = computeFocusTransform(
        primaryBoxes,
        dependencyBoxes,
        fitSize,
        viewport,
        options,
      );
      triggerSmoothTransition(AUTO_ZOOM_TRANSITION_MS);
      setView(nextView);
    },
    [fitSize, viewport, triggerSmoothTransition],
  );

  useImperativeHandle(
    ref,
    () => ({
      zoomIn: () =>
        zoomAtPoint((s) => s * ZOOM_BUTTON_FACTOR, undefined, undefined, { smooth: true }),
      zoomOut: () =>
        zoomAtPoint((s) => s / ZOOM_BUTTON_FACTOR, undefined, undefined, { smooth: true }),
      resetView,
      focusOnBoxes,
      setZoomScale: (scale) => zoomAtPoint(scale, undefined, undefined, { smooth: true }),
    }),
    [zoomAtPoint, resetView, focusOnBoxes],
  );

  const zoomPct = Math.round(view.scale * 100);
  const isModified = useMemo(() => {
    if (!fitSize.width || !viewport.width) return false;
    const centered = computeCenteredView(fitSize, viewport, 1);
    return (
      Math.abs(view.scale - 1) > 0.01 ||
      Math.abs(view.tx - centered.tx) > 2 ||
      Math.abs(view.ty - centered.ty) > 2
    );
  }, [view, fitSize, viewport]);

  useEffect(() => {
    onZoomChange?.(zoomPct);
  }, [zoomPct, onZoomChange]);

  useEffect(() => {
    onResetNeededChange?.(isModified);
  }, [isModified, onResetNeededChange]);

  // Attach non-passive wheel listener so preventDefault stops outer scrolling.
  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return undefined;

    const handleWheel = (event) => {
      event.preventDefault();
      if (!page) return;
      const rect = el.getBoundingClientRect();
      const pointerX = event.clientX - rect.left;
      const pointerY = event.clientY - rect.top;

      // Normalize wheel delta across mouse notches and trackpad pinch/scroll.
      const normalizedDelta =
        event.deltaMode === 1
          ? event.deltaY * 16
          : event.deltaMode === 2
            ? event.deltaY * 100
            : event.deltaY;
      const factor = Math.exp(-clamp(normalizedDelta, -240, 240) * 0.0022);
      zoomAtPoint((s) => s * factor, pointerX, pointerY, { smooth: false });
    };

    el.addEventListener('wheel', handleWheel, { passive: false });
    return () => el.removeEventListener('wheel', handleWheel);
  }, [page, zoomAtPoint]);

  function handlePointerDown(event) {
    if (circleMode || event.button !== 0) return;
    triggerSmoothTransition(0);
    setHoveredBlock(null);
    dragStateRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      startTx: view.tx,
      startTy: view.ty,
      moved: false,
    };
    event.currentTarget.setPointerCapture(event.pointerId);
    setIsDragging(true);
  }

  function handlePointerMove(event) {
    const drag = dragStateRef.current;
    if (!drag || drag.pointerId !== event.pointerId) {
      if (circleMode || !page?.blocks?.length || !stageRef.current) {
        setHoveredBlock((prev) => (prev ? null : prev));
        return;
      }
      const normPt = clientPointToNorm(
        event.clientX,
        event.clientY,
        stageRef.current.getBoundingClientRect(),
        { requireInside: true },
      );
      const nextBlock = normPt
        ? findSmallestContainingBlock(page.blocks, normPt.x, normPt.y)
        : null;
      setHoveredBlock((prev) =>
        prev?.block_id === nextBlock?.block_id ? prev : nextBlock,
      );
      return;
    }

    const dx = event.clientX - drag.startX;
    const dy = event.clientY - drag.startY;
    if (!drag.moved && Math.hypot(dx, dy) >= DRAG_CLICK_THRESHOLD_PX) {
      drag.moved = true;
    }
    if (!drag.moved) return;

    hasUserMovedRef.current = true;
    const rawTx = drag.startTx + dx;
    const rawTy = drag.startTy + dy;
    const clamped = clampPan(rawTx, rawTy, view.scale, fitSize, viewport);
    setView((prev) => ({ ...prev, tx: clamped.tx, ty: clamped.ty }));
  }

  function handlePointerEnd(event, { cancelled = false } = {}) {
    const drag = dragStateRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    dragStateRef.current = null;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    setIsDragging(false);

    if (cancelled || drag.moved || circleMode || !page?.blocks?.length || !stageRef.current) {
      return;
    }
    const normPt = clientPointToNorm(
      event.clientX,
      event.clientY,
      stageRef.current.getBoundingClientRect(),
      { requireInside: true },
    );
    if (!normPt) return;
    const clickedBlock = findSmallestContainingBlock(page.blocks, normPt.x, normPt.y);
    if (clickedBlock) {
      onSelectRegion?.(
        createSelectedRegion(page.page_number, clickedBlock.box, clickedBlock, 'block'),
      );
    }
  }

  function handleDoubleClick() {
    if (!circleMode) {
      resetView();
    }
  }

  function handleKeyDown(event) {
    if (event.key === 'Escape' && circleMode) {
      event.preventDefault();
      onCancelCircleMode?.();
    } else if (event.key === '+' || event.key === '=') {
      event.preventDefault();
      zoomAtPoint((s) => s * ZOOM_BUTTON_FACTOR, undefined, undefined, { smooth: true });
    } else if (event.key === '-' || event.key === '_') {
      event.preventDefault();
      zoomAtPoint((s) => s / ZOOM_BUTTON_FACTOR, undefined, undefined, { smooth: true });
    } else if (event.key === '0') {
      event.preventDefault();
      resetView();
    }
  }

  function handleImageLoad(event) {
    const { naturalWidth, naturalHeight } = event.currentTarget;
    if (naturalWidth > 0 && naturalHeight > 0) {
      setNaturalSize((prev) =>
        prev.width === naturalWidth && prev.height === naturalHeight
          ? prev
          : { width: naturalWidth, height: naturalHeight },
      );
    }
  }

  if (!page) return null;

  const effectiveHoverBlock =
    hoveredBlock &&
    selectedRegion?.page_number === page.page_number &&
    selectedRegion?.block?.block_id === hoveredBlock.block_id
      ? null
      : hoveredBlock;

  const cursorClass = circleMode
    ? 'cursor-crosshair'
    : isDragging
      ? 'cursor-grabbing'
      : effectiveHoverBlock
        ? 'cursor-pointer'
        : 'cursor-grab';

  const viewingStepElsewhere = Boolean(
    activeStep && activeStep.page_number && activeStep.page_number !== page.page_number,
  );

  return (
    <div
      ref={viewportRef}
      tabIndex={0}
      role="region"
      aria-label={`Interactive canvas for page ${page.page_number}. Scroll to zoom, drag to pan, click any block to ask, press 0 to reset view.`}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={(e) => handlePointerEnd(e)}
      onPointerCancel={(e) => handlePointerEnd(e, { cancelled: true })}
      onPointerLeave={() => setHoveredBlock(null)}
      onDoubleClick={handleDoubleClick}
      onKeyDown={handleKeyDown}
      className={`relative w-full h-full min-h-0 overflow-hidden select-none touch-none focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-indigo-500/40 ${cursorClass}`}
    >
      {/* Subtle architectural dot grid behind the page */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 opacity-45"
        style={{
          backgroundImage: 'radial-gradient(#cbd5e1 1px, transparent 1px)',
          backgroundSize: '20px 20px',
        }}
      />

      {(page.is_blurry || circleMode || (viewingStepElsewhere && onReturnToStep)) && (
        <div className="pointer-events-none absolute top-3 left-1/2 -translate-x-1/2 z-20 flex flex-col items-center gap-1.5 max-w-[92%]">
          {viewingStepElsewhere && onReturnToStep && (
            <button
              type="button"
              data-testid="canvas-back-to-step"
              onClick={onReturnToStep}
              onPointerDown={(e) => e.stopPropagation()}
              className="pointer-events-auto max-w-full inline-flex items-center gap-1.5 rounded-full border border-indigo-200 bg-indigo-600 px-3.5 py-1 text-xs font-semibold text-white shadow-md hover:bg-indigo-700 cursor-pointer transition-colors"
            >
              <ArrowLeft className="h-3.5 w-3.5 shrink-0" />
              <span className="truncate">
                Back to Step {activeStep.step_number} (Page {activeStep.page_number})
              </span>
            </button>
          )}
          {page.is_blurry && (
            <div className="max-w-full rounded-full border border-amber-300 bg-amber-50/95 px-3.5 py-1 text-xs text-amber-900 shadow-xs flex items-center gap-2">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-600" />
              <span className="truncate">
                Stage 1 low sharpness ({page.sharpness_score}). Retake recommended for dense math.
              </span>
            </div>
          )}
          {circleMode && (
            <div className="max-w-full rounded-full border border-amber-300 bg-slate-900/90 px-3.5 py-1 text-xs font-medium text-amber-100 shadow-sm flex items-center gap-2">
              <Crosshair className="h-3.5 w-3.5 shrink-0 text-amber-400" />
              <span className="truncate">
                Circle Mode · Drag around any region or click a block · Esc to cancel
              </span>
            </div>
          )}
        </div>
      )}

      {/* Exact aspect-ratio stage matching display.png and SVG viewBox="0 0 1000 1000" */}
      {fitSize.width > 0 && fitSize.height > 0 && (
        <div
          ref={stageRef}
          data-testid="note-canvas-stage"
          style={{
            width: `${fitSize.width}px`,
            height: `${fitSize.height}px`,
            transform: `translate3d(${view.tx}px, ${view.ty}px, 0) scale(${view.scale})`,
            transformOrigin: '0 0',
            transition:
              transitionMs > 0 ? `transform ${transitionMs}ms ${TRANSITION_EASING}` : 'none',
          }}
          className="absolute top-0 left-0 will-change-transform rounded-lg bg-white shadow-md ring-1 ring-slate-900/10 overflow-hidden"
        >
          {imageError ? (
            <div className="w-full h-full flex flex-col items-center justify-center p-6 text-center text-xs text-slate-500">
              <AlertTriangle className="h-5 w-5 text-rose-500 mb-2" />
              <span>Failed to load page {page.page_number} image.</span>
            </div>
          ) : (
            <img
              src={page.display_url}
              alt={`Note page ${page.page_number}`}
              draggable={false}
              onLoad={handleImageLoad}
              onError={() => setImageError(true)}
              className="block w-full h-full select-none pointer-events-none"
            />
          )}

          {/* Pixel-synchronized normalized 0..1000 SVG overlay */}
          <svg
            data-testid="note-canvas-overlay"
            viewBox="0 0 1000 1000"
            preserveAspectRatio="none"
            className="absolute inset-0 w-full h-full pointer-events-none"
          >
            <SpotlightMaskSvg
              primaryBoxes={pagePrimaryBoxes}
              dependencyBoxes={pageDependencyBoxes}
              highlightBoxes={pageHighlightBoxes}
              fitSize={fitSize}
            />
            {showDebugBlocks &&
              (page.blocks || []).map((block) => {
                const [ymin, xmin, ymax, xmax] = block.box;
                return (
                  <g key={block.block_id}>
                    <rect
                      x={xmin}
                      y={ymin}
                      width={Math.max(1, xmax - xmin)}
                      height={Math.max(1, ymax - ymin)}
                      fill="rgba(79, 70, 229, 0.08)"
                      stroke="#4f46e5"
                      strokeWidth={1.5}
                      strokeDasharray="4 3"
                      vectorEffect="non-scaling-stroke"
                    />
                  </g>
                );
              })}
            {children}
          </svg>

          {/* Non-distorted HTML spotlight borders, glows, step pills & dependency tags */}
          <SpotlightAnnotations
            stepNumber={activeStep?.step_number ?? null}
            primaryBoxes={pagePrimaryBoxes}
            dependencyItems={pageDependencyItems}
            highlightedRefs={pageHighlightedRefs}
            zoomScale={view.scale}
            quickRecallEnabled={quickRecallEnabled}
            revealedSpotIndices={revealedSpotIndices}
            disableRevealInteraction={circleMode}
            onRevealSpot={onRevealSpot}
          />

          {/* Non-distorted HTML block ID labels when Pipeline Inspector overlay is active */}
          {showDebugBlocks && (page.blocks || []).length > 0 && (
            <div
              data-testid="inspector-block-labels"
              aria-hidden="true"
              className="pointer-events-none absolute inset-0 z-30"
            >
              {(page.blocks || []).map((block) => {
                const [ymin, xmin] = block.box;
                const pillScale = Math.min(1.15, Math.max(0.45, 1 / Math.max(0.5, view.scale)));
                return (
                  <span
                    key={`lbl-${block.block_id}`}
                    style={{
                      top: `${ymin / 10}%`,
                      left: `${xmin / 10}%`,
                      transform: `scale(${pillScale})`,
                      transformOrigin: 'top left',
                    }}
                    className="absolute m-0.5 whitespace-nowrap rounded bg-indigo-700/90 px-1.5 py-0.5 font-mono text-[9px] font-semibold text-white shadow-xs"
                  >
                    {block.block_id} · {block.type}
                  </span>
                );
              })}
            </div>
          )}

          {/* Day 13 Circle & Ask drag marquee + normal-mode Stage 2 block hover preview */}
          <CircleSelector
            stageRef={stageRef}
            pageNumber={page.page_number}
            blocks={page.blocks || []}
            circleMode={circleMode}
            hoveredBlock={effectiveHoverBlock}
            selectedRegion={selectedRegion}
            zoomScale={view.scale}
            onSelectRegion={onSelectRegion}
            onCancelCircleMode={onCancelCircleMode}
          />
        </div>
      )}

      {/* Subtle bottom-right status/reset pill */}
      <div className="pointer-events-none absolute bottom-3 right-3 z-20 flex items-center gap-2">
        {!isModified && !circleMode && (
          <div className="hidden sm:inline-flex items-center gap-1.5 rounded-full bg-white/85 border border-slate-200 px-2.5 py-1 text-[11px] font-medium text-slate-500 shadow-xs backdrop-blur-xs">
            <Move className="h-3 w-3" />
            <span>Scroll to zoom · Drag to pan</span>
          </div>
        )}
        {isModified && (
          <button
            type="button"
            onClick={resetView}
            onPointerDown={(e) => e.stopPropagation()}
            className="pointer-events-auto inline-flex items-center gap-1.5 rounded-full bg-slate-900/90 px-3 py-1 text-[11px] font-semibold text-white shadow-sm hover:bg-slate-800 cursor-pointer"
          >
            <RotateCcw className="h-3 w-3" />
            <span>Reset View ({zoomPct}%)</span>
          </button>
        )}
      </div>
    </div>
  );
});

export default NoteCanvas;
