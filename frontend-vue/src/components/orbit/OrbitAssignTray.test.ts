import { describe, expect, it, vi } from 'vitest';
import { mount } from '@vue/test-utils';
import type { Device } from '@/types';
import { resolveOrbitSystem, type OrbitLink } from './orbitModel';
import { unassignedBodies } from './orbitArrange';
import OrbitAssignTray from './OrbitAssignTray.vue';

vi.mock('@/lib/networks', () => ({ networkColor: () => 'var(--line-1)', deviceLabel: (d: Device) => d.display_name }));
vi.mock('@/i18n', () => ({ t: (key: string, vars?: Record<string, unknown>) => (vars?.name ? `${key}:${vars.name}` : key) }));

const dev = (id: number, extra: Partial<Device> = {}): Device =>
  ({ id, ip: `10.0.0.${id}`, display_name: `Dev-${id}`, hostname: null, device_type: 'server', device_subtype: '', is_online: true, services: [], parent_id: null, is_wlan: false, is_ap: false, is_host: false, subnet_id: 1, interfaces: [], ...extra }) as Device;

const devices = [dev(1, { device_type: 'router' }), dev(2, { device_type: 'switch' }), dev(3), dev(4)];
const links = [{ id: 1, source_id: 1, target_id: 2, link_type: '1GbE' }] as OrbitLink[];
const bodies = resolveOrbitSystem(devices, links, new Set([1]));
const nameOf = (id: number | null) => (id == null ? '' : `Dev-${id}`);

const mountTray = (list = unassignedBodies(bodies)) =>
  mount(OrbitAssignTray, { props: { bodies: list, nameOf, draggingId: null, open: true } });

describe('OrbitAssignTray', () => {
  it('lists the unassigned devices with the hub the map guessed', () => {
    const wrapper = mountTray();
    expect(wrapper.get('[data-test="orbit-tray-count"]').text()).toBe('2');
    const items = wrapper.findAll('[data-test="orbit-tray-item"]');
    expect(items.map((i) => i.text())).toEqual([expect.stringContaining('Dev-3'), expect.stringContaining('Dev-4')]);
    expect(items[0].text()).toContain('gv.tray.guessed:Dev-1');
  });

  it('starts a drag from the handle and selects on a click', async () => {
    const wrapper = mountTray();
    await wrapper.findAll('[data-test="orbit-tray-handle"]')[1].trigger('pointerdown', { button: 0 });
    expect(wrapper.emitted('dragStart')?.[0][0]).toBe(4);
    await wrapper.findAll('[data-test="orbit-tray-item"]')[0].trigger('click');
    expect(wrapper.emitted('select')?.[0]).toEqual([3]);
  });

  it('opens the list dialog and shows an empty state', async () => {
    const wrapper = mountTray([]);
    expect(wrapper.find('[data-test="orbit-tray-empty"]').exists()).toBe(true);
    await wrapper.get('[data-test="orbit-tray-list-open"]').trigger('click');
    expect(wrapper.emitted('openList')).toHaveLength(1);
  });

  it('collapses and expands', async () => {
    const wrapper = mountTray();
    await wrapper.get('[data-test="orbit-tray-toggle"]').trigger('click');
    expect(wrapper.emitted('update:open')?.[0]).toEqual([false]);
  });

  it('keeps an active search field when the list shrinks below the threshold', async () => {
    const many = resolveOrbitSystem([...devices, ...[5, 6, 7, 8, 9].map((id) => dev(id))], links, new Set([1]));
    const wrapper = mountTray(unassignedBodies(many));
    await wrapper.get('[data-test="orbit-tray-search"]').setValue('Dev-3');
    await wrapper.setProps({ bodies: unassignedBodies(bodies) });
    expect(wrapper.find('[data-test="orbit-tray-search"]').exists()).toBe(true);
  });
});
