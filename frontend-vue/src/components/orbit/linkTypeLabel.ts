import { t } from '@/i18n';

/** How a stored link type reads in the UI: Fiber and Virtual are translated, speeds and WLAN stay as they are. */
export function linkTypeLabel(type: string): string {
  if (type === 'Fiber') return t('gv.link_types.fiber');
  if (type === 'Virtual') return t('gv.link_types.virtual');
  return type;
}
