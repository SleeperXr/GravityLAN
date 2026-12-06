import { nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, watch, type WatchStopHandle } from 'vue';
import { useTours } from '@/stores/tours';
import { isTourRunning, runTour, stopTour } from '@/components/tours/runTour';
import type { TourId } from '@/components/tours/tours';

/** Short pause after the data arrived, so the page has settled before the spotlight moves in. */
const SETTLE_MS = 600;

/**
 * Start a page's tour on its first visit, once `ready()` says the page shows its real content
 * (not skeletons). Leaving the page ends a running tour without marking it seen.
 */
export function usePageTour(id: TourId, ready: () => boolean) {
  const tours = useTours();
  let timer: number | undefined;
  let stop: WatchStopHandle | undefined;

  function tryStart() {
    // Checked again after the pause: the page may have changed meanwhile (another tab, a refresh)
    if (!tours.isTourDue(id) || isTourRunning() || !ready()) return;
    // An open dialog or sheet comes first; the tour waits for the next visit
    if (document.querySelector('[role="dialog"], [role="alertdialog"]')) return;
    runTour(id, {
      auto: true,
      onEnd: () => void tours.markSeen(id),
      onTurnOff: () => void tours.setOff(true),
    });
  }

  function arm() {
    stop?.();
    stop = watch(
      () => tours.loaded && ready(),
      (ok) => {
        if (!ok) return;
        stop?.();
        void nextTick(() => {
          window.clearTimeout(timer);
          timer = window.setTimeout(tryStart, SETTLE_MS);
        });
      },
      { immediate: true },
    );
  }

  function disarm() {
    stop?.();
    window.clearTimeout(timer);
    stopTour();
  }

  onMounted(() => {
    void tours.load();
    arm();
  });
  // The SSH page stays alive between visits: it arms again when it comes back
  onActivated(arm);
  onDeactivated(disarm);
  onBeforeUnmount(disarm);
}

/**
 * Start a page's tour on request (the "?" button), whether it was seen or not. A replay that
 * missed steps (another tab of the page was open) does not count as seen, so the full tour still
 * starts on its own later.
 */
export function startPageTour(id: TourId) {
  const tours = useTours();
  runTour(id, {
    onEnd: (complete) => {
      if (complete) void tours.markSeen(id);
    },
  });
}
