<script setup lang="ts">
import { ref, useId } from 'vue'
import { useDialogFocus } from './useDialogFocus'

withDefaults(defineProps<{ title: string; wide?: boolean; alert?: boolean }>(), {
  wide: false,
  alert: false,
})
const emit = defineEmits<{ close: [] }>()
const modal = ref<HTMLElement | null>(null)
const box = ref<HTMLElement | null>(null)
const titleId = useId()
useDialogFocus(modal, box, () => emit('close'))
</script>

<template>
  <div
    ref="modal"
    class="st-modal"
    :role="alert ? 'alertdialog' : 'dialog'"
    aria-modal="true"
    :aria-labelledby="titleId"
  >
    <button
      class="st-modal__backdrop"
      type="button"
      aria-label="Tutup dialog"
      tabindex="-1"
      @click="$emit('close')"
    />
    <div ref="box" class="st-modal__box" :class="{ 'st-modal__box--wide': wide }" tabindex="-1">
      <header class="st-modal__head">
        <h2 :id="titleId" class="st-modal__title">{{ title }}</h2>
        <button class="st-modal__close" type="button" aria-label="Tutup" @click="$emit('close')">
          <span class="st-material-icon" aria-hidden="true">close</span>
        </button>
      </header>
      <div class="st-modal__body"><slot /></div>
      <footer v-if="$slots.footer" class="st-modal__foot"><slot name="footer" /></footer>
    </div>
  </div>
</template>

<style scoped>
.st-modal {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: grid;
  place-items: center;
  padding: clamp(0.75rem, 3vw, 1.25rem);
  font-family: var(--st-font);
}
.st-modal__backdrop {
  position: absolute;
  inset: 0;
  background: rgb(22 37 37 / 0.45);
  border: 0;
  cursor: pointer;
}
.st-modal__box {
  position: relative;
  width: min(520px, 100%);
  max-height: min(86vh, 760px);
  overflow: auto;
  background: var(--st-surface);
  border-radius: var(--st-radius-lg);
  box-shadow: var(--st-shadow-md);
  padding: clamp(1rem, 4vw, 1.375rem);
  outline: none;
}
.st-modal__box--wide {
  width: min(720px, 100%);
}
.st-modal__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}
.st-modal__title {
  min-inline-size: 0;
  margin: 0;
  font-size: var(--st-font-section-title);
  line-height: var(--st-leading-section-title);
  letter-spacing: -0.01em;
  overflow-wrap: anywhere;
  font-weight: 700;
  color: var(--st-text-main);
}
.st-modal__close {
  display: inline-flex;
  flex: none;
  border: 0;
  background: transparent;
  cursor: pointer;
  color: var(--st-text-muted);
  min-width: 2.75rem;
  min-height: 2.75rem;
  align-items: center;
  justify-content: center;
}
.st-modal__body {
  min-inline-size: 0;
  overflow-wrap: anywhere;
}
.st-modal__foot {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 16px;
}
</style>
