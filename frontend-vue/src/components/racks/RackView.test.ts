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

  it('does not undo a newer move when an older one fails late', async () => {
    const store = useNetworkStore();
    store.devices = [{ id: 7, ip: '192.0.2.7', display_name: 'Switch', is_online: true, rack_id: 1, rack_unit: 3, rack_height: 1 } as Device];
    const wrapper = mount(RackView, { shallow: true, props: { devices: store.devices } });
    await flushPromises();
    const vm = wrapper.vm as unknown as { saveDevice: (id: number, patch: Partial<Device>) => Promise<void> };
    const settle: { ok: () => void; fail: (err: Error) => void }[] = [];
    api.updateDevice.mockImplementation(() => new Promise<void>((ok, fail) => settle.push({ ok, fail })));
    const save = async (patch: Partial<Device>) => {
      const saving = vm.saveDevice(7, patch).catch(() => {});
      await wrapper.setProps({ devices: store.devices });
      return saving;
    };

    // The newer move is stored; the height nobody changed again goes back
    let saves = [save({ rack_unit: 4, rack_height: 2 }), save({ rack_unit: 5 })];
    await flushPromises();
    settle[1].ok();
    await flushPromises();
    settle[0].fail(new Error('taken'));
    await Promise.all(saves);
    expect(store.devices[0]).toMatchObject({ rack_unit: 5, rack_height: 1 });

    // Both fail: back to what is stored, not to the first failed move
    saves = [save({ rack_unit: 6 }), save({ rack_unit: 7 })];
    await flushPromises();
    settle[2].fail(new Error('taken'));
    await flushPromises();
    settle[3].fail(new Error('taken'));
    await Promise.all(saves);
    expect(store.devices[0].rack_unit).toBe(5);
    wrapper.unmount();
  });
});
