import { describe, expect, it } from 'vitest';
import { countLevels, filterLogs, mergeLines, parseLogLine, parseLogMessage, parseLogTime } from './logModel';

const line = (level: string, msg: string, n = 1) => parseLogLine(`2026-10-22 21:07:01,123 [${level}] [-] app.scanner: ${msg}`, n);

describe('logModel', () => {
  it('splits a backend line into time, level, logger and message', () => {
    expect(parseLogLine('2026-10-22 21:07:01,123 [WARNING] [a1b2] app.api.agent: Token mismatch: x', 1)).toMatchObject({
      time: '2026-10-22 21:07:01,123', level: 'warning', correlationId: 'a1b2', logger: 'app.api.agent', message: 'Token mismatch: x',
    });
    expect(line('CRITICAL', 'boom').level).toBe('error');
    expect(line('INFO', 'ok').correlationId).toBeNull();
  });

  it('reads the UTC ISO time of the live log as a moment, so it can be shown in any zone', () => {
    // Regression: the time was shown as the server wrote it, an hour early for a viewer in Germany
    const parsed = parseLogLine('2026-11-15T08:45:36.123Z [INFO] [-] app.scanner.planner: Scan complete.', 1);
    expect(parsed).toMatchObject({ time: '2026-11-15T08:45:36.123Z', level: 'info', logger: 'app.scanner.planner', message: 'Scan complete.' });
    expect(parsed.date?.toISOString()).toBe('2026-11-15T08:45:36.123Z');
    expect(parseLogTime('2026-11-15 09:45:36,123+01:00')?.toISOString()).toBe('2026-11-15T08:45:36.123Z');
  });

  it('leaves a time without a zone undated rather than guessing', () => {
    expect(line('INFO', 'old backend').date).toBeNull();
  });

  it('keeps other lines raw and still spots their level', () => {
    expect(parseLogLine('Traceback (most recent call last):', 2)).toMatchObject({ time: null, level: null, message: 'Traceback (most recent call last):' });
    expect(parseLogLine('uvicorn [ERROR] bind failed', 3).level).toBe('error');
  });

  it('filters by minimum level and search text', () => {
    const lines = [line('INFO', 'scan started', 1), line('WARNING', 'slow host', 2), line('ERROR', 'scan failed', 3)];
    expect(filterLogs(lines, 'all', '').map((l) => l.id)).toEqual([1, 2, 3]);
    expect(filterLogs(lines, 'warning', '').map((l) => l.id)).toEqual([2, 3]);
    expect(filterLogs(lines, 'error', '').map((l) => l.id)).toEqual([3]);
    expect(filterLogs(lines, 'all', 'SCAN ').map((l) => l.id)).toEqual([1, 2, 3]);
    expect(filterLogs(lines, 'all', 'Slow').map((l) => l.id)).toEqual([2]);
    expect(countLevels(lines)).toEqual({ warning: 1, error: 1 });
  });

  it('reads the history the stream opens with as one message, and each new line after it', () => {
    expect(parseLogMessage('{"history":[{"seq":1,"line":"a"}],"more":true}')).toEqual({ kind: 'history', lines: [{ seq: 1, line: 'a' }], more: true, stream: null });
    expect(parseLogMessage('{"history":[],"more":false,"stream":"abc"}')).toMatchObject({ stream: 'abc' });
    expect(parseLogMessage('{"seq":7,"line":"b"}')).toEqual({ kind: 'line', line: { seq: 7, line: 'b' } });
    expect(parseLogMessage('2026-10-22 21:07:01,123 [INFO] [-] app: plain')).toBeNull();
    expect(parseLogMessage('{"other":1}')).toBeNull();
  });

  it('merges lines in time order without doubles, wherever they come from', () => {
    const raw = (seq: number) => ({ seq, line: `2026-11-15T08:45:${String(seq).padStart(2, '0')}.000Z [INFO] [-] app.x: line ${seq}` });
    let lines = mergeLines([], [raw(5), raw(6)]);
    // A live line that came in while the history was on its way, then the history overlapping it
    lines = mergeLines(lines, [raw(7)]);
    lines = mergeLines(lines, [raw(6), raw(7), raw(8)]);
    expect(lines.map((l) => l.id)).toEqual([5, 6, 7, 8]);
    // Older lines read on demand go before the oldest
    lines = mergeLines(lines, [raw(3), raw(4)]);
    expect(lines.map((l) => l.id)).toEqual([3, 4, 5, 6, 7, 8]);
    expect(lines[0].message).toBe('line 3');
    // Nothing new: the same list, so nothing re-renders
    expect(mergeLines(lines, [raw(4)])).toBe(lines);
  });
});
