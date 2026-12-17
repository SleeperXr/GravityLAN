/** The look Input and Textarea share: border, surface, text, hover/focus ring, disabled and invalid states. */
export const FIELD_CLASSES = [
  'w-full rounded-md border border-field-line bg-sunken px-3 text-sm text-fg placeholder:text-fg-subtle transition-colors',
  'hover:border-fg-subtle focus:border-info focus:outline-none focus-visible:outline-none focus:ring-2 focus:ring-info/25',
  'disabled:cursor-not-allowed disabled:opacity-60 aria-[invalid=true]:border-danger',
];
