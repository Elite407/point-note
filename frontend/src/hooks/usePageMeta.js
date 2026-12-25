import { useEffect } from 'react';

const DEFAULT_DESCRIPTION =
  'Upload handwritten notes, PDFs or slides. PointNote explains them one step at a time and points at the exact spot on the page.';

export default function usePageMeta(title, description = DEFAULT_DESCRIPTION) {
  useEffect(() => {
    document.title = title ? `${title} · PointNote` : 'PointNote: notes explained on the page';
    document.querySelector('meta[name="description"]')?.setAttribute('content', description);
  }, [title, description]);
}
