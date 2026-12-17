<script setup lang="ts">
import { Check, RotateCcw } from 'lucide-vue-next';
import { t } from '@/i18n';

/** Palette swatches, a free colour picker and a reset button, as one row of a colour setting. */
defineProps<{
  palette: string[];
  /** The swatch shown as chosen, if any */
  pickedIndex: number | null;
  /** The free picker's starting colour (#rrggbb) */
  pickerValue: string;
  /** Whether a colour is set; reset is disabled without one */
  hasCustom: boolean;
  groupLabel: string;
  resetLabel: string;
}>();
const emit = defineEmits<{ pick: [index: number, color: string]; custom: [color: string]; reset: [] }>();
</script>

<template>
  <span class="flex flex-wrap items-center gap-1.5 max-md:gap-2" role="group" :aria-label="groupLabel">
    <button
      v-for="(color, i) in palette"
      :key="color"
      type="button"
      class="gl-hit grid size-6 place-items-center rounded-full max-md:size-9 ring-offset-2 ring-offset-surface transition-transform hover:scale-110 focus-visible:ring-2 focus-visible:ring-fg"
      :style="{ background: color }"
      :aria-label="t('gv.lines.slot', { n: i + 1 })"
      :aria-pressed="pickedIndex === i"
      @click="emit('pick', i, color)"
    >
      <Check v-if="pickedIndex === i" class="size-3.5 text-[#0c0f14]" :stroke-width="3" aria-hidden="true" />
    </button>
    <label class="relative grid size-6 cursor-pointer place-items-center overflow-hidden rounded-full border border-dashed border-line-strong max-md:size-9" :title="t('gv.lines.custom')">
      <span class="sr-only">{{ t('gv.lines.custom') }}</span>
      <span class="text-xs font-semibold text-fg-subtle" aria-hidden="true">+</span>
      <input type="color" class="absolute inset-0 cursor-pointer opacity-0" :value="pickerValue" @change="emit('custom', ($event.target as HTMLInputElement).value)" />
    </label>
    <button
      type="button"
      class="gl-hit ml-1 inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs transition-colors disabled:opacity-40"
      :class="hasCustom ? 'text-fg-muted hover:bg-control-hover hover:text-fg' : 'text-fg-subtle'"
      :disabled="!hasCustom"
      @click="emit('reset')"
    >
      <RotateCcw class="size-3.5" aria-hidden="true" />{{ resetLabel }}
    </button>
  </span>
</template>
