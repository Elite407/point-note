/** Only allow a same-site path as the "where to go after login" target. */
export function safeNextPath(raw, fallback = '/library') {
  if (typeof raw !== 'string' || !raw.startsWith('/') || /^\/[/\\]/.test(raw)) return fallback;
  if (/[\\\s]/.test(raw)) return fallback;
  return raw;
}
