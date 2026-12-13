/**
 * i18n for GravityUI. src/locales/base/*.json started as the React UI's translation files; keys
 * added for GravityUI live under `gv.*` in src/locales/*.json. The language choice is shared with
 * the React UI (localStorage key `i18nextLng`).
 */
import i18next, { type TOptions } from 'i18next';
import LanguageDetector from 'i18next-browser-languagedetector';
import { computed, ref } from 'vue';
import translationDE from '@/locales/base/de.json';
import translationEN from '@/locales/base/en.json';
import gravityDE from '@/locales/de.json';
import gravityEN from '@/locales/en.json';
import { activeTimeZone } from './timeZone';

export type Locale = 'de' | 'en';

void i18next.use(LanguageDetector).init({
  resources: {
    en: { translation: { ...translationEN, ...gravityEN } },
    de: { translation: { ...translationDE, ...gravityDE } },
  },
  fallbackLng: 'en',
  interpolation: { escapeValue: false },
  initAsync: false,
});

const current = ref(i18next.resolvedLanguage ?? i18next.language ?? 'en');
i18next.on('languageChanged', (lng) => {
  current.value = lng;
  document.documentElement.lang = normalize(lng);
});
document.documentElement.lang = normalize(current.value);

function normalize(lng: string): Locale {
  return lng.toLowerCase().startsWith('de') ? 'de' : 'en';
}

/** Translate a key. Reads the reactive locale, so templates re-render on a language switch. */
export function t(key: string, options?: TOptions): string {
  void current.value;
  return i18next.t(key, options) as string;
}

export const locale = computed<Locale>(() => normalize(current.value));

export function setLocale(next: Locale) {
  void i18next.changeLanguage(next);
}

/** Locale-aware number/date formatting for the active language. */
export function formatNumber(value: number, options?: Intl.NumberFormatOptions): string {
  return new Intl.NumberFormat(locale.value === 'de' ? 'de-DE' : 'en-US', options).format(value);
}

/** Dates and times in the chosen time zone (Settings → Language & appearance), the browser's by default. */
// Building an Intl.DateTimeFormat costs about 100 times as much as using one; lists that format a
// time per row (the live log: two per line, on every new line) made that most of their render time
const dateFormats = new Map<string, Intl.DateTimeFormat>();

export function formatDateTime(value: string | number | Date, options?: Intl.DateTimeFormatOptions): string {
  const date = value instanceof Date ? value : new Date(value);
  const opts = options ?? { dateStyle: 'medium', timeStyle: 'short' };
  const tag = locale.value === 'de' ? 'de-DE' : 'en-US';
  const zone = activeTimeZone();
  const key = `${tag}|${zone}|${JSON.stringify(opts)}`;
  let format = dateFormats.get(key);
  if (!format) {
    format = new Intl.DateTimeFormat(tag, { timeZone: zone, ...opts });
    dateFormats.set(key, format);
  }
  return format.format(date);
}

export { i18next };
