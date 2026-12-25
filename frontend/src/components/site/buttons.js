const BASE =
  'inline-flex items-center justify-center gap-2 rounded-lg px-5 py-2.5 text-sm font-semibold transition-colors cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-pen disabled:opacity-50 disabled:cursor-not-allowed';

export const primaryButton = `${BASE} bg-pen text-white hover:bg-pen-dark`;
export const secondaryButton = `${BASE} border border-ink/20 bg-white text-ink hover:border-ink/50`;
