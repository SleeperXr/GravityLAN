import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';

const api = vi.hoisted(() => ({ getSettings: vi.fn(), updateSettings: vi.fn() }));
vi.mock('@/api/client', () => ({ api }));

import { useTours } from './tours';
import { TOURS } from '@/components/tours/tours';

describe('tours store', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    api.getSettings.mockReset();
    api.updateSettings.mockReset().mockResolvedValue({});
  });

  it('keeps a tour finished while offline and saves it once the state can be read', async () => {
    const tours = useTours();
    api.getSettings.mockRejectedValueOnce(new Error('offline'));
    await tours.markSeen('logs');
    expect(api.updateSettings).not.toHaveBeenCalled();

    api.getSettings.mockResolvedValueOnce({ 'ui.tours': JSON.stringify({ off: false, seen: { health: 1 } }) });
    await tours.load();
    expect(tours.state.seen).toEqual({ health: 1, logs: TOURS.logs.version });
    expect(tours.isTourDue('logs')).toBe(false);
    await vi.waitFor(() => expect(api.updateSettings).toHaveBeenCalledTimes(1));
    expect(JSON.parse(api.updateSettings.mock.calls[0][0]['ui.tours'])).toEqual({
      off: false,
      seen: { health: 1, logs: TOURS.logs.version },
    });
  });

  it('does not write when nothing was pending', async () => {
    api.getSettings.mockResolvedValueOnce({});
    await useTours().load();
    expect(api.updateSettings).not.toHaveBeenCalled();
  });
});
