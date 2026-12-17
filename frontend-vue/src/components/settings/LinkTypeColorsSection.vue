<script setup lang="ts">
import { computed, onMounted } from 'vue';
import ColorChoice from './ColorChoice.vue';
import { LINK_TYPES } from '@/components/orbit/orbitModel';
import { linkTypeLabel } from '@/components/orbit/linkTypeLabel';
import { useAppearance } from '@/stores/appearance';
import { useToast } from '@/composables/useToast';
import { useTheme } from '@/composables/useTheme';
import { t } from '@/i18n';
import { linePaletteHex } from '@/lib/palette';

/**
 * One beam colour per connection type (10GbE, 2.5GbE, 1GbE, 100Mb, WLAN, fibre) on the orbit map.
 * Saved right away (setting `ui.link_type_colors`); a colour set on a single link still wins,
 * and without a type colour a beam keeps its network's colour.
 */
const appearance = useAppearance();
const { showToast } = useToast();
onMounted(() => void appearance.load());

const { appliedKey: theme } = useTheme();
const palette = computed(() => {
  void theme.value;
  return linePaletteHex();
});

const custom = (type: string) => appearance.linkTypeColors[type] ?? null;
const toHex = (color: string | null) => (color && /^#[0-9a-f]{6}$/i.test(color) ? color : '#2ec4a6');
const label = linkTypeLabel;

async function choose(type: string, color: string | null) {
  try {
    await appearance.setLinkTypeColor(type, color);
  } catch (err) {
    showToast('error', t('gv.link_types.title'), (err as Error).message);
  }
}
const pickedIndex = (type: string) => {
  const c = custom(type)?.toLowerCase();
  const i = palette.value.findIndex((color) => color.toLowerCase() === c);
  return i === -1 ? null : i;
};
</script>

<template>
  <fieldset class="mt-6 border-t border-line pt-5">
    <legend class="sr-only">{{ t('gv.link_types.title') }}</legend>
    <p class="text-sm font-semibold text-fg">{{ t('gv.link_types.title') }}</p>
    <p class="mt-0.5 max-w-prose text-xs leading-relaxed text-fg-subtle">{{ t('gv.link_types.desc') }}</p>

    <ul class="mt-3 divide-y divide-line">
      <li v-for="type in LINK_TYPES" :key="type" class="flex flex-wrap items-center gap-x-4 gap-y-2 py-3">
        <span class="flex min-w-0 flex-1 basis-48 items-center gap-3">
          <svg width="36" height="10" viewBox="0 0 36 10" aria-hidden="true" class="shrink-0">
            <line x1="2" y1="5" x2="34" y2="5" :stroke="custom(type) ?? 'var(--gl-fg-subtle)'" stroke-width="3" stroke-linecap="round" :stroke-dasharray="type === 'WLAN' ? '5 4' : undefined" />
          </svg>
          <span class="min-w-0">
            <span class="block truncate font-mono text-sm font-medium text-fg">{{ label(type) }}</span>
            <span class="block text-xs text-fg-subtle">{{ custom(type) ? custom(type) : t('gv.link_types.network') }}</span>
          </span>
        </span>
        <ColorChoice
          :palette="palette"
          :picked-index="pickedIndex(type)"
          :picker-value="toHex(custom(type))"
          :has-custom="!!custom(type)"
          :group-label="t('gv.link_types.for', { type: label(type) })"
          :reset-label="t('gv.link_types.reset')"
          @pick="(_, color) => choose(type, color)"
          @custom="(color) => choose(type, color)"
          @reset="choose(type, null)"
        />
      </li>
    </ul>
  </fieldset>
</template>
