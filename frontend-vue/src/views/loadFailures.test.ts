import { beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createMemoryHistory, createRouter } from 'vue-router';

// Every call the pages make answers with an empty list unless a test says otherwise
const api = vi.hoisted(
  () =>
    new Proxy({} as Record<string, ReturnType<typeof vi.fn>>, {
      get: (target, key: string) => (target[key] ??= vi.fn().mockResolvedValue([])),
    }),
);
vi.mock('@/api/client', () => ({ api, createScanSocket: () => ({ close() {}, readyState: 1 }), sessionExpired: { value: false } }));

import ErrorState from '@/components/ui/ErrorState.vue';
import HealthView from './HealthView.vue';
import NetworkView from './NetworkView.vue';
import SettingsView from './SettingsView.vue';

async function open(view: typeof SettingsView | typeof HealthView | typeof NetworkView, path = '/') {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<i/>' } }] });
  await router.push(path);
  const wrapper = mount(view as typeof SettingsView, { shallow: true, global: { plugins: [router], renderStubDefaultSlot: true } });
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  api.getSettings.mockReset();
  api.updateSettings.mockReset().mockResolvedValue({ status: 'ok' });
});

describe('settings page', () => {
  type Vm = { form: Record<string, string>; save: () => Promise<void> };

  it('shows an error instead of defaults when the settings cannot be loaded, and retries', async () => {
    api.getSettings.mockRejectedValueOnce(new Error('Server away')).mockResolvedValue({ scan_interval: '60' });
    const wrapper = await open(SettingsView);
    expect(wrapper.findComponent(ErrorState).props('message')).toBe('Server away');
    expect(wrapper.find('#scan').exists()).toBe(false);

    wrapper.findComponent(ErrorState).vm.$emit('retry');
    await flushPromises();
    expect(wrapper.findComponent(ErrorState).exists()).toBe(false);
    expect((wrapper.vm as unknown as Vm).form.scan_interval).toBe('60');
    wrapper.unmount();
  });

  it('saves only what was changed and names the reason when that fails', async () => {
    api.getSettings.mockResolvedValue({ scan_interval: '60', 'dns.server': '192.0.2.53' });
    const wrapper = await open(SettingsView);
    const vm = wrapper.vm as unknown as Vm;
    vm.form['dns.server'] = 'nonsense';
    api.updateSettings.mockRejectedValueOnce(new Error('dns.server is not an address'));
    await vm.save();
    await flushPromises();
    expect(api.updateSettings).toHaveBeenCalledWith({ 'dns.server': 'nonsense' });
    expect(wrapper.text()).toContain('dns.server is not an address');
    wrapper.unmount();
  });
});

describe('settings page, edits during a save', () => {
  it('keeps what was typed meanwhile as unsaved', async () => {
    api.getSettings.mockResolvedValueOnce({ scan_interval: '60' }).mockRejectedValueOnce(new Error('503'));
    const wrapper = await open(SettingsView);
    const vm = wrapper.vm as unknown as { form: Record<string, string>; save: () => Promise<void>; load: () => Promise<void>; isDirty: boolean };
    let stored: () => void = () => {};
    api.updateSettings.mockReturnValueOnce(new Promise<void>((resolve) => (stored = resolve)));
    vm.form.scan_interval = '30';
    const saving = vm.save();
    vm.form['dns.server'] = '192.0.2.1';
    stored();
    await saving;
    expect(api.updateSettings).toHaveBeenCalledWith({ scan_interval: '30' });
    expect(vm.isDirty).toBe(true);

    api.getSettings.mockResolvedValue({ scan_interval: '30' });
    await vm.load();
    expect(vm.form).toMatchObject({ scan_interval: '30', 'dns.server': '192.0.2.1' });
    expect(vm.isDirty).toBe(true);
    wrapper.unmount();
  });
});

describe('network page', () => {
  it('asks for the areas once, however often the button is pressed', async () => {
    let answer: (value: unknown) => void = () => {};
    api.getSettings.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    const wrapper = await open(NetworkView);
    const vm = wrapper.vm as unknown as { areasOpen: boolean; openAreas: () => Promise<void> };
    const asked = api.getSettings.mock.calls.length;
    const clicks = [vm.openAreas(), vm.openAreas()];
    expect(api.getSettings).toHaveBeenCalledTimes(asked);
    answer({});
    await Promise.all(clicks);
    expect(vm.areasOpen).toBe(true);
    wrapper.unmount();
  });

  it('opens the area editor only once the stored areas are in', async () => {
    api.getSettings.mockRejectedValue(new Error('503'));
    const wrapper = await open(NetworkView);
    const vm = wrapper.vm as unknown as { areasOpen: boolean; openAreas: () => Promise<void> };
    await vm.openAreas();
    expect(vm.areasOpen).toBe(false);

    api.getSettings.mockResolvedValue({});
    await vm.openAreas();
    expect(vm.areasOpen).toBe(true);
    wrapper.unmount();
  });
});

describe('health page', () => {
  it('waits for an answer that takes longer than the refresh interval', async () => {
    vi.useFakeTimers();
    try {
      api.getHealthOverview.mockReset().mockReturnValue(new Promise(() => {}));
      const wrapper = await open(HealthView);
      await vi.advanceTimersByTimeAsync(95_000);
      expect(api.getHealthOverview).toHaveBeenCalledTimes(1);
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it('ignores a slow answer for the period chosen before', async () => {
    const answer: Record<string, (value: unknown) => void> = {};
    api.getHealthOverview.mockImplementation((period: string) => new Promise((resolve) => (answer[period] = resolve)));
    const wrapper = await open(HealthView, '/?period=30d');
    const vm = wrapper.vm as unknown as { period: string; data: { period: string } | null; loading: boolean };
    vm.period = '24h';
    await flushPromises();
    const overview = (period: string) => ({ period, kpis: {}, devices: [], recent_incidents: [] });

    answer['30d'](overview('30d'));
    await flushPromises();
    expect(vm.data).toBeNull();
    expect(vm.loading).toBe(true);
    answer['24h'](overview('24h'));
    await flushPromises();
    expect(vm.data?.period).toBe('24h');
    expect(vm.loading).toBe(false);
    wrapper.unmount();
  });
});
