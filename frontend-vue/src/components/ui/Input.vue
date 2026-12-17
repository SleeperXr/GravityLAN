<script setup lang="ts">
import { cn } from '@/lib/utils';
import { FIELD_CLASSES } from '@/lib/fieldClasses';

defineOptions({ inheritAttrs: false });

const model = defineModel<string | number | null>();
const props = defineProps<{ class?: string; mono?: boolean; invalid?: boolean }>();
</script>

<template>
  <input
    v-model="model"
    v-bind="$attrs"
    :aria-invalid="props.invalid || undefined"
    :class="
      cn(
        FIELD_CLASSES,
        'h-9 max-md:h-11 min-w-0',
        props.mono && 'font-mono',
        props.class,
      )
    "
  />
</template>
