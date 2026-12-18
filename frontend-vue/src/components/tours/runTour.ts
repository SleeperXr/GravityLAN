import { driver, type Driver, type DriveStep } from 'driver.js';
import 'driver.js/dist/driver.css';
import './tour.css';
import { t } from '@/i18n';
import { TOURS, type TourId, type TourStep } from './tours';

let active: { id: TourId; driver: Driver; watcher: MutationObserver } | null = null;

/** An open dialog of the app (the tour's own bubble is a role=dialog too) */
const DIALOG = ':is([role="dialog"], [role="alertdialog"]):not(.driver-popover)';

/** The first element for a step that is on the page and visible right now. */
export function findTarget(step: TourStep, root: ParentNode = document): HTMLElement | null {
  for (const target of step.target.split('|')) {
    // "name rest": the element matching `rest` inside the one marked `name` (a component's inner part)
    const [name, ...inner] = target.split(' ');
    const selector = [`[data-tour="${name}"]`, ...inner].join(' ');
    for (const el of root.querySelectorAll<HTMLElement>(selector)) {
      if (el.getClientRects().length > 0) return el;
    }
  }
  return null;
}

/** The steps of a tour whose elements the page shows right now, in order. */
export function availableSteps(id: TourId, root: ParentNode = document) {
  return TOURS[id].steps.flatMap((step) => {
    const el = findTarget(step, root);
    return el ? [{ step, el }] : [];
  });
}

/** Whether a click on this element can happen at all (a running scan disables its button) */
function clickable(el: HTMLElement) {
  if (el.matches(':disabled, [aria-disabled="true"]')) return false;
  return el.matches('button, a[href], [role="button"], [aria-haspopup], tr, li');
}

export const isTourRunning = () => active !== null;

/** End the running tour without counting it as seen (the page was left). */
export function stopTour() {
  const current = active;
  active = null;
  current?.watcher.disconnect();
  current?.driver.destroy();
}

interface RunOptions {
  /** Started on its own: the first bubble offers to switch tours off for good */
  auto?: boolean;
  /** The tour ended, finished or skipped; `complete` when the page showed every step */
  onEnd?: (complete: boolean) => void;
  /** "Don't show tours" in the first bubble */
  onTurnOff?: () => void;
}

/** One bubble of the tour. */
function toDriveStep(id: TourId, step: TourStep, el: HTMLElement, index: number): DriveStep {
  const text = (key: string) => t(`gv.tours.${id}.${key}`);
  // An action step goes on with the click it asks for, where one is possible. "Next" stays
  // in every bubble: the page can change under a running step (a scan starts and disables
  // its button, a filter empties the list, another subnet has no tiles), and no step may
  // become a dead end.
  const action = !!step.action && clickable(el);
  return {
    // Looked up again when the step starts: a filter meanwhile may have replaced the element
    element: () => findTarget(step) ?? el,
    advanceOn: action ? 'click' : undefined,
    popover: {
      // No "Back" on the first bubble
      showButtons: [...(index > 0 ? (['previous'] as const) : []), 'next', 'close'],
      title: text(`${step.key}_title`),
      description: text(`${step.key}_text`),
      side: step.side,
      align: 'start',
      instruction: action ? text(`${step.key}_do`) : undefined,
    },
  };
}

function tourButton(className: string, label: string, onClick: () => void): HTMLButtonElement {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = className;
  button.textContent = label;
  button.addEventListener('click', onClick);
  return button;
}

/** Start a page tour. Returns false when the page shows none of its elements. */
export function runTour(id: TourId, options: RunOptions = {}): boolean {
  stopTour();
  const found = availableSteps(id);
  if (found.length === 0) return false;

  const complete = found.length === TOURS[id].steps.length;
  const steps: DriveStep[] = found.map(({ step, el }, index) => toDriveStep(id, step, el, index));

  const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
  const instance = driver({
    steps,
    animate: !reduceMotion,
    smoothScroll: !reduceMotion,
    overlayOpacity: 0.55,
    stagePadding: 6,
    stageRadius: 10,
    popoverOffset: 12,
    popoverClass: 'gl-tour',
    overlayClickBehavior: 'none',
    // The page stays usable under the spotlight: a click anywhere still works, and so do popups
    // the tour does not know about (a password manager's save prompt, the browser's own menus).
    // Without this driver.js blocks every click outside the bubble until the tour ends.
    allowPageInteraction: true,
    showProgress: steps.length > 1,
    progressText: t('gv.tours.progress', { current: '{{current}}', total: '{{total}}' }),
    nextBtnText: t('gv.tours.next'),
    prevBtnText: t('gv.tours.back'),
    doneBtnText: t('gv.tours.done'),
    closeBtnLabel: t('gv.tours.skip'),
    onPopoverRender: (popover, { index }) => {
      // Skipping is always one visible click away, not only the small ×
      popover.footer.prepend(tourButton('gl-tour-skip', t('gv.tours.skip'), () => instance.destroy()));
      if (index === 0 && options.auto) {
        const off = tourButton('gl-tour-off', t('gv.tours.turn_off'), () => {
          options.onTurnOff?.();
          instance.destroy();
        });
        popover.wrapper.insertBefore(off, popover.footer);
      }
    },
    onDestroyed: () => {
      if (active?.driver !== instance) return;
      active.watcher.disconnect();
      active = null;
      options.onEnd?.(complete);
    },
  });
  // A dialog or sheet opened meanwhile (a device, the scan dialog) takes over: the tour steps
  // aside without counting as seen, so it comes back on the next visit
  const watcher = new MutationObserver(() => {
    if (active?.driver !== instance || !document.querySelector(DIALOG)) return;
    // The click an action step asked for (Scan, a device row, a tile) often opens one: that is
    // the tour done, not interrupted
    if (instance.getActiveStep()?.advanceOn) instance.destroy();
    else stopTour();
  });
  watcher.observe(document.body, { childList: true, subtree: true });
  active = { id, driver: instance, watcher };
  instance.drive();
  return true;
}
