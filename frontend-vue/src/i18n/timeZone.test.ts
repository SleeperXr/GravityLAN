import { afterEach, describe, expect, it, vi } from 'vitest';
import { formatDateTime, setLocale } from './index';
import { activeTimeZone, browserTimeZone, setTimeZone, timeZoneNames, timeZonePreference, toDate, utcOffsetLabel } from './timeZone';

const moment = new Date('2026-11-15T08:45:36Z');
const clock = () => formatDateTime(moment, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });

describe('time zone', () => {
  afterEach(() => {
    setTimeZone('');
    vi.unstubAllEnvs();
  });

  it('shows every time in the chosen zone, whatever zone the server or browser has', () => {
    setLocale('de');
    setTimeZone('Europe/Berlin');
    expect(clock()).toBe('09:45');
    setTimeZone('America/New_York');
    expect(clock()).toBe('03:45');
    setTimeZone('Asia/Kolkata');
    expect(clock()).toBe('14:15');
    setTimeZone('UTC');
    expect(clock()).toBe('08:45');
  });

  it('reads API times without a zone as UTC, not as the time of the browser', () => {
    vi.stubEnv('TZ', 'Europe/Berlin');
    const utc = Date.UTC(2026, 11, 22, 20, 21, 23);
    for (const value of ['2026-12-22T20:21:23', '2026-12-22 20:21:23', '2026-12-22T20:21:23Z', '2026-12-22T21:21:23+01:00']) {
      expect(toDate(value).getTime()).toBe(utc);
    }
    expect(toDate('2026-12-22T20:21:23.424462').getTime()).toBe(utc + 424);
    setLocale('de');
    setTimeZone('Europe/Berlin');
    expect(formatDateTime('2026-12-22T20:21:23', { timeStyle: 'medium' })).toBe('21:21:23');
  });

  it('follows the browser until a zone is chosen, and remembers the choice', () => {
    expect(activeTimeZone()).toBe(browserTimeZone());
    setTimeZone('Australia/Sydney');
    expect(localStorage.getItem('gravitylan_timezone')).toBe('Australia/Sydney');
    setTimeZone('');
    expect(localStorage.getItem('gravitylan_timezone')).toBeNull();
    expect(activeTimeZone()).toBe(browserTimeZone());
  });

  it('ignores a zone the browser does not know instead of breaking every date', () => {
    setTimeZone('Mars/Olympus_Mons');
    expect(timeZonePreference.value).toBe('');
    expect(() => clock()).not.toThrow();
  });

  it('lists UTC first and labels offsets with summer time', () => {
    expect(timeZoneNames()[0]).toBe('UTC');
    expect(utcOffsetLabel('Europe/Berlin', new Date('2026-01-15T12:00:00Z'))).toBe('UTC+01:00');
    expect(utcOffsetLabel('Europe/Berlin', new Date('2026-07-15T12:00:00Z'))).toBe('UTC+02:00');
    expect(utcOffsetLabel('UTC')).toBe('UTC+00:00');
  });
});
