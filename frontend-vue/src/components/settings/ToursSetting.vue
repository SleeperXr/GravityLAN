<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { RotateCcw } from 'lucide-vue-next';
import ActionRow from '@/components/settings/ActionRow.vue';
import Button from '@/components/ui/Button.vue';
import Switch from '@/components/ui/Switch.vue';
import { useTours } from '@/stores/tours';
import { useToast } from '@/composables/useToast';
import { t } from '@/i18n';

/** Page tours: start on a page's first visit or not, and show them all again. */
const tours = useTours();
const { showToast } = useToast();
const resetting = ref(false);

onMounted(() => void tours.load());

const enabled = computed({
  get: () => !tours.state.off,
  set: (on: boolean) => void tours.setOff(!on),
});

async function reset() {
  resetting.value = true;
  const ok = await tours.resetSeen();
  resetting.value = false;
  if (ok) showToast('success', t('gv.tours.reset_done'));
  else showToast('error', t('common.error'), t('notifications.save_failed'));
}
</script>

<template>
  <ActionRow class="mt-6" :title="t('gv.tours.setting_title')" :description="t('gv.tours.setting_text')">
    <label class="inline-flex h-9 items-center gap-2 text-sm text-fg max-md:h-11">
      <Switch v-model="enabled" :disabled="!tours.loaded" :aria-label="t('gv.tours.setting_auto')" />
      {{ t('gv.tours.setting_auto') }}
    </label>
    <Button :loading="resetting" :disabled="!tours.loaded" @click="reset"><RotateCcw aria-hidden="true" />{{ t('gv.tours.reset') }}</Button>
  </ActionRow>
</template>
