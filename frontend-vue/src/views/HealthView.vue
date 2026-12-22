<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { ArrowDown, ArrowUp, Bell, BellOff, ChevronRight, Layers, Lock, RefreshCw, Search, ShieldAlert } from 'lucide-vue-next';
import { api } from '@/api/client';
import type { Device, DeviceHealthItem, HealthOverviewResponse } from '@/types';
import { useNetworkStore } from '@/stores/network';
import PageHeader from '@/components/ui/PageHeader.vue';
import Button from '@/components/ui/Button.vue';
import Badge from '@/components/ui/Badge.vue';
import Select from '@/components/ui/Select.vue';
import Skeleton from '@/components/ui/Skeleton.vue';
import EmptyState from '@/components/ui/EmptyState.vue';
import ErrorState from '@/components/ui/ErrorState.vue';
import HealthStatusBadge from '@/components/health/HealthStatusBadge.vue';
import PresenceFrozenBadge from '@/components/mac/PresenceFrozenBadge.vue';
import StatusMonitor from '@/components/common/StatusMonitor.vue';
import Sparkline from '@/components/health/Sparkline.vue';
import IncidentList from '@/components/health/IncidentList.vue';
import HealthDetailSheet from '@/components/health/HealthDetailSheet.vue';
import DeviceEditor from '@/components/editor/DeviceEditor.vue';
import { compareUptime, hasAgentWarning, ms, pct, periodHours, scoreText, scoreTone, sslWarnings } from '@/components/health/healthModel';
import { t } from '@/i18n';
import ResilienceCard from '@/components/health/ResilienceCard.vue';
import { queryCodecs, useQueryState } from '@/composables/useQueryState';
import { useSlashFocus } from '@/composables/useSlashFocus';
import { usePageTour } from '@/composables/usePageTour';

/** Health & availability (port of React HealthView): network score, per-device SLA table, incidents. */
type Period = '24h' | '7d' | '30d';
type Filter = 'all' | 'healthy' | 'degraded' | 'flapping' | 'critical' | 'standby';
type SortKey = 'score' | 'latency' | 'name' | 'uptime';

const store = useNetworkStore();
const data = ref<HealthOverviewResponse | null>(null);
const loading = ref(true);
const refreshing = ref(false);
const error = ref<string | null>(null);
usePageTour('health', () => !!data.value);
// Period, filter, search and sort live in the URL, so Back, a reload and a shared link keep the view
const period = useQueryState<Period>('period', '24h', queryCodecs.oneOf(['24h', '7d', '30d'] as const));
const search = useQueryState('q', '', queryCodecs.string);
const filter = useQueryState<Filter>('filter', 'all', queryCodecs.oneOf(['all', 'healthy', 'degraded', 'flapping', 'critical', 'standby'] as const));
const sortBy = useQueryState<SortKey>('sort', 'score', queryCodecs.oneOf(['score', 'latency', 'name', 'uptime'] as const));
const sortOrder = useQueryState<'asc' | 'desc'>('order', 'asc', queryCodecs.oneOf(['asc', 'desc'] as const));
const searchInputRef = ref<HTMLInputElement | null>(null);
useSlashFocus(searchInputRef);
const selected = ref<DeviceHealthItem | null>(null);
const sheetOpen = ref(false);
const editorDevice = ref<Device | null>(null);
const editorOpen = ref(false);

/** Number of the newest request: a slow answer for the period before must not replace the current one */
let latestLoad = 0;

async function load(spinner = true) {
  const request = ++latestLoad;
  if (spinner) loading.value = true;
  refreshing.value = true;
  try {
    const overview = await api.getHealthOverview(period.value);
    if (request !== latestLoad) return;
    data.value = overview;
    error.value = null;
    if (selected.value) selected.value = data.value.devices.find((d) => d.id === selected.value!.id) ?? selected.value;
  } catch (err) {
    if (request === latestLoad) error.value = (err as Error).message;
  } finally {
    if (request === latestLoad) {
      loading.value = false;
      refreshing.value = false;
    }
  }
}

let timer: number | undefined;
watch(
  period,
  () => {
    void load(true);
    window.clearInterval(timer);
    timer = window.setInterval(() => {
      // An answer that takes longer than the interval is waited for, not replaced by the next request
      if (!refreshing.value) void load(false);
    }, 30000);
  },
  { immediate: true },
);
onBeforeUnmount(() => window.clearInterval(timer));

const kpis = computed(() => data.value?.kpis);

const rows = computed(() => {
  if (!data.value) return [];
  const q = search.value.trim().toLowerCase();
  const list = data.value.devices.filter((d) => matchesFilter(d) && (!q || searchText(d).includes(q)));
  const dir = sortOrder.value === 'asc' ? 1 : -1;
  return list.sort((a, b) => compareRows(a, b, dir));
});

/** Critical includes offline devices, standby includes devices without offline alerts. */
function matchesFilter(d: DeviceHealthItem): boolean {
  if (filter.value === 'all') return true;
  if (filter.value === 'critical') return d.health_status === 'critical' || d.health_status === 'offline';
  if (filter.value === 'standby') return !d.alert_offline || d.health_status === 'standby';
  return d.health_status === filter.value;
}

const searchText = (d: DeviceHealthItem) => [d.display_name, d.ip, d.hostname, d.group_name].filter(Boolean).join(' ').toLowerCase();

function compareRows(a: DeviceHealthItem, b: DeviceHealthItem, dir: 1 | -1): number {
  if (sortBy.value === 'score') return (a.health_score - b.health_score) * dir;
  if (sortBy.value === 'latency') return ((a.latency.avg_ms ?? 999999) - (b.latency.avg_ms ?? 999999)) * dir;
  if (sortBy.value === 'uptime') {
    const cmp = compareUptime(a.uptime.uptime_pct, b.uptime.uptime_pct, dir);
    return cmp !== 0 ? cmp : a.display_name.localeCompare(b.display_name);
  }
  return a.display_name.localeCompare(b.display_name) * dir;
}

function select(device: DeviceHealthItem) {
  selected.value = device;
  sheetOpen.value = true;
}

function selectById(id: number) {
  const target = data.value?.devices.find((d) => d.id === id);
  if (target) select(target);
}

async function openEditor(id: number) {
  sheetOpen.value = false;
  const known = store.devices.find((d) => d.id === id);
  editorDevice.value = known ?? (await api.getDevice(id).catch(() => null));
  if (editorDevice.value) editorOpen.value = true;
}

const togglingAlertId = ref<number | null>(null);

async function toggleDeviceAlert(d: DeviceHealthItem) {
  if (togglingAlertId.value === d.id) return;
  togglingAlertId.value = d.id;
  try {
    await api.updateDevice(d.id, { alert_offline: !d.alert_offline });
    await load(false);
    void store.loadData(true);
  } finally {
    togglingAlertId.value = null;
  }
}

const periods: Period[] = ['24h', '7d', '30d'];
const filters: Filter[] = ['all', 'healthy', 'degraded', 'flapping', 'critical', 'standby'];
const sortOptions = computed(() => [
  { value: 'score' as SortKey, label: t('health_page.sort_score') },
  { value: 'latency' as SortKey, label: t('health_page.sort_latency') },
  { value: 'uptime' as SortKey, label: t('health_page.sort_uptime') },
  { value: 'name' as SortKey, label: t('health_page.sort_name') },
]);
</script>

<template>
  <div class="mx-auto max-w-[1800px] space-y-5 px-4 py-5 md:px-8 md:py-7">
    <PageHeader tour="health" :title="t('health_page.title')" :description="t('health_page.subtitle')">
      <div data-tour="health-period" class="flex rounded-md border border-line bg-sunken p-0.5" role="group" :aria-label="t('gv.health.period')">
        <button
          v-for="p in periods"
          :key="p"
          type="button"
          class="h-8 rounded-[7px] px-3 text-xs font-semibold tabular transition-colors max-md:h-11"
          :class="period === p ? 'bg-control text-fg shadow-sm' : 'text-fg-subtle hover:text-fg'"
          :aria-pressed="period === p"
          @click="period = p"
        >
          {{ t(`health_page.period_${p}`) }}
        </button>
      </div>
      <Button size="icon" :aria-label="t('common.retry')" :title="t('common.retry')" :disabled="refreshing" @click="load(false)">
        <RefreshCw :class="refreshing && 'animate-spin'" aria-hidden="true" />
      </Button>
    </PageHeader>

    <div data-tour="health-score" class="gl-card flex flex-wrap items-center gap-x-5 gap-y-2.5 px-4 py-3" :aria-label="t('health_page.network_health_score')">
      <div class="flex items-baseline gap-2">
        <span class="text-xs font-semibold text-fg-subtle">{{ t('health_page.network_health_score') }}</span>
        <span class="font-mono text-hero tabular" :class="scoreText(kpis?.network_health_score ?? 100)">{{ kpis?.network_health_score ?? '–' }}</span>
        <span class="font-mono text-xs text-fg-subtle">/ 100</span>
      </div>
      <span class="hidden h-4 w-px bg-line sm:inline-block" aria-hidden="true" />
      <div class="flex items-baseline gap-1.5 text-xs">
        <span class="font-mono font-semibold text-accent-text tabular">{{ kpis?.online_devices ?? 0 }}</span>
        <span class="text-fg-muted">{{ t('health_page.devices_online').toLowerCase() }}</span>
        <span class="text-fg-subtle">· <span class="font-mono">{{ kpis?.offline_devices ?? 0 }}</span> {{ t('health_page.devices_offline').toLowerCase() }}</span>
      </div>
      <span class="hidden h-4 w-px bg-line sm:inline-block" aria-hidden="true" />
      <div class="flex items-baseline gap-1.5 text-xs">
        <span class="text-fg-subtle">{{ t('health_page.devices_flapping') }}:</span>
        <span class="font-mono font-semibold tabular" :class="(kpis?.flapping_devices ?? 0) > 0 ? 'text-warn-text' : 'text-fg'">{{ kpis?.flapping_devices ?? 0 }}</span>
      </div>
      <span class="hidden h-4 w-px bg-line sm:inline-block" aria-hidden="true" />
      <div class="flex items-baseline gap-1.5 font-mono text-xs">
        <span class="font-sans text-fg-subtle">{{ t('health_page.avg_latency') }}:</span>
        <span class="font-semibold text-info-text tabular">{{ ms(kpis?.avg_latency_ms) }}</span>
        <span class="text-fg-subtle">±{{ ms(kpis?.avg_jitter_ms) }}</span>
      </div>
      <div class="ml-auto flex flex-wrap items-center gap-1.5 text-xs">
        <Badge v-if="kpis && kpis.active_issues_count > 0" tone="danger"><span class="font-mono tabular">{{ kpis.active_issues_count }}</span> {{ t('health_page.active_issues') }}</Badge>
        <Badge v-if="kpis && kpis.ssl_warning_count > 0" tone="warn"><span class="font-mono tabular">{{ kpis.ssl_warning_count }}</span> SSL</Badge>
        <Badge v-if="kpis && kpis.patch_warning_count > 0" tone="danger"><span class="font-mono tabular">{{ kpis.patch_warning_count }}</span> Patches</Badge>
        <span v-if="kpis && !kpis.active_issues_count && !kpis.ssl_warning_count && !kpis.patch_warning_count" class="text-fg-subtle">{{ t('health_page.no_security_warnings') }}</span>
      </div>
    </div>

    <ResilienceCard />

    <div class="flex flex-wrap items-center gap-2">
      <label class="relative min-w-0 flex-1 sm:max-w-xs">
        <span class="sr-only">{{ t('health_page.search_placeholder') }}</span>
        <Search class="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-fg-subtle" aria-hidden="true" />
        <input ref="searchInputRef" v-model="search" type="search" :placeholder="t('health_page.search_placeholder')" class="h-9 w-full rounded-md border border-field-line bg-surface pr-3 pl-9 max-md:h-11 text-sm text-fg placeholder:text-fg-subtle hover:border-fg-subtle focus:border-accent focus:outline-none" />
      </label>
      <!-- Wraps on phones: scrolled sideways, "Critical / Offline" sat out of view with no hint it was there -->
      <div data-tour="health-filter" class="flex max-w-full flex-wrap rounded-md border border-line bg-sunken p-0.5" role="group" :aria-label="t('gv.health.filter')">
        <button
          v-for="f in filters"
          :key="f"
          type="button"
          class="h-8 shrink-0 rounded-[7px] px-3 text-xs font-semibold transition-colors max-md:h-11"
          :class="filter === f ? 'bg-control text-fg shadow-sm' : 'text-fg-subtle hover:text-fg'"
          :aria-pressed="filter === f"
          @click="filter = f"
        >
          {{ t(`health_page.filter_${f}`) }}
        </button>
      </div>
      <div class="ml-auto flex items-center gap-2">
        <Button size="icon" :aria-label="sortOrder === 'asc' ? t('health_page.sort_asc') : t('health_page.sort_desc')" :title="sortOrder === 'asc' ? t('health_page.sort_asc') : t('health_page.sort_desc')" @click="sortOrder = sortOrder === 'asc' ? 'desc' : 'asc'">
          <component :is="sortOrder === 'asc' ? ArrowUp : ArrowDown" aria-hidden="true" />
        </Button>
        <Select v-model="sortBy" :options="sortOptions" class="w-40" :aria-label="t('gv.health.sort')" />
      </div>
    </div>

    <div v-if="loading && !data" class="space-y-2" aria-busy="true"><Skeleton v-for="i in 6" :key="i" class="h-16" /></div>
    <div v-else-if="error && !data" class="gl-card"><ErrorState :message="error" @retry="load()" /></div>
    <div v-else-if="rows.length === 0" class="gl-card"><EmptyState compact :icon="Search" :title="t('health_page.no_devices_found')" /></div>

    <template v-else>
      <!-- The fixed columns take 46 rem; below xl that left the device names no room, so the cards take over -->
      <div class="gl-card hidden overflow-x-auto xl:block">
        <table class="w-full table-fixed text-left">
          <thead>
            <tr class="border-b border-line text-xs font-semibold text-fg-subtle">
              <th class="px-5 py-3">{{ t('health_page.table_device') }}</th>
              <th class="w-52 px-4 py-3">{{ t('health_page.table_status') }}</th>
              <th class="w-48 px-4 py-3">{{ t('health_page.table_uptime') }}</th>
              <th class="w-48 px-4 py-3">{{ t('health_page.table_latency') }}</th>
              <th class="w-36 px-4 py-3">{{ t('health_page.table_services') }}</th>
              <th class="w-12" />
            </tr>
          </thead>
          <tbody class="divide-y divide-line">
            <tr
              v-for="(d, i) in rows"
              :key="d.id"
              :data-tour="i === 0 ? 'health-table' : undefined"
              class="group cursor-pointer transition-colors hover:bg-hover" :class="selected?.id === d.id && sheetOpen && 'bg-raised'" @click="select(d)">
              <td class="px-5 py-3">
                <div class="flex items-center gap-2">
                  <button type="button" class="min-w-0 truncate text-left text-sm font-semibold text-fg group-hover:text-accent-text" @click.stop="select(d)">{{ d.display_name }}</button>
                  <button
                    type="button"
                    class="inline-flex shrink-0 items-center gap-1 rounded-sm border px-1.5 py-0.5 font-sans text-micro font-semibold transition-colors"
                    :class="d.alert_offline ? 'border-accent/35 bg-accent/10 text-accent-text hover:bg-accent/20' : 'border-line-strong bg-raised text-fg-subtle hover:text-fg'"
                    :disabled="togglingAlertId === d.id"
                    :title="t('health_page.alert_offline_hint')"
                    @click.stop="toggleDeviceAlert(d)"
                  >
                    <component :is="d.alert_offline ? Bell : BellOff" class="size-3" aria-hidden="true" />
                    {{ d.alert_offline ? '24/7' : t('health_page.filter_standby') }}
                  </button>
                </div>
                <p class="mt-0.5 flex items-center gap-2 truncate font-mono text-xs text-fg-subtle">
                  {{ d.ip }}<span v-if="d.group_name" class="rounded-sm bg-raised px-1.5 font-sans text-xs text-fg-muted">{{ d.group_name }}</span>
                </p>
              </td>
              <td class="px-4 py-3">
                <!-- "Kritisch / Offline" and the score do not fit side by side in every language: the score wraps -->
                <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <HealthStatusBadge :status="d.health_status" />
                  <Badge :tone="scoreTone(d.health_score, d.health_status)" mono :title="`Health Score ${d.health_score}/100`">{{ d.health_score }}</Badge>
                  <PresenceFrozenBadge v-if="d.presence_frozen" />
                </div>
              </td>
              <td class="px-4 py-3">
                <div class="flex items-baseline justify-between text-xs">
                  <span class="font-mono text-data tabular" :class="d.uptime.uptime_pct === null ? 'text-fg-subtle' : 'text-fg'">{{ pct(d.uptime.uptime_pct, 1) }}</span>
                  <span class="font-mono text-xs text-fg-subtle">24h {{ pct(d.uptime.uptime_24h, 0) }}</span>
                </div>
                <StatusMonitor class="mt-1" compact size="sm" :bars="d.uptime.history_bars" :span-hours="periodHours(period)" :uptime="d.uptime.uptime_pct" :title="d.display_name" />
              </td>
              <td class="px-4 py-3">
                <div class="flex items-center justify-between gap-3">
                  <div class="font-mono text-xs">
                    <p class="text-data text-fg tabular">{{ ms(d.latency.current_ms) }}</p>
                    <p class="text-xs text-fg-subtle">Ø {{ ms(d.latency.avg_ms) }}<span v-if="d.latency.jitter_ms !== null"> ±{{ d.latency.jitter_ms.toFixed(1) }}</span></p>
                  </div>
                  <Sparkline :values="d.latency.sparkline" />
                </div>
              </td>
              <td class="px-4 py-3">
                <div class="flex flex-wrap items-center gap-1.5">
                  <Badge v-if="d.services.length" mono><Layers aria-hidden="true" />{{ d.services.filter((s) => s.is_up).length }}/{{ d.services.length }}</Badge>
                  <span v-else class="font-mono text-xs text-fg-subtle">–</span>
                  <Badge v-if="sslWarnings(d.services) > 0" tone="warn" :title="t('health_page.ssl_expiring_soon', { count: sslWarnings(d.services) })"><Lock aria-hidden="true" />SSL</Badge>
                  <Badge v-if="hasAgentWarning(d)" tone="danger" :title="t('health_page.agent_warning_title')"><ShieldAlert aria-hidden="true" />{{ d.agent?.reboot_required ? 'Reboot' : 'Patch' }}</Badge>
                </div>
              </td>
              <td class="pr-4 text-right"><ChevronRight class="ml-auto size-4 text-fg-subtle" aria-hidden="true" /></td>
            </tr>
          </tbody>
        </table>
      </div>

      <ul class="grid gap-2.5 lg:grid-cols-2 xl:hidden">
        <li v-for="(d, i) in rows" :key="d.id" :data-tour="i === 0 ? 'health-cards' : undefined">
          <button type="button" class="gl-card h-full w-full space-y-3 p-4 text-left" @click="select(d)">
            <div class="flex items-start gap-3">
              <div class="min-w-0 flex-1">
                <div class="flex items-center gap-2">
                  <p class="truncate text-sm font-semibold text-fg">{{ d.display_name }}</p>
                  <span
                    role="button"
                    tabindex="0"
                    class="relative inline-flex shrink-0 items-center gap-1 rounded-sm border px-1.5 py-0.5 font-sans text-micro font-semibold transition-colors after:absolute after:-inset-x-1.5 after:-inset-y-[11px] after:content-['']"
                    :class="d.alert_offline ? 'border-accent/35 bg-accent/10 text-accent-text' : 'border-line-strong bg-raised text-fg-subtle'"
                    :title="t('health_page.alert_offline_hint')"
                    @click.stop="toggleDeviceAlert(d)"
                    @keydown.enter.stop.prevent="toggleDeviceAlert(d)"
                  >
                    <component :is="d.alert_offline ? Bell : BellOff" class="size-3" aria-hidden="true" />
                    {{ d.alert_offline ? '24/7' : t('health_page.filter_standby') }}
                  </span>
                </div>
                <p class="font-mono text-xs text-fg-subtle">{{ d.ip }}</p>
              </div>
              <Badge :tone="scoreTone(d.health_score, d.health_status)" mono>{{ d.health_score }}</Badge>
            </div>
            <div class="flex items-center justify-between gap-2 text-xs">
              <span class="flex flex-wrap items-center gap-1.5">
                <HealthStatusBadge :status="d.health_status" />
                <PresenceFrozenBadge v-if="d.presence_frozen" />
              </span>
              <span class="font-mono text-data tabular" :class="d.uptime.uptime_pct === null ? 'text-fg-subtle' : 'text-fg'">{{ pct(d.uptime.uptime_pct, 1) }} <span class="text-fg-subtle">· {{ ms(d.latency.current_ms) }}</span></span>
            </div>
            <StatusMonitor compact size="sm" :focusable="false" :bars="d.uptime.history_bars" :span-hours="periodHours(period)" :uptime="d.uptime.uptime_pct" />
            <!-- The same warnings the table shows, now that the cards stand in for it up to 1280 px -->
            <div v-if="d.services.length || sslWarnings(d.services) > 0 || hasAgentWarning(d)" class="flex flex-wrap items-center gap-1.5">
              <Badge v-if="d.services.length" mono><Layers aria-hidden="true" />{{ d.services.filter((s) => s.is_up).length }}/{{ d.services.length }}</Badge>
              <Badge v-if="sslWarnings(d.services) > 0" tone="warn"><Lock aria-hidden="true" />SSL</Badge>
              <Badge v-if="hasAgentWarning(d)" tone="danger"><ShieldAlert aria-hidden="true" />{{ d.agent?.reboot_required ? 'Reboot' : 'Patch' }}</Badge>
            </div>
          </button>
        </li>
      </ul>
    </template>

    <section class="gl-card space-y-4 p-5" aria-labelledby="incidents-title">
      <div class="flex items-baseline justify-between">
        <h2 id="incidents-title" class="text-base font-semibold text-fg">{{ t('health_page.incidents_title') }}</h2>
        <span class="font-mono text-xs text-fg-subtle">{{ data?.recent_incidents?.length ?? 0 }}</span>
      </div>
      <IncidentList :incidents="data?.recent_incidents ?? []" @select="selectById" />
    </section>

    <HealthDetailSheet v-model:open="sheetOpen" :device="selected" :period="period" @updated="load(false)" @open-editor="openEditor" />
    <DeviceEditor v-if="editorDevice" v-model:open="editorOpen" :device="editorDevice" @saved="store.loadData(true); load(false)" @after-leave="editorDevice = null" />
  </div>
</template>
