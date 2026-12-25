import { useEffect, useRef } from 'react';

/** Opens a native <dialog> on mount, which handles focus, Escape and the backdrop. */
export default function useModal() {
  const ref = useRef(null);
  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
    return () => dialog?.close();
  }, []);
  return ref;
}
