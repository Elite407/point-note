import { useId } from 'react';

export default function Field({ label, hint, ...inputProps }) {
  const id = useId();
  return (
    <div>
      <label htmlFor={id} className="block text-sm font-semibold text-ink">
        {label}
      </label>
      <input
        id={id}
        aria-describedby={hint ? `${id}-hint` : undefined}
        className="mt-1.5 w-full rounded-lg border border-ink/25 bg-white px-3.5 py-2.5 text-base text-ink focus:border-pen focus:outline-2 focus:outline-pen/40"
        {...inputProps}
      />
      {hint && (
        <p id={`${id}-hint`} className="mt-1.5 text-sm text-ink-soft">
          {hint}
        </p>
      )}
    </div>
  );
}
