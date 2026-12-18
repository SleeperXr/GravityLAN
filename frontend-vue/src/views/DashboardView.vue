<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { useEventListener, useMediaQuery, useStorage } from '@vueuse/core';
import { useRoute, useRouter } from 'vue-router';
import { Check, ChevronDown, ChevronRight, ChevronUp, LayoutGrid, Orbit, Pencil, Radar, RefreshCw, RotateCcw, Search, Server, Trash2, X } from 'lucide-vue-next';
import { api } from '@/api/client';
import type { Device } from '@/types';
import { useNetworkStore } from '@/stores/network';
import { useDashboardScan } from '@/composables/useDashboardScan';
import { useToast } from '@/composables/useToast';
import { useConfirm } from '@/composables/useConfirm';
import { queryCodecs, useQueryState } from '@/composables/useQueryState';
import { useSlashFocus } from '@/composables/useSlashFocus';
import { usePageTour } from '@/composables/usePageTour';
import { swapGroupOrder } from '@/lib/dashboardLayout';
import { isAgentOutdated } from '@/lib/agent';
import { deviceLabel } from '@/lib/networks';
import { attentionDevices } from '@/components/dashboard/pulse';
import PageHeader from '@/components/ui/PageHeader.vue';
import Button from '@/components/ui/Button.vue';
import EmptyState from '@/components/ui/EmptyState.vue';
import ErrorState from '@/components/ui/ErrorState.vue';
import Skeleton from '@/components/ui/Skeleton.vue';
import GroupSection from '@/components/dashboard/GroupSection.vue';
import GatewaysPopover from '@/components/dashboard/GatewaysPopover.vue';
import NotificationCenter from '@/components/dashboard/NotificationCenter.vue';
import ScanDialog from '@/components/dashboard/ScanDialog.vue';
import AgentUpdateCenter from '@/components/dashboard/AgentUpdateCenter.vue';
import OverviewMoreMenu from '@/components/dashboard/OverviewMoreMenu.vue';
import DeviceEditor from '@/components/editor/DeviceEditor.vue';
import LineStatusBoard from '@/components/dashboard/LineStatusBoard.vue';
import ServiceNotices from '@/components/dashboard/ServiceNotices.vue';
import NetworkPulse from '@/components/dashboard/NetworkPulse.vue';
import OrbitMap from '@/components/orbit/OrbitMap.vue';
import MacConflictsPanel from '@/components/mac/MacConflictsPanel.vue';
import type { EditorTab } from '@/lib/deviceForm';
import { t } from '@/i18n';

const store = useNetworkStore();
const router = useRouter();
const scan = useDashboardScan();
const { showToast } = useToast();
const { confirm } = useConfirm();

const isMobile = useMediaQuery('(max-width: 767px)');
/** Map and notices sit side by side from xl; stacked below, the notices come first and do not scroll inside */
const isWide = useMediaQuery('(min-width: 1280px)');
const STACKED_NOTICES = 4;
const storedView = useStorage<'grid' | 'list'>('gravityui.dashboard.view', 'grid');
const viewMode = computed(() => (isMobile.value ? 'list' : storedView.value));
const collapsed = useStorage<(number | 'none')[]>('gravityui.dashboard.collapsed', []);
const orbitCollapsed = useStorage<boolean>('gravityui.dashboard.orbit_collapsed', false);

const editMode = ref(false);
usePageTour('dashboard', () => store.loaded && !editMode.value);
const selectedIds = ref(new Set<number>());
const refreshingAll = ref(false);
const updateCenterOpen = ref(false);
// The filters live in the URL (?q=, ?status=, ?net=): Back, a reload and a shared link keep them
const query = useQueryState('q', '', queryCodecs.string);
const searchInputRef = ref<HTMLInputElement | null>(null);
const statusFilter = useQueryState<'all' | 'online' | 'offline'>('status', 'all', queryCodecs.oneOf(['all', 'online', 'offline'] as const));
/** Network orbit chosen on the status board; the overview then shows only that network. */
const lineFilter = useQueryState<number | null>('net', null, queryCodecs.nullableInt);
// "/" focuses the search; Ctrl+K is the app-wide search (CommandPalette)
useSlashFocus(searchInputRef);

const editorDevice = ref<Device | null>(null);
const editorTab = ref<EditorTab>('settings');
const editorOpen = ref(false);

// ?device=<id> opens that device's editor (the app-wide search links here), then leaves the URL
const route = useRoute();
watch(
  () => route.query.device,
  (raw) => {
    const id = Number(Array.isArray(raw) ? raw[0] : raw);
    if (!Number.isInteger(id) || id <= 0) return;
    const { device: _device, ...rest } = route.query;
    void router.replace({ query: rest });
    void openDeviceById(id);
  },
  { immediate: true },
);

// Keep the overview current outside edit mode: every 10 s during a scan, 30 s otherwise.
const POLL_MS = 30000;
let timer: number | undefined;

/** Back from another page, from edit mode or a hidden tab: reload now instead of showing old data until the next tick. */
function refreshIfOld() {
  const updated = store.lastUpdated?.getTime();
  if (updated !== undefined && Date.now() - updated > POLL_MS) void store.loadData(true);
}

watch(
  () => [editMode.value, store.isScanning] as const,
  ([editing, scanning]) => {
    window.clearInterval(timer);
    timer = editing ? undefined : window.setInterval(() => void store.loadData(true), scanning ? 10000 : POLL_MS);
    if (!editing) refreshIfOld();
  },
  { immediate: true },
);
useEventListener(document, 'visibilitychange', () => {
  if (document.visibilityState === 'visible' && !editMode.value) refreshIfOld();
});
onBeforeUnmount(() => window.clearInterval(timer));
if (!store.loaded) void store.loadData();

const outdatedAgents = computed(
  () => store.devices.filter((d) => d.has_agent && isAgentOutdated(d.agent_info?.agent_version, d.agent_info?.latest_version)).length,
);
const attention = computed(() => attentionDevices(store.devices));
const noticeCount = computed(
  () =>
    attention.value.offline.length +
    attention.value.degraded.length +
    store.devices.filter((d) => d.old_ip || d.has_pending_token).length +
    outdatedAgents.value,
);
const filtering = computed(() => !editMode.value && (query.value.trim() !== '' || statusFilter.value !== 'all' || lineFilter.value !== null));

const filteredDevices = computed(() => {
  if (!filtering.value) return store.devices;
  const words = query.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
  return store.devices.filter((d) => matchesStatus(d) && onLine(d) && matchesWords(d, words));
});

function matchesStatus(d: Device): boolean {
  if (statusFilter.value === 'online') return d.is_online;
  return statusFilter.value !== 'offline' || !d.is_online;
}

/** On the chosen line through its main address or any interface. */
function onLine(d: Device): boolean {
  const line = lineFilter.value;
  return line === null || d.subnet_id === line || !!d.interfaces?.some((i) => i.subnet_id === line);
}

/** Every search word occurs in the device's names, addresses, notes or services. */
function matchesWords(d: Device, words: string[]): boolean {
  if (words.length === 0) return true;
  const hay = [deviceLabel(d), d.hostname, d.ip, d.mac, d.vendor, d.notes, d.parent_name, ...(d.interfaces ?? []).map((i) => i.ip), ...d.services.map((s) => `${s.name} ${s.port}`)]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
  return words.every((w) => hay.includes(w));
}

/** Named groups with devices, then the unassigned devices (also shown alone when there are no groups). */
const sections = computed(() => {
  const groups = store.sortedGroups;
  return [...groups, null]
    .map((group) => ({ group, devices: filteredDevices.value.filter((d) => d.group_id === (group ? group.id : null)) }))
    .filter(({ group, devices }) => devices.length > 0 || (!group && groups.length === 0 && !filtering.value));
});

const groupRefs = ref<InstanceType<typeof GroupSection>[]>([]);

function keyOf(groupId: number | null): number | 'none' {
  return groupId ?? 'none';
}
function toggleGroup(groupId: number | null) {
  const key = keyOf(groupId);
  collapsed.value = collapsed.value.includes(key) ? collapsed.value.filter((k) => k !== key) : [...collapsed.value, key];
}

function openEditor(device: Device, tab: EditorTab = 'settings') {
  editorDevice.value = device;
  editorTab.value = tab;
  editorOpen.value = true;
}
async function openDeviceById(id: number, tab?: EditorTab) {
  const known = store.devices.find((d) => d.id === id);
  if (known) return openEditor(known, tab);
  try {
    openEditor(await api.getDevice(id), tab);
  } catch {
    // device vanished in the meantime
  }
}

function toggleSelected(id: number, selected: boolean) {
  const next = new Set(selectedIds.value);
  if (selected) next.add(id);
  else next.delete(id);
  selectedIds.value = next;
}

function toggleEdit() {
  editMode.value = !editMode.value;
  if (!editMode.value) selectedIds.value = new Set();
}

async function bulkDelete() {
  const count = selectedIds.value.size;
  if (count === 0) return;
  const ok = await confirm({ title: t('dashboard.delete_selected', { count }), message: t('dashboard.bulk_delete_confirm', { count }), danger: true, confirmLabel: t('common.delete') });
  if (!ok) return;
  try {
    await api.bulkDeleteDevices([...selectedIds.value]);
    selectedIds.value = new Set();
    showToast('success', t('notifications.deleted'), '');
  } catch (err) {
    showToast('error', t('notifications.delete_failed'), (err as Error).message);
  }
  await store.loadData(true);
}

async function moveGroup(groupId: number | null, direction: 'up' | 'down') {
  const group = store.sortedGroups.find((g) => g.id === groupId);
  if (!group) return;
  const change = swapGroupOrder(store.sortedGroups, group, direction);
  if (!change) return;
  store.groups = change.groups;
  try {
    for (const { id, sort_order } of change.updates) await api.updateGroup(id, { sort_order });
  } catch (err) {
    showToast('error', t('notifications.save_failed'), (err as Error).message);
  }
  await store.loadData(true);
}

async function refreshAll() {
  refreshingAll.value = true;
  showToast('info', t('dashboard.refreshing'), t('notifications.refresh_started_details'));
  try {
    await api.refreshAllDevices();
    window.setTimeout(() => void store.loadData(true), 1500);
    showToast('success', t('dashboard.refresh_all'), t('notifications.info_updated'));
  } catch (err) {
    showToast('error', t('common.error'), t('notifications.refresh_failed', { error: (err as Error).message }));
  } finally {
    refreshingAll.value = false;
  }
}

async function resetLayout() {
  const ok = await confirm({ title: t('dashboard.reset_layout'), message: t('dashboard.reset_layout_confirm'), danger: true });
  if (!ok) return;
  try {
    await Promise.all(store.devices.map((d) => api.updateDevice(d.id, { x: null, y: null, w: null, h: null })));
  } catch (err) {
    showToast('error', t('notifications.save_failed'), (err as Error).message);
  }
  await store.loadData(true);
}

function compactAll() {
  groupRefs.value.forEach((section) => section?.compact());
}

async function saveTile(id: number, layout: { x?: number; y?: number; w?: number; h?: number }) {
  store.patchDevice(id, { x: layout.x ?? null, y: layout.y ?? null, w: layout.w ?? null, h: layout.h ?? null });
  await api.updateDevice(id, layout).catch((err) => showToast('error', t('notifications.save_failed'), (err as Error).message));
}

async function moveTile(id: number, groupId: number | null, layout: { x?: number; y?: number; w?: number; h?: number }) {
  try {
    await api.updateDevice(id, { group_id: groupId, ...layout });
  } catch (err) {
    showToast('error', t('notifications.save_failed'), (err as Error).message);
  }
  await store.loadData(true);
}

function clearFilters() {
  query.value = '';
  statusFilter.value = 'all';
  lineFilter.value = null;
}
</script>

<template>
  <div class="mx-auto max-w-[1800px] space-y-6 px-4 py-5 md:px-8 md:py-7">
    <!-- Phones: the status line comes before search and actions, the quick glance is what a phone is for -->
    <NetworkPulse data-tour="dashboard-pulse" v-if="isMobile && store.loaded && store.totalCount > 0 && !editMode" :devices="store.devices" :updated="store.lastUpdated" :failed="!!store.error" @open="(d) => openEditor(d)" />
    <PageHeader tour="dashboard" :title="t('sidebar.dashboard')" :description="t('dashboard.devices_sections', { devices: store.totalCount, groups: store.groups.length })">
      <template v-if="!editMode">
        <!-- A row of its own on phones; squeezed between the buttons it shrank to its icon -->
        <label v-if="store.totalCount > 0" class="relative w-full sm:w-80">
          <span class="sr-only">{{ t('gv.dashboard.search') }}</span>
          <Search class="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-fg-subtle" aria-hidden="true" />
          <input
            ref="searchInputRef"
            v-model="query"
            type="search"
            :placeholder="t('gv.dashboard.search')"
            class="h-9 w-full rounded-md max-md:h-11 border border-field-line bg-sunken pr-14 pl-9 text-sm text-fg placeholder:text-fg-subtle hover:border-fg-subtle focus:border-info focus:ring-2 focus:ring-info/25 focus:outline-none"
          />
          <kbd class="pointer-events-none absolute top-1/2 right-2.5 hidden -translate-y-1/2 rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-micro text-fg-subtle sm:inline">/</kbd>
        </label>
        <GatewaysPopover @open-device="(id, tab) => openDeviceById(id, tab)" />
        <NotificationCenter />
        <!-- Pending agent updates are status, so they keep a button of their own where there is room -->
        <Button v-if="!isMobile && outdatedAgents > 0" class="border-maint/40 text-maint-text" @click="updateCenterOpen = true">
          <RefreshCw aria-hidden="true" />{{ outdatedAgents }}<span class="hidden sm:inline">{{ t('dashboard.agent_updates') }}</span>
        </Button>
        <!-- View, layout and refresh-all are rare: one menu instead of three more buttons -->
        <OverviewMoreMenu
          :updates="isMobile ? outdatedAgents : 0"
          :view="isMobile ? undefined : storedView"
          :orbit-collapsed="orbitCollapsed"
          :refreshing="refreshingAll"
          :scanning="store.isScanning"
          @updates="updateCenterOpen = true"
          @edit="toggleEdit"
          @refresh="refreshAll"
          @toggle-orbit="orbitCollapsed = !orbitCollapsed"
          @view="(mode) => (storedView = mode)"
        />
        <Button variant="primary" data-tour="dashboard-scan" :disabled="store.isScanning" @click="scan.openDialog()">
          <Radar :class="store.isScanning && 'animate-spin'" aria-hidden="true" />{{ store.isScanning ? t('dashboard.scanning') : t('dashboard.scan') }}
        </Button>
      </template>
      <template v-else>
        <Button v-if="selectedIds.size > 0" variant="danger" @click="bulkDelete">
          <Trash2 aria-hidden="true" />{{ t('dashboard.delete_selected', { count: selectedIds.size }) }}
        </Button>
        <Button v-if="viewMode === 'grid'" :title="t('dashboard.compact_hint')" @click="compactAll">
          <LayoutGrid aria-hidden="true" />{{ t('dashboard.compact') }}
        </Button>
        <Button @click="resetLayout"><RotateCcw aria-hidden="true" />{{ t('dashboard.reset_layout') }}</Button>
        <Button variant="primary" @click="toggleEdit"><Check aria-hidden="true" />{{ t('dashboard.edit_finish') }}</Button>
      </template>
    </PageHeader>

    <!-- Status first: the one-line answer, the status board, what needs attention, then the orbit map -->
    <template v-if="store.loaded && store.totalCount > 0 && !editMode">
      <div class="space-y-3">
        <NetworkPulse v-if="!isMobile" data-tour="dashboard-pulse" :devices="store.devices" :updated="store.lastUpdated" :failed="!!store.error" @open="(d) => openEditor(d)" />
        <LineStatusBoard v-if="store.subnets.length > 0" data-tour="dashboard-lines" :subnets="store.subnets" :devices="store.devices" :active="lineFilter" @select="(id) => (lineFilter = id)" />
        <MacConflictsPanel
          v-if="store.macConflicts.length > 0"
          :groups="store.macConflicts"
          @open-device="(id) => openDeviceById(id)"
          @resolved="store.loadData(true)"
        />
      </div>
      <!-- Collapsed banner: slim bar when the orbit map and notices are folded away -->
      <div
        v-if="orbitCollapsed"
        class="flex items-center justify-between rounded-lg border border-line bg-surface/60 px-4 py-2 transition-colors hover:border-line-strong hover:bg-surface"
      >
        <button
          type="button"
          class="group/toggle flex min-w-0 flex-1 items-center gap-2.5 text-left text-xs font-semibold text-fg"
          @click="orbitCollapsed = false"
        >
          <ChevronRight class="size-4 shrink-0 text-fg-subtle transition-transform group-hover/toggle:text-fg" aria-hidden="true" />
          <Orbit class="size-4 shrink-0 text-accent-text" aria-hidden="true" />
          <span class="truncate">{{ t('gv.dashboard.orbit_section') }}</span>
          <span class="rounded bg-raised px-1.5 py-0.5 font-mono text-micro tabular text-fg-subtle">
            {{ t('gv.plan.live', { online: store.onlineCount, total: store.totalCount }) }}
          </span>
          <span
            v-if="noticeCount > 0"
            class="rounded bg-warn/20 px-1.5 py-0.5 font-mono text-micro font-medium text-warn-text tabular"
          >
            {{ noticeCount }} {{ t('gv.notices.title') }}
          </span>
        </button>
        <Button variant="ghost" size="sm" class="h-7 gap-1 text-xs" @click="orbitCollapsed = false">
          <ChevronDown class="size-3.5" aria-hidden="true" />
          {{ t('gv.dashboard.expand') }}
        </Button>
      </div>

      <!-- Notices left of the map from xl, so reading, tab and screen order are the same -->
      <div v-show="!orbitCollapsed" class="grid gap-4 xl:grid-cols-[22rem_minmax(0,1fr)]">
        <ServiceNotices
          :class="isWide && 'max-h-[32rem]'"
          :limit="isWide ? undefined : STACKED_NOTICES"
          :devices="store.devices"
          @open-device="(d) => openEditor(d)"
          @open-updates="updateCenterOpen = true"
          @open-patches="router.push('/agents')"
        />
        <!-- Title and edit link sit above the map: on top of it the map's own search covered them -->
        <div data-tour="dashboard-orbit" class="gl-card flex h-[24rem] flex-col overflow-hidden md:h-[32rem]">
          <div class="flex items-center justify-between gap-3 border-b border-line px-4 py-2.5">
            <div class="min-w-0">
              <p class="text-sm font-semibold text-fg">{{ t('gv.plan.title') }}</p>
              <p class="text-xs text-fg-subtle">{{ t('gv.plan.live', { online: store.onlineCount, total: store.totalCount }) }}</p>
            </div>
            <div class="flex items-center gap-2">
              <RouterLink to="/topology" class="inline-flex h-8 shrink-0 items-center max-md:h-11 gap-1.5 rounded-md border border-line bg-surface px-2.5 text-xs font-semibold text-fg hover:border-line-strong">
                <Pencil class="size-3.5" aria-hidden="true" />{{ t('gv.plan.edit') }}
              </RouterLink>
              <Button
                variant="ghost"
                size="sm"
                class="h-8 gap-1.5 text-xs text-fg-subtle hover:text-fg"
                :title="t('gv.dashboard.collapse_orbit')"
                @click="orbitCollapsed = true"
              >
                <ChevronUp class="size-3.5" aria-hidden="true" />{{ t('gv.dashboard.collapse') }}
              </Button>
            </div>
          </div>
          <div class="min-h-0 flex-1">
            <OrbitMap flow-id="dashboard-plan" @open-device="(d) => openEditor(d)" />
          </div>
        </div>
      </div>
    </template>

    <!-- Active Filter Bar -->
    <div v-if="filtering" class="flex flex-wrap items-center gap-2">
      <span class="text-xs text-fg-subtle" role="status">{{ t('gv.dashboard.matches', { count: filteredDevices.length, total: store.totalCount }) }}</span>
      <Button variant="ghost" size="sm" @click="clearFilters">
        <X aria-hidden="true" />{{ t('gv.dashboard.clear_filter') }}
      </Button>
    </div>

    <!-- States -->
    <div v-if="store.isLoading && !store.loaded" class="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4" aria-busy="true" :aria-label="t('dashboard.loading')">
      <Skeleton v-for="i in 8" :key="i" class="h-40" />
    </div>
    <div v-else-if="store.error && !store.loaded" class="gl-card">
      <ErrorState :message="store.error" @retry="store.loadData()" />
    </div>
    <div v-else-if="store.totalCount === 0" class="gl-card">
      <EmptyState :icon="Server" :title="t('dashboard.no_devices_title')" :description="t('dashboard.no_devices_text')">
        <Button variant="primary" data-tour="dashboard-scan" @click="scan.openDialog()"><Radar aria-hidden="true" />{{ t('dashboard.scan_now') }}</Button>
      </EmptyState>
    </div>
    <div v-else-if="filtering && filteredDevices.length === 0" class="gl-card">
      <EmptyState compact :icon="Search" :title="t('gv.dashboard.no_match')">
        <Button size="sm" @click="clearFilters">{{ t('gv.dashboard.clear_filter') }}</Button>
      </EmptyState>
    </div>

    <div v-else class="space-y-7">
      <GroupSection
        v-for="({ group, devices }, index) in sections"
        :key="group ? group.id : 'none'"
        ref="groupRefs"
        :data-tour="index === 0 ? 'dashboard-devices' : undefined"
        :group="group"
        :devices="devices"
        :is-first="index === 0"
        :is-last="group ? store.sortedGroups.findIndex((g) => g.id === group.id) === store.sortedGroups.length - 1 : true"
        :collapsed="collapsed.includes(keyOf(group ? group.id : null))"
        :edit-mode="editMode"
        :filtering="filtering"
        :view-mode="viewMode"
        :selected-ids="selectedIds"
        @toggle="toggleGroup(group ? group.id : null)"
        @move="(direction) => moveGroup(group ? group.id : null, direction)"
        @select="toggleSelected"
        @edit="(device) => openEditor(device)"
        @refresh="store.loadData(true)"
        @tile-change="saveTile"
        @tile-moved="moveTile"
      />
    </div>

    <ScanDialog v-model:open="scan.dialogOpen.value" :targets="scan.targets.value" :starting="scan.starting.value" @start="scan.startScan" />
    <AgentUpdateCenter v-model:open="updateCenterOpen" :devices="store.devices" @complete="store.loadData(true)" />
    <DeviceEditor
      v-if="editorDevice"
      v-model:open="editorOpen"
      :device="editorDevice"
      :initial-tab="editorTab"
      @saved="store.loadData(true)"
      @after-leave="editorDevice = null"
    />
  </div>
</template>
