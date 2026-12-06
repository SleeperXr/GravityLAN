import { afterEach, describe, expect, it, vi } from 'vitest';
import gravityDE from '@/locales/de.json';
import gravityEN from '@/locales/en.json';
import { availableSteps, findTarget } from './runTour';
import { isDue, parseTourState, TOURS, type TourId } from './tours';

vi.mock('driver.js', () => ({ driver: vi.fn() }));

describe('tour state', () => {
  it('reads what the backend stores and drops the rest', () => {
    expect(parseTourState(undefined)).toEqual({ off: false, seen: {} });
    expect(parseTourState('not json')).toEqual({ off: false, seen: {} });
    expect(parseTourState('{"off": true, "seen": {"dashboard": 1, "Bad": 2, "health": "1", "logs": -1}}')).toEqual({
      off: true,
      seen: { dashboard: 1 },
    });
  });

  it('is due until its current version was seen, and never while tours are off', () => {
    const id: TourId = 'dashboard';
    expect(isDue({ off: false, seen: {} }, id)).toBe(true);
    expect(isDue({ off: false, seen: { dashboard: TOURS[id].version } }, id)).toBe(false);
    expect(isDue({ off: false, seen: { dashboard: TOURS[id].version - 1 } }, id)).toBe(true);
    expect(isDue({ off: true, seen: {} }, id)).toBe(false);
  });
});

describe('tour texts', () => {
  it.each([
    ['de', gravityDE],
    ['en', gravityEN],
  ])('every step has a title and text in %s', (_lang, locale) => {
    const texts = (locale as unknown as { gv: { tours: Record<string, Record<string, string>> } }).gv.tours;
    for (const tour of Object.values(TOURS)) {
      for (const step of tour.steps) {
        expect(texts[tour.id]?.[`${step.key}_title`], `${tour.id}.${step.key}_title`).toBeTruthy();
        expect(texts[tour.id]?.[`${step.key}_text`], `${tour.id}.${step.key}_text`).toBeTruthy();
        if (step.action) expect(texts[tour.id]?.[`${step.key}_do`], `${tour.id}.${step.key}_do`).toBeTruthy();
      }
    }
  });
});

describe('finding step targets', () => {
  afterEach(() => {
    document.body.innerHTML = '';
    vi.restoreAllMocks();
  });

  /** jsdom lays nothing out: elements marked `data-hidden` count as not shown */
  function layout() {
    vi.spyOn(HTMLElement.prototype, 'getClientRects').mockImplementation(function (this: HTMLElement) {
      return (this.hasAttribute('data-hidden') ? [] : [{}]) as unknown as DOMRectList;
    });
  }

  it('leaves out steps whose element the page does not show', () => {
    layout();
    document.body.innerHTML = `
      <div data-tour="dashboard-pulse"></div>
      <div data-tour="dashboard-orbit" data-hidden></div>
      <button data-tour="dashboard-scan"></button>`;
    expect(availableSteps('dashboard').map(({ step }) => step.key)).toEqual(['pulse', 'scan']);
  });

  it('takes the first visible of several targets, and an inner part of a marked element', () => {
    layout();
    document.body.innerHTML = `
      <table><tr data-tour="health-table" data-hidden><td></td></tr></table>
      <ul><li data-tour="health-cards" id="card"></li></ul>
      <div data-tour="logs-tabs"><div role="tablist" id="list"></div></div>`;
    expect(findTarget(TOURS.health.steps.find((s) => s.key === 'list')!)?.id).toBe('card');
    expect(findTarget(TOURS.logs.steps.find((s) => s.key === 'tabs')!)?.id).toBe('list');
  });
});

describe('tour and dialogs', () => {
  it('does not take its own bubble for an app dialog', async () => {
    const { driver } = await import('driver.js');
    vi.spyOn(HTMLElement.prototype, 'getClientRects').mockReturnValue([{}] as unknown as DOMRectList);
    const destroy = vi.fn();
    vi.mocked(driver).mockReturnValue({ drive: vi.fn(), destroy, getActiveStep: () => ({}) } as never);
    const { runTour, isTourRunning, stopTour } = await import('./runTour');
    document.body.innerHTML = '<div data-tour="logs-level"></div>';
    expect(runTour('logs')).toBe(true);

    const bubble = document.createElement('div');
    bubble.className = 'driver-popover';
    bubble.setAttribute('role', 'dialog');
    document.body.append(bubble);
    await Promise.resolve();
    expect(isTourRunning()).toBe(true);

    // An app dialog opening ends the tour (without the onEnd that marks it seen)
    const sheet = document.createElement('div');
    sheet.setAttribute('role', 'dialog');
    document.body.append(sheet);
    await Promise.resolve();
    expect(isTourRunning()).toBe(false);
    expect(destroy).toHaveBeenCalled();
    stopTour();
  });
});

describe('action steps', () => {
  afterEach(() => {
    document.body.innerHTML = '';
    vi.restoreAllMocks();
  });

  it('wait for a click only where a click can happen', async () => {
    const { driver } = await import('driver.js');
    vi.spyOn(HTMLElement.prototype, 'getClientRects').mockReturnValue([{}] as unknown as DOMRectList);
    let steps: { advanceOn?: unknown; popover?: { showButtons?: string[] } }[] = [];
    vi.mocked(driver).mockImplementation(((config: { steps: typeof steps }) => {
      steps = config.steps;
      return { drive: vi.fn(), destroy: vi.fn(), getActiveStep: () => undefined };
    }) as never);
    const { runTour, stopTour } = await import('./runTour');

    // A running scan disables the button: the step offers "Next" instead
    document.body.innerHTML = '<button data-tour="dashboard-scan" disabled></button>';
    runTour('dashboard');
    expect(steps[0].advanceOn).toBeUndefined();
    expect(steps[0].popover?.showButtons).toContain('next');

    document.body.innerHTML = '<button data-tour="dashboard-scan"></button>';
    runTour('dashboard');
    expect(steps[0].advanceOn).toBe('click');
    // "Next" stays, in case the button is disabled while the step is open (a scan starts)
    expect(steps[0].popover?.showButtons).toContain('next');

    // An empty subnet: only the grid itself, no tile to click
    document.body.innerHTML = '<div data-tour="network-tiles"></div>';
    runTour('network');
    expect(steps[0].advanceOn).toBeUndefined();
    expect(steps[0].popover?.showButtons).toContain('next');
    stopTour();
  });
});
