import { driver, type Driver, type DriveStep } from 'driver.js';
import 'driver.js/dist/driver.css';
import './tour.css';
import { t } from '@/i18n';
import { TOURS, type TourId, type TourStep } from './tours';

let active: { id: TourId; driver: Driver } | null = null;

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

export const isTourRunning = () => active !== null;

/** End the running tour without counting it as seen (the page was left). */
export function stopTour() {
  const current = active;
  active = null;
  current?.driver.destroy();
}

interface RunOptions {
  /** Started on its own: the first bubble offers to switch tours off for good */
  auto?: boolean;
  /** The tour ended, finished or skipped */
  onEnd?: () => void;
  /** "Don't show tours" in the first bubble */
  onTurnOff?: () => void;
}

/** Start a page tour. Returns false when the page shows none of its elements. */
export function runTour(id: TourId, options: RunOptions = {}): boolean {
  stopTour();
  const found = availableSteps(id);
  if (found.length === 0) return false;

  const text = (key: string) => t(`gv.tours.${id}.${key}`);
  const steps: DriveStep[] = found.map(({ step, el }, index) => ({
    element: el,
    advanceOn: step.action ? 'click' : undefined,
    popover: {
      // No "Back" on the first bubble; an action step goes on with the click, not with "Next"
      showButtons: [...(index > 0 ? (['previous'] as const) : []), ...(step.action ? [] : (['next'] as const)), 'close'],
      title: text(`${step.key}_title`),
      description: text(`${step.key}_text`),
      side: step.side,
      align: 'start',
      instruction: step.action ? text(`${step.key}_do`) : undefined,
    },
  }));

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
    showProgress: steps.length > 1,
    progressText: t('gv.tours.progress', { current: '{{current}}', total: '{{total}}' }),
    nextBtnText: t('gv.tours.next'),
    prevBtnText: t('gv.tours.back'),
    doneBtnText: t('gv.tours.done'),
    closeBtnLabel: t('gv.tours.skip'),
    onPopoverRender: (popover, { index }) => {
      // Skipping is always one visible click away, not only the small ×
      const skip = document.createElement('button');
      skip.type = 'button';
      skip.className = 'gl-tour-skip';
      skip.textContent = t('gv.tours.skip');
      skip.addEventListener('click', () => instance.destroy());
      popover.footer.prepend(skip);
      if (index === 0 && options.auto) {
        const off = document.createElement('button');
        off.type = 'button';
        off.className = 'gl-tour-off';
        off.textContent = t('gv.tours.turn_off');
        off.addEventListener('click', () => {
          options.onTurnOff?.();
          instance.destroy();
        });
        popover.wrapper.insertBefore(off, popover.footer);
      }
    },
    onDestroyed: () => {
      if (active?.driver !== instance) return;
      active = null;
      options.onEnd?.();
    },
  });
  active = { id, driver: instance };
  instance.drive();
  return true;
}
