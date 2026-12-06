<script setup lang="ts">
import { CircleHelp } from 'lucide-vue-next';
import Button from '@/components/ui/Button.vue';
import { startPageTour } from '@/composables/usePageTour';
import type { TourId } from './tours';
import { t } from '@/i18n';

/** "?" in the page header: shows the page's tour again, seen or not. */
const props = defineProps<{ tour: TourId }>();
</script>

<template>
  <Button size="icon" variant="ghost" :aria-label="t('gv.tours.start')" :title="t('gv.tours.start')" @click="startPageTour(props.tour)">
    <CircleHelp aria-hidden="true" />
  </Button>
</template>
