export const DEFAULT_SPOTLIGHT_PADDING = 8;

function clamp(val, min, max) {
  return Math.min(max, Math.max(min, val));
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
