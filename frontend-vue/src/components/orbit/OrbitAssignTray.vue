<script setup lang="ts">
import { computed, ref } from 'vue';
import { ChevronDown, GripVertical, ListChecks, PartyPopper } from 'lucide-vue-next';
import { deviceLabel } from '@/lib/networks';
import { t } from '@/i18n';
import type { OrbitBody } from './orbitModel';
import { matchesSearch } from './orbitArrange';

/**
 * Edit mode: the devices the map only guessed a place for. Each one is dragged by its handle onto a switch, access
 * point, host or the router on the map; a click on the row selects the device instead (its inspector offers the
 * same choice as a list, for keyboard and screen readers). The list dialog stays one click away for many at once.
 */
const props = defineProps<{ bodies: OrbitBody[]; nameOf: (id: number | null) => string; draggingId: number | null }>();
const emit = defineEmits<{ dragStart: [id: number, e: PointerEvent]; select: [id: number]; openList: [] }>();

const open = defineModel<boolean>('open', { default: true });
const search = ref('');
const sorted = computed(() => [...props.bodies].sort((a, b) => deviceLabel(a.device).localeCompare(deviceLabel(b.device))));
const shown = computed(() => sorted.value.filter((b) => matchesSearch(b.device, search.value)));

function onHandleDown(body: OrbitBody, e: PointerEvent) {
  if (e.button !== 0) return;
  e.preventDefault();
  emit('dragStart', body.id, e);
}
</script>

<template>
  <section
    class="absolute top-3 left-3 z-10 flex max-h-[min(26rem,45%)] w-[min(18rem,calc(100%-4.5rem))] flex-col rounded-lg border border-line-strong bg-popover/95 shadow-pop backdrop-blur"
    :aria-label="t('gv.tray.title')"
    data-test="orbit-tray"
    @pointerdown.stop
  >
    <button
      type="button"
      class="flex h-10 shrink-0 items-center gap-2 rounded-lg px-3 text-left text-sm font-semibold text-fg hover:bg-control-hover focus-visible:ring-1 focus-visible:ring-accent focus-visible:outline-none"
      :aria-expanded="open"
      data-test="orbit-tray-toggle"
      @click="open = !open"
    >
      <span class="min-w-0 flex-1 truncate">{{ t('gv.tray.title') }}</span>
      <span
        class="rounded-full px-2 py-0.5 text-xs tabular-nums"
        :class="bodies.length ? 'bg-accent/15 text-accent-text' : 'bg-sunken text-fg-subtle'"
        data-test="orbit-tray-count"
      >{{ bodies.length }}</span>
      <ChevronDown class="size-4 shrink-0 text-fg-subtle transition-transform" :class="{ 'rotate-180': !open }" aria-hidden="true" />
    </button>

    <template v-if="open">
      <div v-if="!bodies.length" class="flex items-center gap-2 px-3 pb-3 text-xs text-fg-muted" data-test="orbit-tray-empty">
        <PartyPopper class="size-4 shrink-0 text-accent-text" aria-hidden="true" />{{ t('gv.tray.empty') }}
      </div>
      <template v-else>
        <p class="px-3 pb-2 text-xs text-fg-subtle">{{ t('gv.tray.hint') }}</p>
        <!-- An active filter keeps its field, even once assigning shrank the list -->
        <div v-if="bodies.length > 6 || search" class="px-3 pb-2">
          <input
            v-model="search"
            type="search"
            class="h-8 w-full rounded-md border border-field-line bg-sunken px-2 text-xs text-fg placeholder:text-fg-subtle focus:border-accent focus:outline-none"
            :placeholder="t('gv.arrange.search')"
            :aria-label="t('gv.arrange.search')"
            data-test="orbit-tray-search"
          />
        </div>
        <ul class="min-h-0 flex-1 overflow-y-auto px-1.5 pb-1.5" data-test="orbit-tray-list">
          <li
            v-for="b in shown"
            :key="b.id"
            class="flex items-center gap-1 rounded-md hover:bg-control-hover"
            :class="draggingId === b.id && 'opacity-40'"
          >
            <span
              class="flex size-8 shrink-0 cursor-grab touch-none items-center justify-center text-fg-subtle active:cursor-grabbing"
              :title="t('gv.tray.drag', { name: deviceLabel(b.device) })"
              aria-hidden="true"
              data-test="orbit-tray-handle"
              @pointerdown="onHandleDown(b, $event)"
            >
              <GripVertical class="size-4" />
            </span>
            <button
              type="button"
              class="min-w-0 flex-1 py-1 pr-2 text-left focus-visible:ring-1 focus-visible:ring-accent focus-visible:outline-none"
              data-test="orbit-tray-item"
              @click="emit('select', b.id)"
            >
              <span class="block truncate text-sm text-fg">{{ deviceLabel(b.device) }}</span>
              <span class="block truncate text-xs text-fg-subtle">
                <span class="font-mono">{{ b.device.ip }}</span>
                <template v-if="b.parentId != null"> · {{ t('gv.tray.guessed', { name: nameOf(b.parentId) }) }}</template>
              </span>
            </button>
          </li>
          <li v-if="!shown.length" class="px-2 py-3 text-center text-xs text-fg-subtle">{{ t('gv.arrange.no_clients') }}</li>
        </ul>
      </template>
      <button
        type="button"
        class="flex h-9 shrink-0 items-center gap-2 border-t border-line px-3 text-xs text-fg-muted hover:text-fg focus-visible:ring-1 focus-visible:ring-accent focus-visible:outline-none"
        data-test="orbit-tray-list-open"
        @click="emit('openList')"
      >
        <ListChecks class="size-3.5" aria-hidden="true" />{{ t('gv.tray.open_list') }}
      </button>
    </template>
  </section>
</template>
