<script setup lang="ts">
import { cn } from '@/lib/utils';
import { FIELD_CLASSES } from '@/lib/fieldClasses';

defineOptions({ inheritAttrs: false });

const model = defineModel<string | null>();
const props = defineProps<{ class?: string; mono?: boolean; invalid?: boolean }>();
</script>

<template>
  <textarea
    v-model="model"
    v-bind="$attrs"
    :aria-invalid="props.invalid || undefined"
    :class="
      cn(
        FIELD_CLASSES,
        'min-h-20 py-2',
        props.mono && 'font-mono text-xs',
        props.class,
      )
    "
  />
</template>
