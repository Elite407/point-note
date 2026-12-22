export const DEFAULT_SPOTLIGHT_PADDING = 15;
export const AUTO_ZOOM_PADDING_RATIO = 0.2;
export const AUTO_ZOOM_MIN_SCALE = 1.0;
export const AUTO_ZOOM_MAX_SCALE = 2.5;
const AUTO_ZOOM_EDGE_MARGIN_PX = 16;
const AUTO_ZOOM_TOP_HEADROOM_PX = 28;
const AUTO_ZOOM_MIN_COMBINED_SCALE = 1.15;
const AUTO_ZOOM_MAX_DEP_RATIO = 0.6;

function clamp(val, min, max) {
  return Math.min(max, Math.max(min, val));
}

export function computeCenteredView(fitSize, viewport, scale = 1) {
  return {
    scale,
    tx: (viewport.width - fitSize.width * scale) / 2,
    ty: (viewport.height - fitSize.height * scale) / 2,
  };
}

function unionBoxes(boxes) {
  let ymin = Infinity;
  let xmin = Infinity;
  let ymax = -Infinity;
  let xmax = -Infinity;
  for (const box of boxes) {
    if (box[0] < ymin) ymin = box[0];
    if (box[1] < xmin) xmin = box[1];
    if (box[2] > ymax) ymax = box[2];
    if (box[3] > xmax) xmax = box[3];
  }
  return ymin <= ymax && xmin <= xmax ? [ymin, xmin, ymax, xmax] : null;
}

function fitScaleForBox(box, fitSize, viewport, paddingRatio, minScale, maxScale) {
  const boxPxW = Math.max(1, ((box[3] - box[1]) / 1000) * fitSize.width);
  const boxPxH = Math.max(1, ((box[2] - box[0]) / 1000) * fitSize.height);
  const padFactor = 1 + paddingRatio * 2;
  const availH = Math.max(40, viewport.height - AUTO_ZOOM_TOP_HEADROOM_PX);
  const scaleX = viewport.width / (boxPxW * padFactor);
  const scaleY = availH / (boxPxH * padFactor);
  return clamp(Math.min(scaleX, scaleY), minScale, maxScale);
}

function clampAutoZoomAxis(rawOffset, scaledSize, viewportSize, edgeMargin) {
  if (scaledSize <= viewportSize) {
    return (viewportSize - scaledSize) / 2;
  }
  return clamp(rawOffset, viewportSize - scaledSize - edgeMargin, edgeMargin);
}

/**
 * Compute a smooth auto-zoom transform { scale, tx, ty } framing primaryBoxes
 * with ~20% breathing room per side. Includes dependencyBoxes when doing so keeps
 * zoom within 60% of the primary-only scale (and >= 1.15x), so nearby tethers stay
 * visible without shrinking far-apart steps down to full page.
 * Falls back to framing dependencyBoxes when primaryBoxes is empty (cross-page view).
 */
export function computeFocusTransform(
  primaryBoxes = [],
  dependencyBoxes = [],
  fitSize,
  viewport,
  {
    paddingRatio = AUTO_ZOOM_PADDING_RATIO,
    minScale = AUTO_ZOOM_MIN_SCALE,
    maxScale = AUTO_ZOOM_MAX_SCALE,
  } = {},
) {
  if (!fitSize?.width || !fitSize?.height || !viewport?.width || !viewport?.height) {
    return { scale: 1, tx: 0, ty: 0 };
  }

  const normPrimary = (primaryBoxes || []).map((b) => normalizeDisplayBox(b)).filter(Boolean);
  const normDeps = (dependencyBoxes || []).map((b) => normalizeDisplayBox(b)).filter(Boolean);

  if (!normPrimary.length && !normDeps.length) {
    return computeCenteredView(fitSize, viewport, 1);
  }

  const primaryUnion = normPrimary.length ? unionBoxes(normPrimary) : unionBoxes(normDeps);
  const primaryScale = fitScaleForBox(
    primaryUnion,
    fitSize,
    viewport,
    paddingRatio,
    minScale,
    maxScale,
  );

  let targetBox = primaryUnion;
  let targetScale = primaryScale;

  if (normPrimary.length && normDeps.length) {
    const combinedUnion = unionBoxes([...normPrimary, ...normDeps]);
    const combinedScale = fitScaleForBox(
      combinedUnion,
      fitSize,
      viewport,
      paddingRatio,
      minScale,
      maxScale,
    );
    if (
      combinedScale >= Math.max(minScale, primaryScale * AUTO_ZOOM_MAX_DEP_RATIO) &&
      combinedScale >= AUTO_ZOOM_MIN_COMBINED_SCALE
    ) {
      targetBox = combinedUnion;
      targetScale = combinedScale;
    }
  }

  const centerPxX = ((targetBox[1] + targetBox[3]) / 2000) * fitSize.width;
  const centerPxY = ((targetBox[0] + targetBox[2]) / 2000) * fitSize.height;
  // Nudge center slightly lower in the viewport so a Step pill above ymin has headroom.
  const targetViewportY = viewport.height / 2 + AUTO_ZOOM_TOP_HEADROOM_PX / 2;
  const rawTx = viewport.width / 2 - centerPxX * targetScale;
  const rawTy = targetViewportY - centerPxY * targetScale;

  return {
    scale: targetScale,
    tx: clampAutoZoomAxis(rawTx, fitSize.width * targetScale, viewport.width, AUTO_ZOOM_EDGE_MARGIN_PX),
    ty: clampAutoZoomAxis(
      rawTy,
      fitSize.height * targetScale,
      viewport.height,
      AUTO_ZOOM_EDGE_MARGIN_PX,
    ),
  };
}

/**
 * Validate and gently pad a [ymin, xmin, ymax, xmax] box on the 0..1000 scale.
 * Returns null if coordinates are malformed or degenerate.
 */
export function normalizeDisplayBox(rawBox, paddingNorm = DEFAULT_SPOTLIGHT_PADDING) {
  if (!Array.isArray(rawBox) || rawBox.length !== 4) return null;
  const nums = rawBox.map(Number);
  if (nums.some((n) => !Number.isFinite(n))) return null;
  const [ry1, rx1, ry2, rx2] = nums;
  if (ry1 >= ry2 || rx1 >= rx2) return null;

  const ymin = clamp(ry1 - paddingNorm, 0, 1000);
  const xmin = clamp(rx1 - paddingNorm, 0, 1000);
  const ymax = clamp(ry2 + paddingNorm, 0, 1000);
  const xmax = clamp(rx2 + paddingNorm, 0, 1000);
  if (ymin >= ymax || xmin >= xmax) return null;
  return [ymin, xmin, ymax, xmax];
}

function boxesOverlap(a, b) {
  return a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1];
}

function boxCenter(box) {
  return {
    x: (box[1] + box[3]) / 2,
    y: (box[0] + box[2]) / 2,
  };
}

function getBoxKey(box) {
  return box.map((n) => Math.round(n)).join(',');
}

/**
 * Compute the point where a ray from a box's center toward target intersects the box edge.
 */
function intersectBoxEdge(box, target) {
  const center = boxCenter(box);
  const hw = (box[3] - box[1]) / 2;
  const hh = (box[2] - box[0]) / 2;
  const dx = target.x - center.x;
  const dy = target.y - center.y;
  if (hw <= 0 || hh <= 0 || (dx === 0 && dy === 0)) {
    return center;
  }
  const scale = 1 / Math.max(Math.abs(dx) / hw, Math.abs(dy) / hh);
  return {
    x: center.x + dx * scale,
    y: center.y + dy * scale,
  };
}

/**
 * Resolve dependency highlights for a given page from a WalkthroughStep.
 * Prefers rich HighlightRef entries (including cross-page refs), deduplicates by
 * both block_id and coordinates, and only falls back to step.dependency_boxes
 * on the step's own page (since dependency_boxes are same-page only).
 */
export function resolveSamePageDependencies(step, pageNumber) {
  if (!step || !pageNumber) return [];

  const isStepPage = step.page_number === pageNumber;
  const primaryBoxKeys = new Set();
  if (isStepPage) {
    for (const pBox of step.primary_boxes || []) {
      const norm = normalizeDisplayBox(pBox, 0);
      if (norm) primaryBoxKeys.add(getBoxKey(norm));
    }
  }

  const items = [];
  const seenKeys = new Set();
  const seenBoxKeys = new Set();

  for (const ref of step.dependency_refs || []) {
    if (ref?.page_number !== pageNumber) continue;
    const norm = normalizeDisplayBox(ref.box, 0);
    if (!norm) continue;
    const boxKey = getBoxKey(norm);
    const idKey = ref.block_id || null;
    if (primaryBoxKeys.has(boxKey) || seenBoxKeys.has(boxKey) || (idKey && seenKeys.has(idKey))) {
      continue;
    }
    seenBoxKeys.add(boxKey);
    if (idKey) seenKeys.add(idKey);

    const anchorMatch = /\(([^)]+)\)/.exec(ref.label || '');
    const shortTag = anchorMatch ? `Referenced · ${anchorMatch[1]}` : 'Referenced here';
    items.push({
      key: idKey || boxKey,
      box: ref.box,
      label: shortTag,
      blockId: idKey,
    });
  }

  if (isStepPage) {
    for (const box of step.dependency_boxes || []) {
      const norm = normalizeDisplayBox(box, 0);
      if (!norm) continue;
      const boxKey = getBoxKey(norm);
      if (primaryBoxKeys.has(boxKey) || seenBoxKeys.has(boxKey)) continue;
      seenBoxKeys.add(boxKey);
      items.push({
        key: boxKey,
        box,
        label: 'Referenced here',
        blockId: null,
      });
    }
  }

  return items;
}

/**
 * Convert a desired corner radius in CSS pixels into non-uniform 0..1000 SVG units.
 */
export function computeSvgRadii(fitSize, pxRadius) {
  if (!fitSize?.width || !fitSize?.height) {
    return { rx: 8, ry: 8 };
  }
  return {
    rx: (pxRadius / fitSize.width) * 1000,
    ry: (pxRadius / fitSize.height) * 1000,
  };
}

/**
 * Build a subtle curved edge-to-edge SVG path from a dependency box to the nearest
 * non-overlapping primary box, keeping handwritten ink inside both boxes clear.
 */
export function buildConnectorPath(depBox, primaryBoxes) {
  if (!primaryBoxes.length) return null;
  const dc = boxCenter(depBox);
  let bestBox = null;
  let bestDist = Infinity;

  for (const pBox of primaryBoxes) {
    if (boxesOverlap(depBox, pBox)) return null;
    const pc = boxCenter(pBox);
    const dist = Math.hypot(pc.x - dc.x, pc.y - dc.y);
    if (dist < bestDist) {
      bestDist = dist;
      bestBox = pBox;
    }
  }

  if (!bestBox || bestDist < 60) return null;

  const pc = boxCenter(bestBox);
  const start = intersectBoxEdge(depBox, pc);
  const end = intersectBoxEdge(bestBox, dc);
  const edgeDist = Math.hypot(end.x - start.x, end.y - start.y);
  if (edgeDist < 24) return null;

  const mx = (start.x + end.x) / 2;
  const my = (start.y + end.y) / 2;
  const dx = end.x - start.x;
  const dy = end.y - start.y;
  const bend = Math.min(56, edgeDist * 0.14);
  const cx = clamp(mx - (dy / edgeDist) * bend, 10, 990);
  const cy = clamp(my + (dx / edgeDist) * bend, 10, 990);
  return `M ${start.x.toFixed(1)} ${start.y.toFixed(1)} Q ${cx.toFixed(1)} ${cy.toFixed(1)} ${end.x.toFixed(1)} ${end.y.toFixed(1)}`;
}

const BLOCK_TYPE_LABELS = {
  title: 'Title',
  problem_statement: 'Problem',
  derivation_step: 'Derivation',
  equation_block: 'Equation',
  matrix: 'Matrix',
  table: 'Table',
  diagram: 'Diagram',
  margin_note: 'Margin Note',
  arrow_annotation: 'Arrow Note',
};

function titleCaseAnchor(rawAnchor) {
  return String(rawAnchor || '')
    .trim()
    .split(/[\s_-]+/)
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1).toLowerCase())
    .join(' ');
}

function findBlockById(pages, blockId) {
  if (!blockId || !Array.isArray(pages)) return null;
  for (const page of pages) {
    const found = (page?.blocks || []).find((blk) => blk?.block_id === blockId);
    if (found) return found;
  }
  return null;
}

/**
 * Format a cross-page HighlightRef into a clear student-facing badge,
 * e.g. "Came from Page 1 (Bottom Center Table)".
 */
export function formatCrossPageLabel(ref, pages = []) {
  const pageNum = ref?.page_number;
  if (!pageNum) return 'Earlier context';

  const block = findBlockById(pages, ref.block_id);
  const anchorMatch = /\(([^)]+)\)/.exec(ref.label || '');
  const anchorText = titleCaseAnchor(anchorMatch ? anchorMatch[1] : block?.spatial_anchor || '');
  const typeText = block?.type ? BLOCK_TYPE_LABELS[block.type] || '' : '';

  const parts = [anchorText, typeText].filter(Boolean);
  if (parts.length > 0) {
    return `Came from Page ${pageNum} (${parts.join(' ')})`;
  }
  return `Came from Page ${pageNum}`;
}

/**
 * Return deduplicated cross-page dependency HighlightRef entries for a step,
 * enriched with displayLabel for clickable jump/pulse badges.
 */
export function getCrossPageDependencyRefs(step, pages = []) {
  if (!step) return [];
  const seen = new Set();
  const out = [];

  for (const ref of step.dependency_refs || []) {
    if (!ref?.page_number || ref.page_number === step.page_number) continue;
    const key = ref.block_id
      ? `${ref.page_number}:${ref.block_id}`
      : `${ref.page_number}:${(ref.box || []).join(',')}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({
      ...ref,
      displayLabel: formatCrossPageLabel(ref, pages),
    });
  }

  return out;
}

/**
 * Return the set of page numbers hosting cross-page dependencies for the active step.
 */
export function getDependencyPageNumbers(step) {
  const pages = new Set();
  if (!step) return pages;
  for (const ref of step.dependency_refs || []) {
    if (ref?.page_number && ref.page_number !== step.page_number) {
      pages.add(ref.page_number);
    }
  }
  return pages;
}
