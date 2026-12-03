import { defineStore } from 'pinia';
import { ref } from 'vue';
import { api } from '@/api/client';
import { isDue, parseTourState, TOURS, type TourId, type TourState } from '@/components/tours/tours';

const SETTING_KEY = 'ui.tours';

/**
 * Which page tours were seen and whether they start on their own (setting `ui.tours`). Kept on
 * the server like the other `ui.*` choices, so a second browser or a cleared cache does not show
 * every tour again.
 */
export const useTours = defineStore('tours', () => {
  const state = ref<TourState>({ off: false, seen: {} });
  const loaded = ref(false);
  let loading: Promise<void> | null = null;

  function load() {
    loading ??= (async () => {
      try {
        state.value = parseTourState((await api.getSettings())[SETTING_KEY]);
        loaded.value = true;
      } catch {
        // Offline or no settings:read: no tour starts on its own, the "?" button still works
        loading = null;
      }
    })();
    return loading;
  }

  async function save(next: TourState) {
    state.value = next;
    try {
      await api.updateSettings({ [SETTING_KEY]: JSON.stringify(next) });
    } catch {
      // Not saved: the tour may show once more next time, which is harmless
    }
  }

  const isTourDue = (id: TourId) => loaded.value && isDue(state.value, id);

  function markSeen(id: TourId) {
    if (state.value.seen[id] === TOURS[id].version) return Promise.resolve();
    return save({ ...state.value, seen: { ...state.value.seen, [id]: TOURS[id].version } });
  }

  /** Switch the automatic start on or off; the "?" button works either way. */
  const setOff = (off: boolean) => save({ ...state.value, off });

  /** Show every tour again on its page's next visit. */
  const resetSeen = () => save({ off: false, seen: {} });

  return { state, loaded, load, isTourDue, markSeen, setOff, resetSeen };
});
