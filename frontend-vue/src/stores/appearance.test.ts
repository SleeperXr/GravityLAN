import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';

const api = vi.hoisted(() => ({ getSettings: vi.fn(), updateSettings: vi.fn() }));
vi.mock('@/api/client', () => ({ api }));

import { useAppearance } from './appearance';

const stored = {
  'ui.line_colors': '{"1":"line:3"}',
  'ui.orbit_layout': 'custom',
  'ui.orbit_roles': '{"7":"star","8":"nonsense"}',
  'ui.orbit_visibility': '{"9":false}',
  'ui.link_type_colors': '{"10GbE":"#112233"}',
};

describe('appearance store', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.resetAllMocks();
    api.updateSettings.mockResolvedValue({ status: 'ok' });
  });

  it('refuses to save while the stored settings cannot be loaded', async () => {
    api.getSettings.mockRejectedValue(new Error('503'));
    const store = useAppearance();
    await store.load();

    await expect(store.setOrbitRole(5, 'planet')).rejects.toThrow();
    await expect(store.setOrbitRoles({ 5: 'planet' })).rejects.toThrow();
    await expect(store.setOrbitVisible(5, true)).rejects.toThrow();
    await expect(store.setLineColor(2, '#112233')).rejects.toThrow();
    await expect(store.setLinkTypeColor('WLAN', '#112233')).rejects.toThrow();
    expect(api.updateSettings).not.toHaveBeenCalled();
  });

  it('loads again after a failure and keeps the stored entries when saving', async () => {
    api.getSettings.mockRejectedValueOnce(new Error('503')).mockResolvedValue(stored);
    const store = useAppearance();
    await store.load();
    await store.setOrbitRole(5, 'planet');

    expect(JSON.parse(api.updateSettings.mock.calls[0][0]['ui.orbit_roles'])).toEqual({ 5: 'planet', 7: 'star' });
    expect(store.lineColors).toEqual({ 1: 'line:3' });
    expect(store.orbitCustom).toBe(true);
    await store.load();
    expect(api.getSettings).toHaveBeenCalledTimes(2);
  });

  it('keeps the other settings when one of them is broken', async () => {
    api.getSettings.mockResolvedValue({ ...stored, 'ui.line_colors': '{broken', 'ui.orbit_roles': 'null' });
    const store = useAppearance();
    await store.load();
    expect(store.lineColors).toEqual({});
    expect(store.orbitRoles).toEqual({});
    expect(store.linkTypeColors).toEqual({ '10GbE': '#112233' });
    expect(store.orbitVisibility).toEqual({ 9: false });
  });
});
