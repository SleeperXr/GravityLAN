import type { Side } from 'driver.js';

/**
 * First-visit page tours. Each step points at an element marked with `data-tour="<target>"`; a
 * step whose element is not on the page (an empty dashboard, no agents yet, a phone layout) is
 * left out, so a tour always fits what the page shows right now.
 *
 * Texts: `gv.tours.<tour>.<step>_title` and `_text`; an action step adds `_do`, the instruction
 * the tour waits for. Raise `version` when a tour gets new steps worth showing again.
 */
export type TourId = 'dashboard' | 'health' | 'network' | 'agents' | 'ssh' | 'logs';

export interface TourStep {
  /** Step key for the texts */
  key: string;
  /**
   * `data-tour` value(s); with `|` the first one that is visible wins. "name [role=tablist]" picks
   * an element inside the marked one, for a component whose inner parts take no attributes.
   */
  target: string;
  side?: Side;
  /** Waits for a click on the element instead of offering "Next" */
  action?: boolean;
}

export interface TourDef {
  id: TourId;
  version: number;
  steps: TourStep[];
}

export const TOURS: Record<TourId, TourDef> = {
  dashboard: {
    id: 'dashboard',
    version: 1,
    steps: [
      { key: 'pulse', target: 'dashboard-pulse', side: 'bottom' },
      { key: 'lines', target: 'dashboard-lines', side: 'bottom' },
      { key: 'orbit', target: 'dashboard-orbit', side: 'top' },
      { key: 'devices', target: 'dashboard-devices', side: 'top' },
      { key: 'scan', target: 'dashboard-scan', side: 'bottom', action: true },
    ],
  },
  health: {
    id: 'health',
    version: 1,
    steps: [
      { key: 'score', target: 'health-score', side: 'bottom' },
      { key: 'period', target: 'health-period', side: 'bottom' },
      { key: 'filter', target: 'health-filter', side: 'bottom' },
      { key: 'list', target: 'health-table|health-cards', side: 'top', action: true },
    ],
  },
  network: {
    id: 'network',
    version: 1,
    steps: [
      { key: 'subnets', target: 'network-subnets', side: 'bottom' },
      { key: 'usage', target: 'network-usage', side: 'bottom' },
      { key: 'areas', target: 'network-areas', side: 'bottom' },
      // A tile in use (its popover trigger) rather than the whole grid of 254
      { key: 'tiles', target: 'network-tiles [aria-haspopup]|network-tiles', side: 'bottom', action: true },
    ],
  },
  agents: {
    id: 'agents',
    version: 1,
    steps: [
      { key: 'empty', target: 'agents-empty', side: 'top' },
      { key: 'stats', target: 'agents-stats', side: 'bottom' },
      { key: 'list', target: 'agents-list', side: 'top' },
      { key: 'analytics', target: 'agents-analytics', side: 'bottom' },
    ],
  },
  ssh: {
    id: 'ssh',
    version: 1,
    steps: [
      { key: 'sections', target: 'ssh-sections', side: 'bottom' },
      { key: 'targets', target: 'ssh-targets', side: 'right' },
      { key: 'keys', target: 'ssh-keys', side: 'bottom', action: true },
    ],
  },
  logs: {
    id: 'logs',
    version: 1,
    steps: [
      { key: 'tabs', target: 'logs-tabs [role=tablist]', side: 'bottom' },
      { key: 'level', target: 'logs-level', side: 'bottom' },
      { key: 'pause', target: 'logs-pause', side: 'bottom' },
    ],
  },
};

/** Saved in setting `ui.tours`: tours switched off, and the version of each tour already seen. */
export interface TourState {
  off: boolean;
  seen: Partial<Record<TourId, number>>;
}

const ID = /^[a-z][a-z0-9_]{0,31}$/;

/** Read the stored state, dropping anything the backend would not have written. */
export function parseTourState(raw: string | undefined): TourState {
  const state: TourState = { off: false, seen: {} };
  if (!raw) return state;
  try {
    const parsed = JSON.parse(raw) as { off?: unknown; seen?: unknown };
    if (parsed && typeof parsed === 'object') {
      state.off = parsed.off === true;
      if (parsed.seen && typeof parsed.seen === 'object') {
        for (const [id, version] of Object.entries(parsed.seen as Record<string, unknown>)) {
          if (ID.test(id) && Number.isInteger(version) && (version as number) >= 0) state.seen[id as TourId] = version as number;
        }
      }
    }
  } catch {
    // a broken value counts as nothing seen
  }
  return state;
}

/** Whether a tour should start on its own: tours on, and this version not seen yet. */
export function isDue(state: TourState, id: TourId): boolean {
  return !state.off && (state.seen[id] ?? 0) < TOURS[id].version;
}
