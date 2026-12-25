import { useEffect, useRef, useState } from 'react';

const SCRIPT_URL = 'https://accounts.google.com/gsi/client';
let scriptPromise = null;

function loadGoogleScript() {
  if (window.google?.accounts?.id) return Promise.resolve();
  scriptPromise ??= new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = SCRIPT_URL;
    script.async = true;
    script.onload = resolve;
    script.onerror = () => {
      scriptPromise = null;
      script.remove();
      reject(new Error('Google sign-in could not load.'));
    };
    document.head.append(script);
  });
  return scriptPromise;
}

/** Google's own sign-in button. `onCredential` receives the ID token. */
export default function GoogleButton({ clientId, onCredential }) {
  const slotRef = useRef(null);
  const callbackRef = useRef(onCredential);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    callbackRef.current = onCredential;
  }, [onCredential]);

  useEffect(() => {
    let active = true;
    loadGoogleScript()
      .then(() => {
        if (!active || !slotRef.current) return;
        window.google.accounts.id.initialize({
          client_id: clientId,
          callback: (response) => callbackRef.current(response.credential),
        });
        window.google.accounts.id.renderButton(slotRef.current, {
          theme: 'outline',
          size: 'large',
          text: 'continue_with',
          width: 320,
        });
      })
      .catch(() => active && setFailed(true));
    return () => {
      active = false;
    };
  }, [clientId]);

  if (failed) {
    return (
      <p className="text-sm text-ink-soft">
        Google sign-in could not load. An ad blocker may be stopping it.
      </p>
    );
  }
  return <div ref={slotRef} className="flex min-h-11 justify-center" />;
}
