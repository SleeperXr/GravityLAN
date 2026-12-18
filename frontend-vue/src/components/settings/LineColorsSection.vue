<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import ColorChoice from './ColorChoice.vue';
import { api } from '@/api/client';
import type { Subnet } from '@/types';
import LineBullet from '@/components/common/LineBullet.vue';
import { lineLabel, networkColor } from '@/lib/networks';
import { LINE_REF, useAppearance } from '@/stores/appearance';
import { useToast } from '@/composables/useToast';
import { useTheme } from '@/composables/useTheme';
import { t } from '@/i18n';
import { linePaletteHex } from '@/lib/palette';

/**
 * One line colour per network, used on the network map, line signs, device chips and racks.
 * Saved right away (setting `ui.line_colors`); "Network colour" goes back to the palette slot.
 */
const appearance = useAppearance();
const { showToast } = useToast();
const subnets = ref<Subnet[]>([]);
const loaded = ref(false);

onMounted(async () => {
  await appearance.load();
  try {
    subnets.value = (await api.getSubnetsList()).sort((a, b) => (a.vlan_id ?? 0) - (b.vlan_id ?? 0) || a.cidr.localeCompare(b.cidr));
  } catch {
    subnets.value = [];
  } finally {
    loaded.value = true;
  }
});

// The palette as concrete colours of the current theme. A palette pick is stored as "line:N", so it
// follows the theme; only the free colour picker stores #rrggbb.
const { appliedKey: theme } = useTheme();
const palette = computed(() => {
  void theme.value; // light and dark have their own palette
  return linePaletteHex();
});

const bullet = (s: Subnet) => lineLabel(s);
const custom = (s: Subnet) => appearance.lineColors[String(s.id)] ?? null;
const slotRef = (i: number) => `line:${i + 1}`;
const isPicked = (s: Subnet, i: number) => {
  const c = custom(s)?.toLowerCase();
  return c === slotRef(i) || c === palette.value[i]?.toLowerCase();
};
const toHex = (color: string | null) => {
  const slot = color ? LINE_REF.exec(color) : null;
  if (slot) return palette.value[Number(slot[1]) - 1] ?? '#2ec4a6';
  return color && /^#[0-9a-f]{6}$/i.test(color) ? color : '#2ec4a6';
};

async function choose(s: Subnet, color: string | null) {
  try {
    await appearance.setLineColor(s.id, color);
  } catch (err) {
    showToast('error', t('gv.lines.colors_title'), (err as Error).message);
  }
}
const pickedIndex = (s: Subnet) => {
  const i = palette.value.findIndex((_, n) => isPicked(s, n));
  return i === -1 ? null : i;
};
</script>

<template>
  <fieldset class="mt-6 border-t border-line pt-5">
    <legend class="sr-only">{{ t('gv.lines.colors_title') }}</legend>
    <p class="text-sm font-semibold text-fg">{{ t('gv.lines.colors_title') }}</p>
    <p class="mt-0.5 max-w-prose text-xs leading-relaxed text-fg-subtle">{{ t('gv.lines.colors_desc') }}</p>

    <p v-if="loaded && subnets.length === 0" class="mt-3 text-xs text-fg-subtle">{{ t('gv.lines.colors_empty') }}</p>
    <ul v-else class="mt-3 divide-y divide-line">
      <li v-for="s in subnets" :key="s.id" class="flex flex-wrap items-center gap-x-4 gap-y-2 py-3">
        <span class="flex min-w-0 flex-1 basis-48 items-center gap-3">
          <LineBullet :color="networkColor(s.id)" :label="bullet(s)" />
          <span class="min-w-0">
            <span class="block truncate text-sm font-medium text-fg">{{ s.name || s.cidr }}</span>
            <span class="block font-mono text-xs text-fg-subtle">{{ s.cidr }}<template v-if="s.vlan_id != null"> · VLAN {{ s.vlan_id }}</template></span>
          </span>
        </span>
        <ColorChoice
          :palette="palette"
          :picked-index="pickedIndex(s)"
          :picker-value="toHex(custom(s))"
          :has-custom="!!custom(s)"
          :group-label="t('gv.lines.colors_for', { name: s.name || s.cidr })"
          :reset-label="t('gv.lines.reset')"
          @pick="(i) => choose(s, slotRef(i))"
          @custom="(color) => choose(s, color)"
          @reset="choose(s, null)"
        />
      </li>
    </ul>
  </fieldset>
</template>
