<script setup lang="ts">
import { ref } from 'vue'
import { useDialogFocus } from '../components/ui/useDialogFocus'

const emit = defineEmits<{ dismiss: [] }>()
const layer = ref<HTMLElement | null>(null)
const panel = ref<HTMLElement | null>(null)
useDialogFocus(layer, panel, () => emit('dismiss'))
</script>

<template>
  <div
    ref="layer"
    class="devices-view__modal-backdrop"
    role="presentation"
    @click.self="emit('dismiss')"
  >
    <section
      ref="panel"
      class="devices-view__credential-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="device-credential-title"
      tabindex="-1"
      data-testid="device-credential-dialog"
    >
      <slot />
    </section>
  </div>
</template>
