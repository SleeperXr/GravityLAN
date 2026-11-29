import { beforeEach, describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';
import { setLocale } from '@/i18n';
import type { OrbitLink } from './orbitModel';
import OrbitLinkInspector from './OrbitLinkInspector.vue';

const link = (id: number, extra: Partial<OrbitLink> = {}): OrbitLink =>
  ({ id, source_id: 1, target_id: id + 1, link_type: '10GbE', color: null, role: 'primary', ...extra }) as OrbitLink;

const render = (links: OrbitLink[]) => mount(OrbitLinkInspector, { props: { links, ends: 'a – b', swatches: ['#ff0000'] } });

describe('OrbitLinkInspector', () => {
  beforeEach(() => setLocale('de'));

  it('shows the shared type of one link', () => {
    const w = render([link(1)]);
    expect(w.text()).toContain('Light-Beam');
    expect((w.find('select').element as HTMLSelectElement).value).toBe('10GbE');
    w.unmount();
  });

  it('counts a multi-selection and marks a type the links do not share as mixed', () => {
    const w = render([link(1), link(2, { link_type: '1GbE' })]);
    expect(w.text()).toContain('2 Light-Beams ausgewählt');
    expect((w.find('select').element as HTMLSelectElement).value).toBe('');
    expect(w.find('option[disabled]').text()).toBe('Gemischt');
    w.unmount();
  });

  it('keeps a shared type and emits one patch for the whole selection', async () => {
    const w = render([link(1), link(2)]);
    expect((w.find('select').element as HTMLSelectElement).value).toBe('10GbE');
    await w.find('select').setValue('Virtual');
    expect(w.emitted('patch')).toEqual([[{ link_type: 'Virtual' }]]);
    w.unmount();
  });

  it('presses a role only when every selected link has it', () => {
    const rolePressed = (links: OrbitLink[]) => {
      const w = render(links);
      const count = w.findAll('fieldset')[1].findAll('button[aria-pressed="true"]').length;
      w.unmount();
      return count;
    };
    expect(rolePressed([link(1), link(2)])).toBe(1);
    expect(rolePressed([link(1), link(2, { role: 'backup' })])).toBe(0);
  });
});
