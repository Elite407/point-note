import { Fragment, useMemo } from 'react';
import katex from 'katex';
import { parseInlineFormatting, parseMathSegments } from '../utils/math.js';

function renderSafeKatex(expression, displayMode) {
  return katex.renderToString(expression, {
    displayMode,
    throwOnError: false,
    strict: 'ignore',
    trust: false,
    output: 'htmlAndMathml',
  });
}

function PlainTextRuns({ text }) {
  const lines = text.split('\n');
  return lines.map((line, lineIdx) => {
    const tokens = parseInlineFormatting(line);
    return (
      <Fragment key={`ln-${lineIdx}`}>
        {lineIdx > 0 && <br />}
        {tokens.map((tok, tokIdx) => {
          if (tok.type === 'bold') {
            return (
              <strong key={`tk-${tokIdx}`} className="font-semibold text-slate-900">
                {tok.value}
              </strong>
            );
          }
          if (tok.type === 'code') {
            return (
              <code
                key={`tk-${tokIdx}`}
                className="rounded bg-slate-100 px-1 py-0.5 font-mono text-[11px] text-indigo-700"
              >
                {tok.value}
              </code>
            );
          }
          return <Fragment key={`tk-${tokIdx}`}>{tok.value}</Fragment>;
        })}
      </Fragment>
    );
  });
}

/**
 * Safely renders tutor prose with inline/display KaTeX math (`trust: false`)
 * plus lightweight **bold** and `code` formatting as pure React elements.
 */
export default function MathText({ text, className = '' }) {
  const segments = useMemo(() => parseMathSegments(text), [text]);

  if (!segments.length) return null;

  return (
    <div className={className}>
      {segments.map((seg, idx) => {
        if (seg.type === 'display') {
          const html = renderSafeKatex(seg.value, true);
          return (
            <div
              key={`math-d-${idx}`}
              className="my-2 overflow-x-auto rounded-lg bg-slate-50 px-2.5 py-2 text-slate-900 ring-1 ring-slate-200/70"
              dangerouslySetInnerHTML={{ __html: html }}
            />
          );
        }
        if (seg.type === 'inline') {
          const html = renderSafeKatex(seg.value, false);
          return (
            <span
              key={`math-i-${idx}`}
              className="inline-block max-w-full align-baseline overflow-x-auto"
              dangerouslySetInnerHTML={{ __html: html }}
            />
          );
        }
        return <PlainTextRuns key={`txt-${idx}`} text={seg.value} />;
      })}
    </div>
  );
}
