import { defineStore } from 'pinia';
import { ref } from 'vue';
import { api } from '@/api/client';
import { t } from '@/i18n';
import type { OrbitRole, OrbitRoles, OrbitVisibility } from '@/components/orbit/orbitModel';

const SETTING_KEY = 'ui.line_colors';
const ORBIT_KEY = 'ui.orbit_layout';
const ROLES_KEY = 'ui.orbit_roles';
const VISIBILITY_KEY = 'ui.orbit_visibility';
const LINK_TYPE_KEY = 'ui.link_type_colors';
const ROLES: OrbitRole[] = ['star', 'planet', 'dwarf', 'moon'];
const HEX = /^#[0-9a-f]{6}$/i;
/** A palette slot as a line colour ("line:3"): it follows the theme like the palette itself. */
export const LINE_REF = /^line:([1-9]|10)$/;
const isLineColour = (v: unknown): v is string => typeof v === 'string' && (HEX.test(v) || LINE_REF.test(v));

/** The valid entries of a setting stored as a JSON object; a broken value counts as empty and leaves the others alone. */
function entriesWhere<T>(raw: string | undefined, valid: (value: unknown) => value is T): Record<string, T> {
  try {
    const parsed: unknown = raw ? JSON.parse(raw) : {};
    return Object.fromEntries(Object.entries(parsed ?? {}).filter((entry): entry is [string, T] => valid(entry[1])));
  } catch {
    return {};
  }
}

/**
 * User-chosen line colours per subnet (setting `ui.line_colors`, JSON {subnetId: "#rrggbb" | "line:N"}).
 * Without an entry a subnet takes its palette colour (--line-N), which follows light/dark. "line:N"
 * picks another palette slot and follows the theme too; the palette reorder pins existing networks that way.
 */
export const useAppearance = defineStore('appearance', () => {
  const lineColors = ref<Record<string, string>>({});
  /**
   * The orbit map shows the user's own arrangement (`ui.orbit_layout = custom`) once they moved
   * or arranged something there; until then it lays itself out, ignoring positions saved by the
   * React topology or the earlier transit map.
   */
  const orbitCustom = ref(false);
  /** Orbit roles the user chose per device (`ui.orbit_roles`, JSON {deviceId: role}) */
  const orbitRoles = ref<OrbitRoles>({});
  /** Devices shown on or hidden from the orbit map regardless of the dashboard (`ui.orbit_visibility`) */
  const orbitVisibility = ref<OrbitVisibility>({});
  /** Beam colour per connection type (`ui.link_type_colors`, JSON {"10GbE": "#rrggbb"}); a link's own colour wins */
  const linkTypeColors = ref<Record<string, string>>({});
  /** The stored settings are in: until then nothing here may be saved, it would replace what the server has */
  const ready = ref(false);
  let loading: Promise<void> | null = null;

  /** Load the stored settings once; after a failed request the next call asks again. Never rejects. */
  function load() {
    loading ??= (async () => {
      try {
        apply(await api.getSettings());
        ready.value = true;
      } catch {
        loading = null;
      }
    })();
    return loading;
  }

  function apply(settings: Record<string, string>) {
    lineColors.value = entriesWhere(settings[SETTING_KEY], isLineColour);
    linkTypeColors.value = entriesWhere(settings[LINK_TYPE_KEY], (v): v is string => typeof v === 'string' && HEX.test(v));
    orbitCustom.value = settings[ORBIT_KEY] === 'custom';
    orbitRoles.value = entriesWhere(settings[ROLES_KEY], (r): r is OrbitRole => ROLES.includes(r as OrbitRole));
    orbitVisibility.value = entriesWhere(settings[VISIBILITY_KEY], (v): v is boolean => typeof v === 'boolean');
  }

  /**
   * Before a save: every map is stored as a whole, so one built on settings that never loaded
   * would drop all entries but the new one.
   */
  async function requireLoaded() {
    await load();
    if (!ready.value) throw new Error(t('gv.settings.not_loaded'));
  }

  async function setOrbitCustom(custom: boolean) {
    orbitCustom.value = custom;
    await api.updateSettings({ [ORBIT_KEY]: custom ? 'custom' : '' });
  }

  /** Pin a device's orbit role, or hand it back to automatic with null. */
  async function setOrbitRole(deviceId: number, role: OrbitRole | null) {
    if (!ready.value) await requireLoaded();
    const next = { ...orbitRoles.value };
    if (role) next[String(deviceId)] = role;
    else delete next[String(deviceId)];
    orbitRoles.value = next;
    await api.updateSettings({ [ROLES_KEY]: JSON.stringify(next) });
  }

  /** Replace all pinned orbit roles in one save (the arrange assistant). */
  async function setOrbitRoles(roles: OrbitRoles) {
    if (!ready.value) await requireLoaded();
    orbitRoles.value = { ...roles };
    await api.updateSettings({ [ROLES_KEY]: JSON.stringify(orbitRoles.value) });
  }

  /** Show or hide a device on the orbit map, whatever the dashboard does with it; a failed save puts it back. */
  async function setOrbitVisible(deviceId: number, shown: boolean) {
    if (!ready.value) await requireLoaded();
    const previous = orbitVisibility.value;
    const next = { ...previous, [String(deviceId)]: shown };
    orbitVisibility.value = next;
    try {
      await api.updateSettings({ [VISIBILITY_KEY]: JSON.stringify(next) });
    } catch (err) {
      orbitVisibility.value = previous;
      throw err;
    }
  }

  async function setLinkTypeColor(type: string, color: string | null) {
    if (!ready.value) await requireLoaded();
    const next = { ...linkTypeColors.value };
    if (color && HEX.test(color)) next[type] = color;
    else delete next[type];
    linkTypeColors.value = next;
    await api.updateSettings({ [LINK_TYPE_KEY]: JSON.stringify(next) });
  }

  async function setLineColor(subnetId: number, color: string | null) {
    if (!ready.value) await requireLoaded();
    const next = { ...lineColors.value };
    if (isLineColour(color)) next[String(subnetId)] = color;
    else delete next[String(subnetId)];
    lineColors.value = next;
    await api.updateSettings({ [SETTING_KEY]: JSON.stringify(next) });
  }

  return { lineColors, linkTypeColors, orbitCustom, orbitRoles, orbitVisibility, ready, load, setLineColor, setLinkTypeColor, setOrbitCustom, setOrbitRole, setOrbitRoles, setOrbitVisible };
});
