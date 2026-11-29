<script setup lang="ts">
import { computed } from 'vue';
import { orbitInk, type LightBeam, type Point } from './orbitModel';
import { beamPath } from './orbitLayout';
import { t } from '@/i18n';
import { linkTypeLabel } from './linkTypeLabel';

/**
 * Light beams (topology links) between bodies. Beams between bodies on rings around the same
 * star bend along the orbit; offline ends turn the beam red and dotted, WLAN beams are dashed. A virtual
 * link (a host's bridge to its VM or container) is thin and faint and carries no photon: there is no cable.
 * Also draws the beam being dragged out in edit mode and a traced path.
 */
const props = defineProps<{
  beams: LightBeam[];
  /** Where each body sits */
  pos: (id: number) => Point;
  /** Centre a beam bends around (the shared star), or null for a straight beam */
  centreOf: (beam: LightBeam) => Point | null;
  dim: (id: number) => number;
  /** Beams selected in edit mode (several with Ctrl/Cmd-click) */
  selectedIds: number[];
  animated: boolean;
  connecting: { from: Point; to: Point } | null;
  trace: { segments: { key: number; from: number; to: number; interrupted: boolean }[]; hops: number[] };
}>();
const isSelected = (beam: LightBeam) => props.selectedIds.includes(beam.id);
const emit = defineEmits<{ select: [id: number, e: MouseEvent] }>();

const paths = computed(() =>
  props.beams.map((beam) => ({ beam, ...beamPath(props.pos(beam.sourceId), props.pos(beam.targetId), props.centreOf(beam)) })),
);
const traceById = computed(() => new Map(paths.value.map((p) => [p.beam.id, p.d])));
const traceD = (seg: { key: number; from: number; to: number }) => traceById.value.get(seg.key) ?? `M${props.pos(seg.from).x},${props.pos(seg.from).y} L${props.pos(seg.to).x},${props.pos(seg.to).y}`;
const colourOf = (beam: LightBeam) => orbitInk(beam.interrupted ? 'var(--gl-danger)' : beam.failover ? 'var(--gl-warn)' : beam.color);
/** Beam widths follow the theme: a light ground needs a heavier line (`--gl-orbit-stroke`) */
const width = (px: number) => ({ strokeWidth: `calc(${px}px * var(--gl-orbit-stroke))` });
/**
 * A backup that has to take over is only inferred from the map's links and online states, never measured:
 * it is drawn in warn colour but stays dashed and gets no photon, so it never looks like observed traffic.
 * An idle backup is thin and dashed.
 */
const idleBackup = (beam: LightBeam) => beam.isBackup && !beam.failover;
const dashOf = (beam: LightBeam) =>
  beam.interrupted ? '2 9' : beam.failover ? '10 5' : beam.isBackup ? '3 7' : beam.isWireless ? '6 6' : undefined;
/** Photons travel only along beams that are not backups: a backup's traffic is never measured */
const showPhoton = (beam: LightBeam) => !beam.interrupted && !beam.isBackup && !beam.isVirtual;
const labelOf = (beam: LightBeam) => {
  const type = linkTypeLabel(beam.linkType);
  return beam.failover ? `${t('gv.plan.backup_needed')} · ${type}` : beam.isBackup ? `${t('gv.plan.backup')} · ${type}` : type;
};
/** The pill grows with its label (11 px mono, about 6.7 px per character) */
const pillWidth = (beam: LightBeam) => Math.max(44, Math.round(labelOf(beam).length * 6.7 + 14));
</script>

<template>
  <g class="constellation-beams">
    <g
      v-for="{ beam, d, mid } in paths"
      :key="beam.id"
      class="cursor-pointer transition-opacity duration-300"
      :style="{ opacity: dim(beam.id) }"
      @click="emit('select', beam.id, $event)"
    >
      <title v-if="beam.failover">{{ t('gv.plan.backup_needed_title') }}</title>
      <!-- Wide hit target -->
      <path :d="d" fill="none" stroke="transparent" stroke-width="20" />
      <!-- Glow -->
      <path
        :d="d"
        fill="none"
        :stroke="colourOf(beam)"
        :style="width(isSelected(beam) ? 9 : beam.isPrimaryBridge ? 6 : 4)"
        :stroke-opacity="isSelected(beam) ? 0.38 : beam.failover ? 0.32 : beam.interrupted || beam.isBackup || beam.isVirtual ? 0.08 : 0.2"
        stroke-linecap="round"
      />
      <!-- Core line -->
      <path
        :d="d"
        fill="none"
        :stroke="colourOf(beam)"
        :style="width(isSelected(beam) ? 3.2 : beam.failover ? 2.4 : beam.isBackup || beam.isVirtual ? 1.1 : beam.isPrimaryBridge ? 2.2 : 1.4)"
        :stroke-dasharray="dashOf(beam)"
        :stroke-opacity="beam.interrupted ? 0.65 : idleBackup(beam) ? 0.6 : beam.isVirtual && !isSelected(beam) ? 0.45 : 0.9"
        stroke-linecap="round"
      />
      <!-- Photon travelling along live beams -->
      <path
        v-if="showPhoton(beam) && animated"
        :d="d"
        fill="none"
        stroke="var(--gl-fg)"
        :stroke-width="beam.isPrimaryBridge ? 2.2 : 1.6"
        stroke-dasharray="8 120"
        stroke-linecap="round"
        class="photon-pulse"
      />
      <!-- Link type at the middle of the beam -->
      <g v-if="beam.linkType && (beam.isPrimaryBridge || beam.failover || isSelected(beam))" :transform="`translate(${mid.x}, ${mid.y})`">
        <rect
          :x="-pillWidth(beam) / 2"
          y="-9"
          :width="pillWidth(beam)"
          height="18"
          rx="9"
          fill="var(--gl-surface)"
          :stroke="isSelected(beam) ? 'var(--gl-fg)' : beam.failover ? 'var(--gl-warn)' : 'var(--gl-line-strong)'"
          stroke-width="1"
          :stroke-dasharray="idleBackup(beam) ? '3 3' : undefined"
        />
        <text x="0" y="3.5" text-anchor="middle" :fill="beam.failover ? 'var(--gl-warn-text)' : 'var(--gl-fg-muted)'" class="pointer-events-none font-mono text-micro font-medium">{{ labelOf(beam) }}</text>
      </g>
    </g>

    <!-- Beam being drawn in edit mode -->
    <line
      v-if="connecting"
      :x1="connecting.from.x"
      :y1="connecting.from.y"
      :x2="connecting.to.x"
      :y2="connecting.to.y"
      stroke="var(--gl-accent)"
      stroke-width="2.5"
      stroke-dasharray="6 4"
      stroke-linecap="round"
    />
  </g>

  <!-- Traced path between two bodies, numbered hop by hop -->
  <g v-if="trace.segments.length" class="trace-path pointer-events-none" aria-hidden="true">
    <template v-for="seg in trace.segments" :key="`trace-${seg.key}`">
      <path :d="traceD(seg)" fill="none" :stroke="seg.interrupted ? 'var(--gl-danger)' : 'var(--gl-accent)'" stroke-width="9" stroke-opacity="0.22" stroke-linecap="round" />
      <path :d="traceD(seg)" fill="none" :stroke="seg.interrupted ? 'var(--gl-danger)' : 'var(--gl-accent)'" stroke-width="3" stroke-dasharray="10 8" stroke-linecap="round" class="trace-flow" />
    </template>
    <g v-for="(id, i) in trace.hops" :key="`trace-hop-${id}`" :transform="`translate(${pos(id).x + 20}, ${pos(id).y - 24})`">
      <circle r="9" fill="var(--gl-accent)" />
      <text y="3.5" text-anchor="middle" fill="var(--gl-sign-ink)" class="font-mono text-micro font-bold">{{ i + 1 }}</text>
    </g>
  </g>
</template>
