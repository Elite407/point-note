import { useId } from 'react';
import { Eye, Link2, Sparkles } from 'lucide-react';
import {
  buildConnectorPath,
  computeSvgRadii,
  normalizeDisplayBox,
} from '../utils/spotlight.js';

const PRIMARY_RADIUS_PX = 8;
const DEP_RADIUS_PX = 8;

function getPillPlacement(ymin, xmin, insideOffsetClass, outsideOffsetClass) {
  const nearTop = ymin < 95;
  const nearRight = xmin > 680;
  const origin = `${nearTop ? 'top' : 'bottom'} ${nearRight ? 'right' : 'left'}`;
  const horizontal = nearRight ? (nearTop ? 'right-1' : 'right-0') : nearTop ? 'left-1' : 'left-0';
  const vertical = nearTop ? insideOffsetClass : outsideOffsetClass;
  return {
    origin,
    className: `${vertical} ${horizontal}`,
  };
}

/**
 * SVG layer mounted directly inside NoteCanvas's viewBox="0 0 1000 1000" SVG.
 * Renders the dimming <mask> cutout and soft dashed dependency-to-primary connectors.
 */
export function SpotlightMaskSvg({
  primaryBoxes = [],
  dependencyBoxes = [],
  highlightBoxes = [],
  fitSize,
}) {
  const rawId = useId();
  const maskId = `spotlight-mask-${rawId.replace(/[^a-zA-Z0-9_-]/g, '')}`;

  const normPrimary = primaryBoxes.map((b) => normalizeDisplayBox(b)).filter(Boolean);
  const normDeps = dependencyBoxes.map((b) => normalizeDisplayBox(b)).filter(Boolean);
  const normHighlights = highlightBoxes.map((b) => normalizeDisplayBox(b)).filter(Boolean);

  if (!normPrimary.length && !normDeps.length && !normHighlights.length) {
    return null;
  }

  const pRadii = computeSvgRadii(fitSize, PRIMARY_RADIUS_PX);
  const dRadii = computeSvgRadii(fitSize, DEP_RADIUS_PX);

  return (
    <g data-testid="spotlight-svg-layer">
      <defs>
        <mask
          id={maskId}
          maskUnits="userSpaceOnUse"
          x="0"
          y="0"
          width="1000"
          height="1000"
        >
          {/* White keeps the dim slate backdrop visible everywhere by default */}
          <rect x="0" y="0" width="1000" height="1000" fill="white" />

          {/* Partial cutout for same-page dependency blocks so referenced context stays readable */}
          {normDeps.map((box, idx) => (
            <rect
              key={`dep-mask-${idx}`}
              x={box[1]}
              y={box[0]}
              width={box[3] - box[1]}
              height={box[2] - box[0]}
              rx={dRadii.rx}
              ry={dRadii.ry}
              fill="black"
              fillOpacity={0.72}
            />
          ))}

          {/* Full cutout for pulsed query/cross-page highlights */}
          {normHighlights.map((box, idx) => (
            <rect
              key={`hl-mask-${idx}`}
              x={box[1]}
              y={box[0]}
              width={box[3] - box[1]}
              height={box[2] - box[0]}
              rx={dRadii.rx}
              ry={dRadii.ry}
              fill="black"
              fillOpacity={0.92}
            />
          ))}

          {/* Full cutout for active primary focus boxes (always wins over overlapping deps) */}
          {normPrimary.map((box, idx) => (
            <rect
              key={`pri-mask-${idx}`}
              x={box[1]}
              y={box[0]}
              width={box[3] - box[1]}
              height={box[2] - box[0]}
              rx={pRadii.rx}
              ry={pRadii.ry}
              fill="black"
            />
          ))}
        </mask>
      </defs>

      <rect
        x="0"
        y="0"
        width="1000"
        height="1000"
        fill="rgba(15, 23, 42, 0.48)"
        mask={`url(#${maskId})`}
      />

      {/* Subtle curved edge-to-edge tether linking each dependency box to nearest primary box */}
      {normDeps.map((depBox, idx) => {
        const d = buildConnectorPath(depBox, normPrimary);
        if (!d) return null;
        return (
          <path
            key={`dep-link-${idx}`}
            d={d}
            fill="none"
            stroke="rgba(245, 158, 11, 0.78)"
            strokeWidth={1.75}
            strokeDasharray="6 5"
            strokeLinecap="round"
            vectorEffect="non-scaling-stroke"
          />
        );
      })}
    </g>
  );
}

/**
 * HTML overlay layer positioned over the exact aspect-ratio stage.
 * Prevents text/corner/glow stretching across portrait notes and 16:9 slides.
 */
export function SpotlightAnnotations({
  stepNumber = null,
  primaryBoxes = [],
  dependencyItems = [],
  highlightedRefs = [],
  zoomScale = 1,
  quickRecallEnabled = false,
  revealedSpotIndices = [],
  disableRevealInteraction = false,
  onRevealSpot,
}) {
  const normPrimary = primaryBoxes
    .map((box, idx) => ({ box: normalizeDisplayBox(box), idx }))
    .filter((entry) => entry.box !== null);

  const normDeps = dependencyItems
    .map((item, idx) => ({
      ...item,
      box: normalizeDisplayBox(item.box),
      idx,
    }))
    .filter((entry) => entry.box !== null);

  const normHighlights = highlightedRefs
    .map((item, idx) => ({
      ...item,
      box: normalizeDisplayBox(item.box),
      idx,
    }))
    .filter((entry) => entry.box !== null);

  if (!normPrimary.length && !normDeps.length && !normHighlights.length) {
    return null;
  }

  // Gently counter-scale pills when zoomed deep in so labels stay proportional.
  const pillScale = Math.min(1.15, Math.max(0.45, 1 / Math.max(0.5, zoomScale)));
  const revealedSet = new Set(revealedSpotIndices);
  const hasInteractiveMask =
    quickRecallEnabled &&
    !disableRevealInteraction &&
    normPrimary.some((entry) => !revealedSet.has(entry.idx));

  return (
    <div
      data-testid="spotlight-annotations-layer"
      aria-hidden={hasInteractiveMask ? undefined : 'true'}
      className="pointer-events-none absolute inset-0"
    >
      {/* Dependency dashed amber/cyan reference boxes (rendered beneath primary glow) */}
      {normDeps.map((entry) => {
        const [ymin, xmin, ymax, xmax] = entry.box;
        const pill = getPillPlacement(ymin, xmin, 'top-1', 'bottom-full mb-1');
        return (
          <div
            key={`dep-${entry.key || entry.idx}`}
            data-testid="spotlight-dependency-box"
            style={{
              top: `${ymin / 10}%`,
              left: `${xmin / 10}%`,
              width: `${(xmax - xmin) / 10}%`,
              height: `${(ymax - ymin) / 10}%`,
              boxShadow: '0 0 0 1px rgba(245, 158, 11, 0.25), 0 0 12px rgba(6, 182, 212, 0.22)',
            }}
            className="absolute z-10 rounded-lg border-2 border-dashed border-amber-400/95 bg-cyan-400/5"
          >
            <span
              style={{
                transform: `scale(${pillScale})`,
                transformOrigin: pill.origin,
              }}
              className={`absolute inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-amber-300/90 bg-amber-50/95 px-2 py-0.5 text-[10px] font-semibold tracking-tight text-amber-900 shadow-xs ${pill.className}`}
            >
              <Link2 className="h-2.5 w-2.5 text-amber-600 shrink-0" />
              <span>{entry.label || 'Referenced here'}</span>
            </span>
          </div>
        );
      })}

      {/* Pulsed highlight refs (reused for Circle & Ask chips / cross-page jumps) */}
      {normHighlights.map((entry) => {
        const [ymin, xmin, ymax, xmax] = entry.box;
        const pill = getPillPlacement(ymin, xmin, 'top-1', 'bottom-full mb-1');
        return (
          <div
            key={`hl-${entry.block_id || entry.blockId || entry.idx}`}
            data-testid="spotlight-highlight-box"
            style={{
              top: `${ymin / 10}%`,
              left: `${xmin / 10}%`,
              width: `${(xmax - xmin) / 10}%`,
              height: `${(ymax - ymin) / 10}%`,
            }}
            className="spotlight-highlight-pulse absolute z-20 rounded-lg border-2 border-cyan-400 bg-cyan-400/10"
          >
            {entry.label && (
              <span
                style={{
                  transform: `scale(${pillScale})`,
                  transformOrigin: pill.origin,
                }}
                className={`absolute inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-cyan-600 px-2 py-0.5 text-[10px] font-semibold text-white shadow-sm ${pill.className}`}
              >
                {entry.label}
              </span>
            )}
          </div>
        );
      })}

      {/* Primary focus boxes with soft indigo glow + Step pill on the lead box */}
      {normPrimary.map((entry, listIdx) => {
        const [ymin, xmin, ymax, xmax] = entry.box;
        const showStepPill = listIdx === 0 && stepNumber != null;
        const isConcealed = quickRecallEnabled && !revealedSet.has(entry.idx);
        const pill = getPillPlacement(ymin, xmin, 'top-1.5', 'bottom-full mb-1.5');
        return (
          <div
            key={`pri-${entry.idx}`}
            data-testid="spotlight-primary-box"
            data-concealed={isConcealed ? 'true' : 'false'}
            style={{
              top: `${ymin / 10}%`,
              left: `${xmin / 10}%`,
              width: `${(xmax - xmin) / 10}%`,
              height: `${(ymax - ymin) / 10}%`,
            }}
            className="spotlight-primary-glow absolute z-30 rounded-lg border-2 border-indigo-400"
          >
            {isConcealed && (
              <button
                type="button"
                data-testid="spotlight-recall-mask"
                disabled={disableRevealInteraction}
                aria-label={
                  stepNumber != null
                    ? `Reveal highlighted spot ${listIdx + 1} for Step ${stepNumber}`
                    : `Reveal highlighted spot ${listIdx + 1}`
                }
                onPointerDown={(e) => e.stopPropagation()}
                onDoubleClick={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation();
                  onRevealSpot?.(entry.idx);
                }}
                className={`absolute inset-0 flex items-center justify-center overflow-hidden rounded-[6px] bg-slate-100/85 backdrop-blur-md transition-colors ${
                  disableRevealInteraction
                    ? 'pointer-events-none'
                    : 'pointer-events-auto cursor-pointer hover:bg-indigo-50/90 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-indigo-500'
                }`}
              >
                <span
                  style={{
                    transform: `scale(${pillScale})`,
                    transformOrigin: 'center',
                  }}
                  className="inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-indigo-200 bg-white/95 px-2.5 py-1 text-[10px] font-semibold tracking-tight text-indigo-700 shadow-sm"
                >
                  <Eye className="h-3 w-3 shrink-0" />
                  <span>Click to reveal</span>
                </span>
              </button>
            )}
            {showStepPill && (
              <span
                data-testid="spotlight-step-pill"
                style={{
                  transform: `scale(${pillScale})`,
                  transformOrigin: pill.origin,
                }}
                className={`pointer-events-none absolute inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-indigo-600 px-2.5 py-0.5 text-[11px] font-semibold text-white shadow-md ring-1 ring-white/40 ${pill.className}`}
              >
                <Sparkles className="h-3 w-3 shrink-0" />
                <span>Step {stepNumber}</span>
              </span>
            )}
          </div>
        );
      })}
    </div>
  );
}
