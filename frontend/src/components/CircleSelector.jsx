import { useEffect, useRef, useState } from 'react';
import { Crosshair, MousePointerClick } from 'lucide-react';
import {
  MIN_CIRCLE_BOX_NORM,
  buildSelectionBox,
  clientPointToNorm,
  createSelectedRegion,
  findSmallestContainingBlock,
} from '../utils/circle.js';
import { normalizeDisplayBox } from '../utils/spotlight.js';

function getPillPlacement(ymin, xmin) {
  const nearTop = ymin < 95;
  const nearRight = xmin > 680;
  return {
    origin: `${nearTop ? 'top' : 'bottom'} ${nearRight ? 'right' : 'left'}`,
    className: `${nearTop ? 'top-1' : 'bottom-full mb-1'} ${
      nearRight ? (nearTop ? 'right-1' : 'right-0') : nearTop ? 'left-1' : 'left-0'
    }`,
  };
}

/**
 * HTML overlay inside NoteCanvas's exact aspect-ratio stage.
 * - In circleMode: captures drag gestures to draw a glowing dashed [ymin, xmin, ymax, xmax] box
 *   (and lets a single click inside a Stage 2 block select that block).
 * - In normal mode: renders a faint hover highlight on Stage 2 blocks (click handled cleanly
 *   by NoteCanvas after confirming pointer did not drag-to-pan).
 */
export default function CircleSelector({
  stageRef,
  pageNumber,
  blocks = [],
  circleMode = false,
  hoveredBlock = null,
  selectedRegion = null,
  zoomScale = 1,
  onSelectRegion,
  onCancelCircleMode,
}) {
  const dragRef = useRef(null);
  const [draftBox, setDraftBox] = useState(null);

  useEffect(() => {
    if (!circleMode) {
      dragRef.current = null;
      setDraftBox(null);
    }
  }, [circleMode, pageNumber]);

  useEffect(() => {
    if (!circleMode) return undefined;
    const handleKeyDown = (event) => {
      if (event.key !== 'Escape') return;
      if (dragRef.current) {
        dragRef.current = null;
        setDraftBox(null);
      } else {
        onCancelCircleMode?.();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [circleMode, onCancelCircleMode]);

  function handlePointerDown(event) {
    if (!circleMode || event.button !== 0) return;
    const stageEl = stageRef?.current;
    if (!stageEl) return;

    event.stopPropagation();
    const startPt = clientPointToNorm(
      event.clientX,
      event.clientY,
      stageEl.getBoundingClientRect(),
    );
    if (!startPt) return;

    dragRef.current = { pointerId: event.pointerId, startPt };
    event.currentTarget.setPointerCapture(event.pointerId);
    setDraftBox(buildSelectionBox(startPt, startPt, 0));
  }

  function handlePointerMove(event) {
    const drag = dragRef.current;
    const stageEl = stageRef?.current;
    if (!drag || drag.pointerId !== event.pointerId || !stageEl) return;

    event.stopPropagation();
    const currPt = clientPointToNorm(
      event.clientX,
      event.clientY,
      stageEl.getBoundingClientRect(),
    );
    if (!currPt) return;
    setDraftBox(buildSelectionBox(drag.startPt, currPt, 0));
  }

  function finishDrag(event, { cancelled = false } = {}) {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;

    event.stopPropagation();
    dragRef.current = null;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }

    const stageEl = stageRef?.current;
    setDraftBox(null);
    if (cancelled || !stageEl) return;

    const endPt = clientPointToNorm(
      event.clientX,
      event.clientY,
      stageEl.getBoundingClientRect(),
    );
    if (!endPt) return;

    const finalBox = buildSelectionBox(drag.startPt, endPt, MIN_CIRCLE_BOX_NORM);
    if (finalBox) {
      onSelectRegion?.(createSelectedRegion(pageNumber, finalBox, null, 'drag'));
      return;
    }

    // Treat a crisp single-click inside Circle Mode as a direct Stage 2 block pick.
    const clickedBlock = findSmallestContainingBlock(blocks, drag.startPt.x, drag.startPt.y);
    if (clickedBlock) {
      onSelectRegion?.(createSelectedRegion(pageNumber, clickedBlock.box, clickedBlock, 'block'));
    }
  }

  const pillScale = Math.min(1.15, Math.max(0.45, 1 / Math.max(0.5, zoomScale)));
  const hoverNorm =
    !circleMode && hoveredBlock?.box ? normalizeDisplayBox(hoveredBlock.box, 0) : null;
  const selectedNorm =
    selectedRegion && selectedRegion.page_number === pageNumber
      ? normalizeDisplayBox(selectedRegion.box, 0)
      : null;

  return (
    <div
      data-testid="circle-selector-layer"
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={(e) => finishDrag(e)}
      onPointerCancel={(e) => finishDrag(e, { cancelled: true })}
      onDoubleClick={circleMode ? (e) => e.stopPropagation() : undefined}
      className={`absolute inset-0 z-40 ${
        circleMode ? 'pointer-events-auto cursor-crosshair' : 'pointer-events-none'
      }`}
    >
      {/* Subtle Stage 2 block hover preview in normal mode */}
      {hoverNorm && hoveredBlock && (
        <div
          data-testid="circle-hover-block"
          aria-hidden="true"
          style={{
            top: `${hoverNorm[0] / 10}%`,
            left: `${hoverNorm[1] / 10}%`,
            width: `${(hoverNorm[3] - hoverNorm[1]) / 10}%`,
            height: `${(hoverNorm[2] - hoverNorm[0]) / 10}%`,
          }}
          className="absolute rounded-md border border-dashed border-indigo-400/75 bg-indigo-500/5 transition-opacity duration-100"
        >
          {(() => {
            const pill = getPillPlacement(hoverNorm[0], hoverNorm[1]);
            return (
              <span
                style={{
                  transform: `scale(${pillScale})`,
                  transformOrigin: pill.origin,
                }}
                className={`absolute inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-slate-900/80 px-2 py-0.5 text-[10px] font-medium text-white shadow-xs ${pill.className}`}
              >
                <MousePointerClick className="h-2.5 w-2.5 shrink-0" />
                <span>{hoveredBlock.block_id} · Click to ask</span>
              </span>
            );
          })()}
        </div>
      )}

      {/* Persisted selected region (from drag or block click) */}
      {selectedNorm && selectedRegion && (
        <div
          data-testid="circle-selected-box"
          aria-hidden="true"
          style={{
            top: `${selectedNorm[0] / 10}%`,
            left: `${selectedNorm[1] / 10}%`,
            width: `${(selectedNorm[3] - selectedNorm[1]) / 10}%`,
            height: `${(selectedNorm[2] - selectedNorm[0]) / 10}%`,
            boxShadow: '0 0 0 1px rgba(245, 158, 11, 0.35), 0 0 18px rgba(245, 158, 11, 0.35)',
          }}
          className="absolute rounded-md border-2 border-dashed border-amber-500 bg-amber-400/10"
        >
          {(() => {
            const pill = getPillPlacement(selectedNorm[0], selectedNorm[1]);
            return (
              <span
                style={{
                  transform: `scale(${pillScale})`,
                  transformOrigin: pill.origin,
                }}
                className={`absolute inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-amber-500 px-2 py-0.5 text-[10px] font-semibold text-white shadow-sm ${pill.className}`}
              >
                <Crosshair className="h-2.5 w-2.5 shrink-0" />
                <span>
                  {selectedRegion.block?.block_id
                    ? `Selected · ${selectedRegion.block.block_id}`
                    : 'Circled Spot'}
                </span>
              </span>
            );
          })()}
        </div>
      )}

      {/* Live drag marquee */}
      {draftBox && (
        <div
          data-testid="circle-draft-box"
          aria-hidden="true"
          style={{
            top: `${draftBox[0] / 10}%`,
            left: `${draftBox[1] / 10}%`,
            width: `${(draftBox[3] - draftBox[1]) / 10}%`,
            height: `${(draftBox[2] - draftBox[0]) / 10}%`,
            boxShadow: '0 0 0 1px rgba(6, 182, 212, 0.45), 0 0 20px rgba(245, 158, 11, 0.42)',
          }}
          className="absolute rounded-md border-2 border-dashed border-amber-400 bg-cyan-400/12"
        >
          {(() => {
            const pill = getPillPlacement(draftBox[0], draftBox[1]);
            return (
              <span
                style={{
                  transform: `scale(${pillScale})`,
                  transformOrigin: pill.origin,
                }}
                className={`absolute inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-slate-900/90 px-2 py-0.5 font-mono text-[10px] font-semibold text-amber-300 shadow-sm ${pill.className}`}
              >
                [{draftBox.join(', ')}]
              </span>
            );
          })()}
        </div>
      )}
    </div>
  );
}
