/**
 * Pure tokenizer splitting explanation text into plain text and KaTeX math segments.
 * Supports $$...$$, \[...\], \(...\), and $...$ while ignoring escaped \$ and
 * lone currency symbols like "$10" so prose never breaks or executes untrusted HTML.
 */
export function parseMathSegments(input) {
  const text = typeof input === 'string' ? input : '';
  if (!text) return [];

  const segments = [];
  let buffer = '';
  let i = 0;

  const flushBuffer = () => {
    if (buffer) {
      segments.push({ type: 'text', value: buffer });
      buffer = '';
    }
  };

  while (i < text.length) {
    // Escaped dollar sign -> literal '$'
    if (text[i] === '\\' && text[i + 1] === '$') {
      buffer += '$';
      i += 2;
      continue;
    }

    // Display math: $$...$$
    if (text[i] === '$' && text[i + 1] === '$') {
      const end = text.indexOf('$$', i + 2);
      if (end !== -1) {
        const expr = text.slice(i + 2, end).trim();
        if (expr) {
          flushBuffer();
          segments.push({ type: 'display', value: expr });
          i = end + 2;
          continue;
        }
      }
      buffer += '$$';
      i += 2;
      continue;
    }

    // Display math: \[...\]
    if (text[i] === '\\' && text[i + 1] === '[') {
      const end = text.indexOf('\\]', i + 2);
      if (end !== -1) {
        const expr = text.slice(i + 2, end).trim();
        if (expr) {
          flushBuffer();
          segments.push({ type: 'display', value: expr });
          i = end + 2;
          continue;
        }
      }
    }

    // Inline math: \(...\)
    if (text[i] === '\\' && text[i + 1] === '(') {
      const end = text.indexOf('\\)', i + 2);
      if (end !== -1) {
        const expr = text.slice(i + 2, end).trim();
        if (expr) {
          flushBuffer();
          segments.push({ type: 'inline', value: expr });
          i = end + 2;
          continue;
        }
      }
    }

    // Inline math: $...$ (avoid matching currency like "$5 and $10")
    if (text[i] === '$') {
      const nextChar = text[i + 1];
      if (nextChar && !/\s/.test(nextChar) && nextChar !== '$') {
        let end = i + 1;
        while (end < text.length) {
          if (text[end] === '\\' && end + 1 < text.length) {
            end += 2;
            continue;
          }
          if (text[end] === '\n') {
            end = -1;
            break;
          }
          if (text[end] === '$') {
            break;
          }
          end += 1;
        }
        if (end !== -1 && end < text.length && end > i + 1) {
          const expr = text.slice(i + 1, end);
          const prevBeforeEnd = expr[expr.length - 1];
          const afterEnd = text[end + 1] || '';
          const looksLikeCurrencyPair =
            /^\d+(?:\.\d+)?\s+(?:and|or|to|for|per|each|only|total|is|was)\b/i.test(expr) &&
            !/[=+\-*/^_\\]/.test(expr);
          if (!/\s/.test(prevBeforeEnd) && !/\d/.test(afterEnd) && !looksLikeCurrencyPair) {
            flushBuffer();
            segments.push({ type: 'inline', value: expr.trim() });
            i = end + 1;
            continue;
          }
        }
      }
    }

    buffer += text[i];
    i += 1;
  }

  flushBuffer();
  return segments;
}

/**
 * Split a plain text fragment into plain, **bold**, and `code` tokens
 * without creating raw HTML strings.
 */
export function parseInlineFormatting(text) {
  if (!text) return [];
  const tokens = [];
  const pattern = /(\*\*[^*\n]+\*\*|`[^`\n]+`)/g;
  let lastIndex = 0;
  let match;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      tokens.push({ type: 'text', value: text.slice(lastIndex, match.index) });
    }
    const raw = match[0];
    if (raw.startsWith('**')) {
      tokens.push({ type: 'bold', value: raw.slice(2, -2) });
    } else {
      tokens.push({ type: 'code', value: raw.slice(1, -1) });
    }
    lastIndex = pattern.lastIndex;
  }

  if (lastIndex < text.length) {
    tokens.push({ type: 'text', value: text.slice(lastIndex) });
  }
  return tokens;
}
