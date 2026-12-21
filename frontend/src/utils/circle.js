export const MIN_CIRCLE_BOX_NORM = 18;

function clamp(val, min, max) {
  return Math.min(max, Math.max(min, val));
}

/**
 * Convert viewport client coordinates into normalized [0..1000] page coordinates
 * using the stage element's live transformed bounding rect.
 * Returns null if the rect is invalid or (when requireInside is true) point is outside.
 */
export function clientPointToNorm(clientX, clientY, rect, { requireInside = false } = {}) {
  if (!rect || rect.width <= 0 || rect.height <= 0) return null;
  const rawX = ((clientX - rect.left) / rect.width) * 1000;
  const rawY = ((clientY - rect.top) / rect.height) * 1000;
  if (requireInside && (rawX < 0 || rawX > 1000 || rawY < 0 || rawY > 1000)) {
    return null;
  }
  return {
    x: clamp(rawX, 0, 1000),
    y: clamp(rawY, 0, 1000),
  };
}

/**
 * Build a validated integer [ymin, xmin, ymax, xmax] box on the 0..1000 scale
 * from two drag endpoints. Returns null if width or height is below minSize.
 */
export function buildSelectionBox(startPt, endPt, minSize = MIN_CIRCLE_BOX_NORM) {
  if (!startPt || !endPt) return null;
  const ymin = clamp(Math.round(Math.min(startPt.y, endPt.y)), 0, 1000);
  const ymax = clamp(Math.round(Math.max(startPt.y, endPt.y)), 0, 1000);
  const xmin = clamp(Math.round(Math.min(startPt.x, endPt.x)), 0, 1000);
  const xmax = clamp(Math.round(Math.max(startPt.x, endPt.x)), 0, 1000);

  if (ymax - ymin < minSize || xmax - xmin < minSize) return null;
  if (ymin >= ymax || xmin >= xmax) return null;
  return [ymin, xmin, ymax, xmax];
}

/**
 * Return the smallest-area Stage 2 PageBlock containing (normX, normY),
 * so nested equations/margin notes remain directly clickable inside larger blocks.
 */
export function findSmallestContainingBlock(blocks, normX, normY) {
  if (!Array.isArray(blocks) || !Number.isFinite(normX) || !Number.isFinite(normY)) {
    return null;
  }

  let best = null;
  let bestArea = Infinity;
  for (const block of blocks) {
    const box = block?.box;
    if (!Array.isArray(box) || box.length !== 4) continue;
    const [ymin, xmin, ymax, xmax] = box.map(Number);
    if (![ymin, xmin, ymax, xmax].every(Number.isFinite)) continue;
    if (normY < ymin || normY > ymax || normX < xmin || normX > xmax) continue;
    const area = (ymax - ymin) * (xmax - xmin);
    if (area > 0 && area < bestArea) {
      bestArea = area;
      best = block;
    }
  }
  return best;
}

/**
 * Normalize a selected region payload for Stage 5 Circle & Ask (Day 16).
 */
export function createSelectedRegion(pageNumber, box, block = null, source = 'drag') {
  return {
    page_number: pageNumber,
    box: [box[0], box[1], box[2], box[3]],
    block: block || null,
    source,
  };
}
