const STYLES = {
  error: 'border-red-300 bg-red-50 text-red-900',
  success: 'border-emerald-300 bg-emerald-50 text-emerald-900',
  info: 'border-amber-400 bg-amber-50 text-amber-950',
};

export default function Notice({ kind = 'info', className = '', children }) {
  if (!children) return null;
  return (
    <div
      role={kind === 'error' ? 'alert' : 'status'}
      className={`rounded-lg border p-3.5 text-sm leading-relaxed ${STYLES[kind]} ${className}`}
    >
      {children}
    </div>
  );
}
