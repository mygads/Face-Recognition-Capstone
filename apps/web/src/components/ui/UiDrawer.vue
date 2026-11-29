<script setup lang="ts">
import { ref, useId } from 'vue'
import { useDialogFocus } from './useDialogFocus'

defineProps<{ title: string; subtitle?: string }>()
const emit = defineEmits<{ close: [] }>()
const drawer = ref<HTMLElement | null>(null)
const panel = ref<HTMLElement | null>(null)
const titleId = useId()
const subtitleId = useId()
useDialogFocus(drawer, panel, () => emit('close'))
</script>

<template>
  <div
    ref="drawer"
    class="st-drawer"
    role="dialog"
    aria-modal="true"
    :aria-labelledby="titleId"
    :aria-describedby="subtitle ? subtitleId : undefined"
  >
    <button
      class="st-drawer__backdrop"
      type="button"
      aria-label="Tutup panel"
      tabindex="-1"
      @click="$emit('close')"
    />
    <div ref="panel" class="st-drawer__panel" tabindex="-1">
      <header class="st-drawer__head">
        <div>
          <h2 :id="titleId" class="st-drawer__title">{{ title }}</h2>
          <p v-if="subtitle" :id="subtitleId" class="st-drawer__subtitle">{{ subtitle }}</p>
        </div>
        <button class="st-drawer__close" type="button" aria-label="Tutup" @click="$emit('close')">
          <span class="st-material-icon" aria-hidden="true">close</span>
        </button>
      </header>
      <div class="st-drawer__body"><slot /></div>
      <footer v-if="$slots.footer" class="st-drawer__foot"><slot name="footer" /></footer>
    </div>
  </div>
</template>

<style scoped>
.st-drawer {
  position: fixed;
  inset: 0;
  z-index: 60;
  font-family: var(--st-font);
}
.st-drawer__backdrop {
  position: absolute;
  inset: 0;
  background: rgb(22 37 37 / 0.45);
  border: 0;
  cursor: pointer;
}
.st-drawer__panel {
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  width: min(480px, 100%);
  background: var(--st-surface);
  box-shadow: var(--st-shadow-md);
  display: flex;
  flex-direction: column;
  outline: none;
}
.st-drawer__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 20px 12px;
  border-bottom: 1px solid var(--st-border);
}
.st-drawer__head > :first-child {
  min-inline-size: 0;
  overflow-wrap: anywhere;
}
.st-drawer__title {
  margin: 0;
  font-size: var(--st-font-section-title);
  line-height: var(--st-leading-section-title);
  letter-spacing: -0.01em;
  font-weight: 700;
  color: var(--st-text-main);
}
.st-drawer__subtitle {
  margin: 4px 0 0;
  font-size: var(--st-font-section-subtitle);
  color: var(--st-text-muted);
}
.st-drawer__close {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  min-width: 2.75rem;
  min-height: 2.75rem;
  border: 0;
  background: transparent;
  cursor: pointer;
  color: var(--st-text-muted);
  padding: 4px;
}
.st-drawer__body {
  flex: 1;
  min-inline-size: 0;
  overflow-wrap: anywhere;
  overflow: auto;
  padding: 16px 20px;
}
.st-drawer__foot {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 20px 16px;
  border-top: 1px solid var(--st-border);
}
</style>
