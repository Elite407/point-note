import { AlertTriangle, FileText } from 'lucide-react';

export default function PageStrip({ pages = [], activePageNumber = 1, onSelectPage }) {
  if (!pages.length) {
    return (
      <div className="h-14 shrink-0 border-t border-slate-200 bg-white px-4 flex items-center justify-between text-xs text-slate-500">
        <div className="flex items-center gap-2">
          <FileText className="h-3.5 w-3.5 text-slate-400" />
          <span>Supports handwritten photos (JPG/PNG), lecture PDFs, and PPT/PPTX decks</span>
        </div>
        <span className="hidden sm:inline font-medium text-slate-400">
          Stage 1 → 5 Grounded Spatial Pipeline
        </span>
      </div>
    );
  }

  return (
    <div className="h-20 shrink-0 border-t border-slate-200 bg-white px-4 flex items-center gap-2.5 overflow-x-auto">
      {pages.map((page) => {
        const isActive = page.page_number === activePageNumber;
        return (
          <button
            key={page.page_number}
            type="button"
            aria-current={isActive ? 'page' : undefined}
            onClick={() => onSelectPage?.(page.page_number)}
            className={`group relative shrink-0 flex items-center gap-2.5 rounded-lg border p-1.5 pr-3 text-left transition-all cursor-pointer ${
              isActive
                ? 'border-indigo-500 bg-indigo-50/70 ring-2 ring-indigo-500/20'
                : 'border-slate-200 bg-slate-50/70 hover:border-slate-300 hover:bg-white'
            }`}
          >
            <div className="h-12 w-10 rounded bg-slate-200 overflow-hidden border border-slate-200 shrink-0 flex items-center justify-center">
              <img
                src={page.display_url}
                alt={`Page ${page.page_number}`}
                className="h-full w-full object-cover"
              />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-1">
                <span
                  className={`text-xs font-semibold ${
                    isActive ? 'text-indigo-900' : 'text-slate-700'
                  }`}
                >
                  Page {page.page_number}
                </span>
                {page.is_blurry && (
                  <span
                    title="Low sharpness detected in Stage 1"
                    className="inline-flex items-center"
                  >
                    <AlertTriangle className="h-3 w-3 text-amber-500" aria-hidden="true" />
                    <span className="sr-only">Low sharpness detected in Stage 1</span>
                  </span>
                )}
              </div>
              <p className="text-[11px] text-slate-500">
                {page.blocks?.length || 0} blocks · {Math.round((page.ink_coverage || 0) * 100)}%
              </p>
            </div>
          </button>
        );
      })}
    </div>
  );
}
