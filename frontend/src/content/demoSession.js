// A prepared two-page sample. The text was written by hand for the demo, not generated live.
// Boxes come from the labelled pages in evals/golden_dataset.

const PAGE_1_BLOCKS = [
  ['P1_B1', 'title', [31, 53, 85, 947], 'Page title', 'top'],
  ['P1_B2', 'problem_statement', [105, 53, 212, 947], 'The problem', 'top'],
  ['P1_B3', 'table', [250, 53, 455, 947], 'First table', 'middle'],
  ['P1_B4', 'margin_note', [532, 53, 647, 550], 'Margin rule', 'bottom-left'],
  ['P1_B5', 'arrow_annotation', [396, 573, 604, 888], 'Red arrow', 'middle-right'],
];

const PAGE_2_BLOCKS = [
  ['P2_B1', 'title', [31, 53, 85, 947], 'Page title', 'top'],
  ['P2_B2', 'derivation_step', [109, 53, 250, 947], 'Ratio test', 'top'],
  ['P2_B3', 'table', [288, 53, 494, 947], 'New table', 'middle'],
  ['P2_B4', 'equation_block', [538, 53, 641, 947], 'Stopping rule', 'bottom'],
];

function makePage(pageNumber, blocks) {
  return {
    page_number: pageNumber,
    display_url: `/sample/page-${pageNumber}.jpg`,
    width: 1000,
    height: 1300,
    is_blurry: false,
    ink_coverage: 1,
    blocks: blocks.map(([block_id, type, box, label, anchor]) => ({
      block_id,
      type,
      box,
      brief_content: label,
      spatial_anchor: anchor,
    })),
  };
}

export const DEMO_PAGES = [makePage(1, PAGE_1_BLOCKS), makePage(2, PAGE_2_BLOCKS)];

const BLOCKS = Object.fromEntries(
  DEMO_PAGES.flatMap((page) =>
    page.blocks.map((block) => [block.block_id, { ...block, page_number: page.page_number }]),
  ),
);

const LAYOUT = [
  { primary: 'P1_B2', deps: [] },
  { primary: 'P1_B3', deps: ['P1_B2'] },
  { primary: 'P1_B4', deps: ['P1_B3'] },
  { primary: 'P2_B2', deps: ['P1_B3'] },
  { primary: 'P2_B3', deps: ['P2_B2'] },
  { primary: 'P2_B4', deps: ['P2_B3'] },
];

const CUES = {
  english: [
    'Page 1, the blue box at the top',
    'Page 1, the table in the middle',
    'Page 1, the yellow note at the bottom left',
    'Page 2, the box at the top',
    'Page 2, the table in the middle',
    'Page 2, the green box under the table',
  ],
  hinglish: [
    'Page 1, sabse upar wala blue box',
    'Page 1, beech wali table',
    'Page 1, neeche left mein yellow note',
    'Page 2, sabse upar wala box',
    'Page 2, beech wali table',
    'Page 2, table ke neeche green box',
  ],
};

// Each row: [title, explanation]
const TEXT = {
  friend_english: [
    [
      'Flip the signs first',
      'Both rules say "at least" ($\\ge$), but the table wants "at most" ($\\le$). Multiply each rule by $-1$ and the sign turns around. That is why everything on the next table looks negative.',
    ],
    [
      'Read the first table',
      'Look at the last column, RHS. It says $-4$ and $-6$. A negative RHS means the answer is not allowed yet. The bottom row is fine, so all we need to fix is that column.',
    ],
    [
      'Pick who leaves',
      'The yellow note is the whole trick: the most negative RHS goes first. $-6$ is lower than $-4$, so $s_2$ leaves. The red arrow points at the same row.',
    ],
    [
      'Pick who comes in',
      'Go back to the $s_2$ row on page 1. Divide the bottom row by each negative number in it, ignoring signs: $3/1 = 3$ and $2/3$. The smaller one wins, so $x_2$ comes in.',
    ],
    [
      'Check the new table',
      '$x_2$ now sits where $s_2$ was, with RHS $2$. That row is fixed. But $s_1$ still has $-2$ in the last column, so we are not finished.',
    ],
    [
      'Know when to stop',
      'Do the same thing again: $s_1$ leaves because it is the only negative, and $x_1$ comes in. You stop when nothing in the RHS column is below zero.',
    ],
  ],
  prof_english: [
    [
      'Convert to standard form',
      'Multiplying each $\\ge$ constraint by $-1$ gives $-2x_1 - x_2 \\le -4$ and $-x_1 - 3x_2 \\le -6$. Slack variables $s_1, s_2$ then form the initial basis without artificial variables.',
    ],
    [
      'Initial tableau',
      'The reduced costs $(3, 2, 0, 0)$ are non-negative, so the basis is dual feasible. The basic values $(-4, -6)$ are negative, so it is not primal feasible. These are the conditions under which the dual simplex method applies.',
    ],
    [
      'Leaving variable',
      'Select the basic variable with the most negative value. Since $-6 < -4$, $s_2$ leaves the basis and its row becomes the pivot row.',
    ],
    [
      'Entering variable',
      'Over the negative entries of the pivot row, take the minimum of $|c_j / a_{rj}|$. The ratios are $3$ and $2/3$, so $x_2$ enters with pivot element $-3$. The minimum ratio preserves dual feasibility.',
    ],
    [
      'Tableau after the pivot',
      'Row $s_2$ is divided by $-3$ and eliminated from the others. Reduced costs remain non-negative at $7/3$ and $2/3$. The basic variable $s_1 = -2$ is still infeasible.',
    ],
    [
      'Optimality criterion',
      'A further pivot is needed on row $s_1$ with $x_1$ entering at $-5/3$. The method terminates when every right-hand side is non-negative, at which point the basis is both primal and dual feasible.',
    ],
  ],
  exam_cram_english: [
    ['Signs', '$\\ge$ constraint: multiply by $-1$, then add a slack. No artificial variables.'],
    ['Which method?', 'Bottom row $\\ge 0$ and some RHS $< 0$: use **dual** simplex.'],
    ['Leaving row', 'Most negative RHS leaves. Here $-6$, so $s_2$.'],
    [
      'Entering column',
      'Smallest $|Z\\text{ row} / \\text{pivot row}|$, **negative entries only**. $2/3 < 3$, so $x_2$.',
    ],
    ['After the pivot', 'Bottom row still $\\ge 0$? Good. Any RHS $< 0$? Go again. Here $s_1 = -2$.'],
    ['Stop', 'All RHS $\\ge 0$. Write the basis values as the answer.'],
  ],
  friend_hinglish: [
    [
      'Pehle signs palto',
      'Dono constraints mein "at least" ($\\ge$) hai, par table ko "at most" ($\\le$) chahiye. Dono ko $-1$ se multiply karo, sign palat jaata hai. Isliye agli table mein sab negative dikhta hai.',
    ],
    [
      'Pehli table padho',
      'Last column RHS dekho: $-4$ aur $-6$. RHS negative hai, matlab answer abhi allowed nahi hai. Bottom row theek hai, bas yahi column fix karna hai.',
    ],
    [
      'Kaun bahar jayega',
      'Yellow note hi poori trick hai: sabse negative RHS pehle bahar. $-6$, $-4$ se chhota hai, toh $s_2$ leave karega. Red arrow bhi usi row pe hai.',
    ],
    [
      'Kaun andar aayega',
      'Page 1 ki $s_2$ row pe wapas jao. Bottom row ko us row ke negative numbers se divide karo, sign ignore karke: $3/1 = 3$ aur $2/3$. Chhota wala jeeta, toh $x_2$ enter karega.',
    ],
    [
      'Nayi table check karo',
      '$s_2$ ki jagah ab $x_2$ hai aur RHS $2$ hai. Woh row fix ho gayi. Par $s_1$ mein abhi bhi $-2$ hai, toh kaam baaki hai.',
    ],
    [
      'Kab rukna hai',
      'Same cheez dobara: $s_1$ bahar, $x_1$ andar. Jab RHS column mein koi bhi number zero se neeche na ho, tab ruk jao.',
    ],
  ],
};

function makeSteps(key) {
  const language = key.endsWith('hinglish') ? 'hinglish' : 'english';
  return TEXT[key].map(([title, explanation], index) => {
    const { primary, deps } = LAYOUT[index];
    const block = BLOCKS[primary];
    const refs = deps.map((id) => ({
      page_number: BLOCKS[id].page_number,
      block_id: id,
      box: BLOCKS[id].box,
      label: BLOCKS[id].brief_content,
    }));
    return {
      step_number: index + 1,
      title,
      page_number: block.page_number,
      primary_boxes: [block.box],
      primary_block_ids: [primary],
      dependency_block_ids: deps,
      dependency_boxes: refs.filter((r) => r.page_number === block.page_number).map((r) => r.box),
      dependency_refs: refs,
      spatial_cue: CUES[language][index],
      visual_callout: '',
      explanation,
      why_this_matters: '',
    };
  });
}

export const DEMO_WALKTHROUGHS = Object.fromEntries(
  Object.keys(TEXT).map((key) => [key, makeSteps(key)]),
);

export const DEMO_ANSWERS = {
  P1_B1: {
    question: 'What is this page about?',
    answer:
      'Solving a minimisation problem with the dual simplex method. This page sets up the first table and picks the row to pivot on.',
  },
  P1_B2: {
    question: 'Why multiply by -1 here?',
    answer:
      'The table needs "at most" rules. Multiplying $2x_1 + x_2 \\ge 4$ by $-1$ gives $-2x_1 - x_2 \\le -4$, which is the first row of the table below.',
    see: 'P1_B3',
  },
  P1_B3: {
    question: 'Which variable leaves, and why?',
    answer:
      '$s_2$ leaves. Its RHS is $-6$, the most negative value in the last column. The yellow note underneath states the rule.',
    see: 'P1_B4',
  },
  P1_B4: {
    question: 'Why the most negative one?',
    answer:
      'It is the rule that is broken the most, so fixing it first usually takes fewer steps. Any negative row would still work.',
    see: 'P1_B3',
  },
  P1_B5: {
    question: 'What is this arrow pointing at?',
    answer: 'The $-6$ in the $s_2$ row. That is the pivot row, the one that leaves the basis.',
    see: 'P1_B3',
  },
  P2_B1: {
    question: 'How does this page follow from page 1?',
    answer:
      'Page 1 chose the row that leaves ($s_2$). This page chooses the column that enters, then updates the table.',
    see: 'P1_B4',
  },
  P2_B2: {
    question: 'Where do 3 and 2/3 come from?',
    answer:
      'From the table on page 1. Take the bottom row ($3$ and $2$) and divide by the $s_2$ row ($-1$ and $-3$), ignoring signs.',
    see: 'P1_B3',
  },
  P2_B3: {
    question: 'Why is s1 still not okay?',
    answer:
      'Its RHS is $-2$. Every value in that column has to be zero or more, so one more pivot is needed.',
    see: 'P2_B4',
  },
  P2_B4: {
    question: 'What is the final answer?',
    answer:
      'These notes stop one pivot early. Finishing it gives $x_1 = 6/5$, $x_2 = 8/5$ and $Z = 34/5$.',
    see: 'P2_B3',
  },
};

export function demoBlock(blockId) {
  return BLOCKS[blockId] || null;
}
