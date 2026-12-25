import { readFileSync } from 'node:fs';
import katex from 'katex';
import { describe, expect, it } from 'vitest';
import {
  DEMO_ANSWERS,
  DEMO_PAGES,
  DEMO_WALKTHROUGHS,
  demoBlock,
} from '../src/content/demoSession.js';
import { DEFAULT_CONFIG } from '../src/context/siteContext.js';
import { parseMathSegments } from '../src/utils/math.js';
import { safeNextPath } from '../src/utils/navigation.js';

const blocks = DEMO_PAGES.flatMap((page) => page.blocks);

function renderMath(text) {
  for (const segment of parseMathSegments(text)) {
    if (segment.type === 'text') expect(segment.value).not.toContain('$');
    else katex.renderToString(segment.value, { throwOnError: true });
  }
}

describe('demo sample', () => {
  it('points every step at real blocks and only looks back to earlier steps', () => {
    for (const steps of Object.values(DEMO_WALKTHROUGHS)) {
      expect(steps).toHaveLength(6);
      const seen = new Set();
      for (const step of steps) {
        const block = demoBlock(step.primary_block_ids[0]);
        expect(step.primary_boxes).toEqual([block.box]);
        expect(step.page_number).toBe(block.page_number);
        for (const id of step.dependency_block_ids) expect(seen).toContain(id);
        seen.add(block.block_id);
        renderMath(step.explanation);
      }
    }
  });

  it('has a sample answer for every block that can be clicked', () => {
    expect(Object.keys(DEMO_ANSWERS).sort()).toEqual(blocks.map((b) => b.block_id).sort());
    for (const entry of Object.values(DEMO_ANSWERS)) {
      renderMath(entry.answer);
      if (entry.see) expect(demoBlock(entry.see)).not.toBeNull();
    }
  });

  it('uses the boxes from the labelled dataset', () => {
    for (const page of DEMO_PAGES) {
      const name = ['synth_01_dual_simplex_p1', 'synth_02_dual_simplex_p2'][page.page_number - 1];
      const label = readFileSync(`../evals/golden_dataset/labels/${name}.json`, 'utf8');
      const labelled = JSON.stringify(JSON.parse(label));
      for (const block of page.blocks) expect(labelled).toContain(JSON.stringify(block.box));
    }
  });
});

describe('plan limits', () => {
  it('match the backend defaults when the config cannot be loaded', () => {
    const source = readFileSync('../backend/app/config.py', 'utf8');
    const backend = (name) =>
      Number(new RegExp(`${name}: int = ([\\d_]+)`).exec(source)[1].replaceAll('_', ''));
    const { free_plan: free, byok_max_pages: byokPages } = DEFAULT_CONFIG;
    expect(free.daily_credits).toBe(backend('free_daily_credits'));
    expect(free.weekly_credits).toBe(backend('free_weekly_credits'));
    expect(free.session_credits).toBe(backend('free_session_credits'));
    expect(free.max_pages).toBe(backend('free_max_pages'));
    expect(byokPages).toBe(backend('max_pages_per_session'));
  });
});

describe('safeNextPath', () => {
  it('keeps paths on this site', () => {
    expect(safeNextPath('/app/sess_1?x=1')).toBe('/app/sess_1?x=1');
  });

  it.each([null, '', 'https://evil.test', '//evil.test', '/\\evil.test', 'javascript:alert(1)', '/a b'])(
    'rejects %s',
    (raw) => expect(safeNextPath(raw)).toBe('/library'),
  );
});
