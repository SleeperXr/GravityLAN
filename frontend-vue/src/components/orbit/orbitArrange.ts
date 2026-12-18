/**
 * The arrange assistant's plan: what the user said each device is, which hub it hangs on and which devices hang on
 * a hub, turned into orbit roles and topology links. The assistant applies the plan and then lays the map out.
 */
import type { Device } from '@/types';
import { isBackupLink, isHostGuestPair, isNetworkGear, VIRTUAL_LINK_TYPE, type OrbitBody, type OrbitLink, type OrbitRole, type OrbitRoles } from './orbitModel';

/** What the user picks per device; "auto" leaves the decision to the map. */
export type ArrangeKind = 'auto' | 'star' | 'switch' | 'ap' | 'host' | 'client';
export const ARRANGE_KINDS: ArrangeKind[] = ['auto', 'star', 'switch', 'ap', 'host', 'client'];

const ROLE_OF: Record<ArrangeKind, OrbitRole | null> = {
  auto: null,
  star: 'star',
  switch: 'planet',
  ap: 'planet',
  host: 'planet',
  client: 'moon',
};

/** What the map currently makes of a device, in the assistant's words. */
export function detectedKind(body: OrbitBody): Exclude<ArrangeKind, 'auto'> {
  if (body.kind === 'star') return 'star';
  if (body.kind === 'moon') return 'client';
  const d = body.device;
  if (d.is_ap || (d.device_type || '').toLowerCase() === 'ap') return 'ap';
  if (d.is_host) return 'host';
  return isNetworkGear(d) ? 'switch' : 'host';
}

/** The kind that counts for a device: the user's pick, else what the map detected. */
export const effectiveKind = (choice: ArrangeKind | undefined, body: OrbitBody) =>
  !choice || choice === 'auto' ? detectedKind(body) : choice;

export const isHubKind = (kind: ArrangeKind) => kind === 'switch' || kind === 'ap' || kind === 'host';

export interface ArrangeChoices {
  /** Device id -> what it is */
  kinds: Record<number, ArrangeKind>;
  /** Device id -> the device it hangs on (uplink of a hub, or the hub a client is assigned to) */
  parents: Record<number, number>;
}

export interface ArrangePlan {
  roles: OrbitRoles;
  removeLinkIds: number[];
  /** Backup links that become the device's primary link to its new parent (one link per pair, never a second) */
  promoteLinkIds: number[];
  createLinks: { source_id: number; target_id: number; link_type: string }[];
}

/**
 * Roles and link changes for the user's choices. A device with a new parent loses its primary links to the other
 * stars and hubs it hung on (links to its own children and backup links stay) and gets one link to the new parent:
 * a backup link the two already share is promoted to primary, any other shared link is kept, else one is created. WLAN when an access point or a WLAN client is involved, else 1GbE.
 */
export function planArrange(
  bodies: Map<number, OrbitBody>,
  links: OrbitLink[],
  current: OrbitRoles,
  choices: ArrangeChoices,
): ArrangePlan {
  const view = arrangeView(bodies, choices);
  const removeLinkIds = new Set<number>();
  const promoteLinkIds: number[] = [];
  const createLinks: ArrangePlan['createLinks'] = [];
  for (const [key, parentId] of Object.entries(choices.parents)) {
    const id = Number(key);
    if (!bodies.has(id) || !bodies.has(parentId) || id === parentId) continue;
    for (const linkId of staleLinkIds(links, id, parentId, view)) removeLinkIds.add(linkId);
    // Any link the pair already shares counts, in either direction: the database holds one link per pair. A backup
    // one becomes the primary link instead of getting a second link next to it.
    const shared = links.find((l) => joins(l, id, parentId));
    if (!shared) createLinks.push({ source_id: parentId, target_id: id, link_type: newLinkType(id, parentId, view) });
    else if (isBackupLink(shared)) promoteLinkIds.push(shared.id);
  }
  return { roles: chosenRoles(current, choices), removeLinkIds: [...removeLinkIds], promoteLinkIds, createLinks };
}

/** The current roles with the user's picks applied; "auto" drops a stored role. */
function chosenRoles(current: OrbitRoles, choices: ArrangeChoices): OrbitRoles {
  const roles: OrbitRoles = { ...current };
  for (const [id, kind] of Object.entries(choices.kinds)) {
    const role = ROLE_OF[kind];
    if (role) roles[id] = role;
    else delete roles[id];
  }
  return roles;
}

interface ArrangeView {
  bodies: Map<number, OrbitBody>;
  kindOf: (id: number) => ArrangeKind;
  isHub: (id: number) => boolean;
  parentOf: (id: number) => number | null;
}

/** How the plan sees each device once the user's choices count. */
function arrangeView(bodies: Map<number, OrbitBody>, choices: ArrangeChoices): ArrangeView {
  const kindOf = (id: number): ArrangeKind => {
    const body = bodies.get(id);
    return body ? effectiveKind(choices.kinds[id], body) : 'client';
  };
  return {
    bodies,
    kindOf,
    isHub: (id) => kindOf(id) === 'star' || isHubKind(kindOf(id)),
    parentOf: (id) => choices.parents[id] ?? bodies.get(id)?.parentId ?? null,
  };
}

const joins = (l: OrbitLink, a: number, b: number) =>
  (l.source_id === a && l.target_id === b) || (l.source_id === b && l.target_id === a);

/** Primary links from ``id`` to other stars and hubs it hung on; links to its own child hubs stay. */
function staleLinkIds(links: OrbitLink[], id: number, parentId: number, view: ArrangeView): number[] {
  // A link to a hub that hangs on this device is one of its children: it stays
  const leadsAway = (other: number) => other !== parentId && view.isHub(other) && view.parentOf(other) !== id;
  return links
    .filter((l) => !isBackupLink(l) && (l.source_id === id || l.target_id === id))
    .filter((l) => leadsAway(l.source_id === id ? l.target_id : l.source_id))
    .map((l) => l.id);
}

/** Virtual for a host and its guest, WLAN when an access point or a WLAN client is involved, else 1GbE. */
function newLinkType(id: number, parentId: number, view: ArrangeView): string {
  const device = view.bodies.get(id)!.device;
  if (isHostGuestPair(device, view.bodies.get(parentId)!.device)) return VIRTUAL_LINK_TYPE;
  const wireless = view.kindOf(parentId) === 'ap' || view.kindOf(id) === 'ap' || Boolean(device.is_wlan);
  return wireless ? 'WLAN' : '1GbE';
}

/** Devices matching a search over name, host name and IP (empty search: all). */
export function matchesSearch(device: Device, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return [device.display_name, device.hostname, device.ip].some((v) => (v || '').toLowerCase().includes(q));
}

/**
 * Devices the map placed by guessing: no link to the body they circle (and no host they belong to as a VM or
 * container), so they sit next to a star or a guessed access point. Stars are never unassigned.
 */
export function unassignedBodies(bodies: Map<number, OrbitBody>): OrbitBody[] {
  return [...bodies.values()].filter(
    (b) => b.kind !== 'star' && b.parentLinkId == null && !(b.device.parent_id != null && b.parentId === b.device.parent_id),
  );
}
