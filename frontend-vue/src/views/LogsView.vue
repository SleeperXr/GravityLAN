<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue';
import { useSlashFocus } from '@/composables/useSlashFocus';
import { useRoute, useRouter } from 'vue-router';
import { ArrowUp, Copy, History, Loader2, Pause, Play, ScrollText, Search, Terminal, Trash2 } from 'lucide-vue-next';
import PageHeader from '@/components/ui/PageHeader.vue';
import Button from '@/components/ui/Button.vue';
import Tabs from '@/components/ui/Tabs.vue';
import AuditLog from '@/components/logstream/AuditLog.vue';
import { MAX_LINES, countLevels, filterLogs, mergeLines, parseLogMessage, type LogLevel, type LogLine, type RawLogLine } from '@/components/logstream/logModel';
import { api } from '@/api/client';
import { copyText } from '@/lib/clipboard';
import { useToast } from '@/composables/useToast';
import { usePageTour } from '@/composables/usePageTour';
import { formatDateTime, t } from '@/i18n';

/**
 * Two tabs: the live backend log over /api/logs/ws (for debugging) and the audit log (who did what).
 * The live log opens with the newest 200 lines in one message and shows the newest on top; new
 * lines come in on top, older ones load from GET /api/logs/history when scrolled to the bottom.
 * Scrolled down into older lines it holds the view until "jump to newest". Copying keeps the time
 * order (oldest first). Its stream only runs while its tab is open.
 */
const { showToast } = useToast();
const lines = ref<LogLine[]>([]);
const connected = ref(false);
const paused = ref(false);
const level = ref<'all' | 'warning' | 'error'>('all');
const search = ref('');
const searchInputRef = ref<HTMLInputElement | null>(null);
useSlashFocus(searchInputRef);
const follow = ref(true);
const box = ref<HTMLElement | null>(null);
const hasOlder = ref(false);
const loadingOlder = ref(false);
const olderFailed = ref(false);
// The backend run the lines come from: its sequence numbers start at 1 again after a restart
let stream: string | null = null;
// Older lines read on demand stay, even while following the newest, until the view is back on top
let keepOlder = false;
// Raised by Clear and a backend restart: a page of older lines asked for before is not used then
let generation = 0;
let ws: WebSocket | null = null;
let retry: number | undefined;

// The tab is in the URL (?view=audit), so it survives a reload and can be linked
const route = useRoute();
const router = useRouter();
const tab = computed<string>({
  get: () => (route.query.view === 'audit' ? 'audit' : 'live'),
  set: (next) => void router.replace({ query: next === 'audit' ? { view: 'audit' } : {} }),
});
const tabs = computed(() => [
  { value: 'live', label: t('gv.audit.tab_live'), icon: Terminal },
  { value: 'audit', label: t('gv.audit.tab_audit'), icon: ScrollText },
]);
// The tour explains the live log, so it waits until that tab is open
usePageTour('logs', () => tab.value === 'live');

function open() {
  close();
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  let token = localStorage.getItem('gravitylan_token') || '';
  if (token === 'undefined') token = '';
  const socket = new WebSocket(`${protocol}//${window.location.host}/api/logs/ws?token=${encodeURIComponent(token)}`);
  ws = socket;
  socket.onopen = () => (connected.value = true);
  socket.onclose = () => {
    if (ws !== socket) return;
    connected.value = false;
    // The backend restarted or the network blinked: try again while the stream is wanted
    if (streaming.value) retry = window.setTimeout(open, 5000);
  };
  socket.onmessage = (event) => {
    const msg = parseLogMessage(String(event.data));
    if (!msg) return;
    if (msg.kind === 'history') {
      if (msg.stream !== stream) {
        // Another backend run (a restart): its numbers mean other lines, so the view starts over
        if (stream !== null) resetLines();
        stream = msg.stream;
      }
      pending.push(...msg.lines);
      // After a reconnect the view keeps what it has; on first open the backend says what is older
      if (lines.value.length === 0) hasOlder.value = msg.more;
    } else pending.push(msg.line);
    scheduleFlush();
  };
}

// Lines that arrive together are shown together: one render per frame, not one per line (a busy
// log used to re-render the whole list for every single line)
let pending: RawLogLine[] = [];
let flushHandle: number | undefined;
function scheduleFlush() {
  if (flushHandle !== undefined) return;
  flushHandle = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(flush) : window.setTimeout(flush, 16);
}
function cancelFlush() {
  if (flushHandle === undefined) return;
  if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(flushHandle);
  window.clearTimeout(flushHandle);
  flushHandle = undefined;
}
function flush() {
  flushHandle = undefined;
  const batch = pending;
  pending = [];
  let next = mergeLines(lines.value, batch);
  // Following the newest, the list stays short; lines read further down stay until the view is back on top
  if (follow.value && !keepOlder && next.length > MAX_LINES) {
    next = next.slice(-MAX_LINES);
    hasOlder.value = true;
  }
  lines.value = next;
}

/** Prepend an older page, unless the backend restarted meanwhile (the new stream brings its own history). */
function applyOlderPage(page: Awaited<ReturnType<typeof api.getLogHistory>>) {
  if (page.stream && stream && page.stream !== stream) {
    hasOlder.value = false;
    return;
  }
  const next = mergeLines(lines.value, page.lines);
  if (next !== lines.value) {
    keepScroll = true;
    keepOlder = true;
    lines.value = next;
  }
  hasOlder.value = page.more;
}

async function loadOlder() {
  if (!hasOlder.value || loadingOlder.value || lines.value.length === 0) return;
  const asked = generation;
  loadingOlder.value = true;
  olderFailed.value = false;
  try {
    const page = await api.getLogHistory(lines.value[0].id);
    if (asked !== generation) return;
    applyOlderPage(page);
  } catch {
    if (asked === generation) olderFailed.value = true;
  } finally {
    if (asked === generation) loadingOlder.value = false;
  }
}

function resetLines() {
  generation++;
  pending = [];
  lines.value = [];
  hasOlder.value = false;
  loadingOlder.value = false;
  olderFailed.value = false;
  keepOlder = false;
}


function close() {
  window.clearTimeout(retry);
  if (!ws) return;
  const socket = ws;
  ws = null;
  socket.close();
  connected.value = false;
}

const streaming = computed(() => tab.value === 'live' && !paused.value);
watch(streaming, (on) => (on ? open() : close()), { immediate: true });
onBeforeUnmount(() => {
  close();
  cancelFlush();
});

const visible = computed(() => filterLogs(lines.value, level.value, search.value));
// Newest first: the live state is at the top, where the view opens; with a full log there is
// nothing to scroll through first (it used to start at the oldest of 500 lines)
const newestFirst = computed(() => [...visible.value].reverse());
const counts = computed(() => countLevels(lines.value));

function onScroll() {
  const el = box.value;
  if (!el) return;
  const atTop = el.scrollTop < 24;
  // Back on top after reading further down: the list may shrink to its usual length again
  if (atTop && !follow.value) keepOlder = false;
  follow.value = atTop;
  // Near the bottom: the next older lines, before the reader gets there
  if (!olderFailed.value && el.scrollHeight - el.scrollTop - el.clientHeight < 200) void loadOlder();
}

function jumpToNewest() {
  follow.value = true;
  keepOlder = false;
  if (box.value) box.value.scrollTop = 0;
}

// Reading further down, new lines arriving on top would push the text away: the view moves by
// their height, so what is being read stays where it is. At the top it simply stays at the top.
// Older lines are added at the bottom, below what is being read: nothing to shift then.
let heightBefore = 0;
let keepScroll = false;
watch(visible, () => (heightBefore = box.value?.scrollHeight ?? 0), { flush: 'pre' });
watch(visible, async () => {
  const older = keepScroll;
  keepScroll = false;
  await nextTick();
  const el = box.value;
  if (!el || older) return;
  if (follow.value) el.scrollTop = 0;
  else el.scrollTop += el.scrollHeight - heightBefore;
});

async function copyVisible() {
  const ok = await copyText(visible.value.map((l) => l.raw).join('\n'));
  showToast(ok ? 'success' : 'error', t('common.copy'), ok ? t('gv.logs.copied', { count: visible.value.length }) : t('gv.logs.copy_failed'));
}

// INFO is most of the log, so it stays quiet; colour and weight go to what needs a look
const levelText: Record<LogLevel, string> = { debug: 'text-fg-subtle', info: 'text-fg-subtle', warning: 'font-semibold text-warn-text', error: 'font-semibold text-danger-text' };
const levelRow: Record<LogLevel, string> = { debug: '', info: '', warning: 'bg-warn/[0.06]', error: 'bg-danger/[0.08]' };
const levelLabel: Record<LogLevel, string> = { debug: 'DEBUG', info: 'INFO', warning: 'WARN', error: 'ERROR' };
// Times arrive in UTC and are shown in the chosen time zone, like everywhere else in the UI; 24-hour
// clock so the column keeps its width. A time without a zone (older backend) is shown as written.
const shortTime = (line: LogLine) =>
  line.date ? formatDateTime(line.date, { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }) : (line.time ?? '').slice(11, 19);
const fullTime = (line: LogLine) =>
  line.date ? formatDateTime(line.date, { dateStyle: 'medium', timeStyle: 'long' }) : (line.time ?? '');
</script>

<template>
  <div class="mx-auto flex h-full min-h-[30rem] max-w-[1800px] flex-col gap-4 px-4 py-5 md:px-8 md:py-7">
    <PageHeader tour="logs" :title="t('sidebar.logs')" :description="tab === 'audit' ? t('gv.audit.subtitle') : t('gv.logs.subtitle')">
      <span v-if="tab === 'live'" class="flex items-center gap-2 text-xs font-medium" :class="connected ? 'text-accent-text' : paused ? 'text-fg-subtle' : 'text-danger-text'" role="status">
        <span class="size-2 rounded-full" :class="connected ? 'bg-accent shadow-[0_0_8px_var(--gl-accent)]' : paused ? 'bg-fg-subtle' : 'bg-danger'" aria-hidden="true" />
        {{ connected ? t('gv.logs.live') : paused ? t('gv.logs.paused') : t('gv.logs.reconnecting') }}
      </span>
    </PageHeader>

    <Tabs v-model="tab" data-tour="logs-tabs" :tabs="tabs" :label="t('sidebar.logs')" list-class="px-0">
      <template #live>
    <!-- h-full: the tab panel is no flex container, so without it the log grows with every line and the page scrolls instead -->
    <div class="flex h-full min-h-0 flex-col gap-4 pt-4">
    <div class="flex flex-wrap items-center gap-2">
      <div data-tour="logs-level" class="flex rounded-md border border-line bg-sunken p-0.5" role="group" :aria-label="t('gv.logs.level')">
        <button
          v-for="opt in (['all', 'warning', 'error'] as const)"
          :key="opt"
          type="button"
          class="gl-hit inline-flex h-8 items-center gap-1.5 rounded-[7px] px-3 text-xs font-semibold transition-colors"
          :class="level === opt ? 'bg-control text-fg shadow-sm' : 'text-fg-subtle hover:text-fg'"
          :aria-pressed="level === opt"
          @click="level = opt"
        >
          {{ t(`gv.logs.level_${opt}`) }}
          <span v-if="opt !== 'all' && counts[opt] > 0" class="rounded-sm px-1 font-mono text-micro" :class="opt === 'error' ? 'bg-danger/15 text-danger-text' : 'bg-warn/15 text-warn-text'">{{ counts[opt] }}</span>
        </button>
      </div>
      <label class="relative min-w-0 flex-1 sm:max-w-xs">
        <span class="sr-only">{{ t('gv.logs.search') }}</span>
        <Search class="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-fg-subtle" aria-hidden="true" />
        <input ref="searchInputRef" v-model="search" type="search" :placeholder="t('gv.logs.search')" class="h-9 max-md:h-11 w-full rounded-md border border-field-line bg-surface pr-3 pl-9 text-sm text-fg placeholder:text-fg-subtle hover:border-fg-subtle focus:border-accent focus:outline-none" />
      </label>
      <div class="ml-auto flex gap-1">
        <Button data-tour="logs-pause" size="icon" variant="ghost" :aria-label="paused ? t('common.resume') : t('common.pause')" :title="paused ? t('common.resume') : t('common.pause')" :aria-pressed="paused" @click="paused = !paused">
          <component :is="paused ? Play : Pause" aria-hidden="true" />
        </Button>
        <Button size="icon" variant="ghost" :aria-label="t('common.copy')" :title="t('common.copy')" :disabled="visible.length === 0" @click="copyVisible"><Copy aria-hidden="true" /></Button>
        <Button size="icon" variant="danger-ghost" :aria-label="t('common.clear')" :title="t('common.clear')" :disabled="lines.length === 0" @click="resetLines"><Trash2 aria-hidden="true" /></Button>
      </div>
    </div>

    <section class="gl-card relative flex min-h-0 flex-1 flex-col overflow-hidden" :aria-label="t('settings.live_logs_title')">
      <div ref="box" class="min-h-0 flex-1 overflow-auto bg-sunken py-2 font-mono text-xs leading-relaxed" role="log" aria-live="off" tabindex="0" @scroll="onScroll">
        <p v-if="lines.length === 0" class="px-4 py-3 text-fg-subtle italic">{{ paused ? t('gv.logs.paused_hint') : t('gv.logs.waiting') }}</p>
        <p v-else-if="visible.length === 0" class="px-4 py-3 text-fg-subtle italic">{{ t('gv.logs.no_match') }}</p>
        <div
          v-for="line in newestFirst"
          :key="line.id"
          class="grid grid-cols-[auto_1fr] gap-x-3 px-4 py-px hover:bg-control-hover/60 sm:grid-cols-[4.5rem_3.5rem_minmax(0,11rem)_1fr]"
          :class="line.level ? levelRow[line.level] : ''"
        >
          <template v-if="line.time">
            <time class="text-fg-subtle tabular" :datetime="line.date?.toISOString()" :title="fullTime(line)">{{ shortTime(line) }}</time>
            <span :class="line.level ? levelText[line.level] : 'text-fg-subtle'">{{ line.level ? levelLabel[line.level] : '' }}</span>
            <!-- Phones: the source took a line of its own on every entry; it stays in the tooltip of wider screens -->
            <span class="truncate text-fg-subtle max-sm:hidden" :title="line.correlationId ? `${line.logger} · ${line.correlationId}` : (line.logger ?? undefined)">{{ line.logger }}</span>
            <span class="col-span-2 [overflow-wrap:anywhere] whitespace-pre-wrap text-fg sm:col-span-1">{{ line.message }}</span>
          </template>
          <span v-else class="col-span-full [overflow-wrap:anywhere] whitespace-pre-wrap" :class="line.level ? levelText[line.level] : 'text-fg-muted'">{{ line.raw }}</span>
        </div>
        <div v-if="lines.length > 0" class="flex items-center gap-2 px-4 pt-2 pb-1 font-sans text-fg-subtle">
          <template v-if="hasOlder">
            <Loader2 v-if="loadingOlder" class="size-3.5 animate-spin" aria-hidden="true" />
            <span v-if="loadingOlder">{{ t('gv.logs.loading_older') }}</span>
            <template v-else>
              <span v-if="olderFailed" class="text-danger-text">{{ t('gv.logs.older_failed') }}</span>
              <Button size="sm" variant="ghost" @click="loadOlder"><History aria-hidden="true" />{{ t('gv.logs.load_older') }}</Button>
            </template>
          </template>
          <span v-else class="italic">{{ t('gv.logs.start_of_log') }}</span>
        </div>
      </div>
      <Button v-if="!follow && visible.length > 0" size="sm" variant="primary" class="absolute top-4 right-4 shadow-pop" @click="jumpToNewest">
        <ArrowUp aria-hidden="true" />{{ t('gv.logs.jump') }}
      </Button>
    </section>
    </div>
      </template>
      <template #audit>
        <AuditLog />
      </template>
    </Tabs>
  </div>
</template>
