import { beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import type { Device } from '@/types';

const api = vi.hoisted(() => ({ getRacks: vi.fn(), getCabling: vi.fn(), updateDevice: vi.fn() }));
vi.mock('@/api/client', () => ({ api, createScanSocket: vi.fn() }));

import { useNetworkStore } from '@/stores/network';
import RackView from './RackView.vue';

describe('RackView', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    api.getRacks.mockResolvedValue([{ id: 1, name: 'A', units: 12, width: 19 }]);
    api.getCabling.mockResolvedValue({ items: [], ports: [], cables: [] });
  });

  it('puts a device back when its move or new height is not saved', async () => {
    const store = useNetworkStore();
    const device = { id: 7, ip: '192.0.2.7', display_name: 'Switch', is_online: true, rack_id: 1, rack_unit: 3, rack_height: 1 } as Device;
    store.devices = [device];
    const wrapper = mount(RackView, { shallow: true, props: { devices: store.devices } });
    await flushPromises();
    const vm = wrapper.vm as unknown as { moveEntry: (key: string, unit: number) => Promise<void> };

    let fail: (err: Error) => void = () => {};
    api.updateDevice.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)));
    const move = vm.moveEntry('device-7', 5);
    expect(store.devices[0].rack_unit).toBe(5);
    fail(new Error('Unit already taken by NAS'));
    await move;
    expect(store.devices[0]).toMatchObject({ rack_id: 1, rack_unit: 3, rack_height: 1 });
    wrapper.unmount();
  });
});
