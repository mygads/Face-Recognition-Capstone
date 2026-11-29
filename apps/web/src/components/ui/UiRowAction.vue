<script setup lang="ts">
import { RouterLink, type RouteLocationRaw } from 'vue-router'

defineProps<{
  icon: 'view' | 'edit' | 'delete' | 'history' | 'key' | 'camera' | 'toggle' | 'add' | 'remove'
  title: string
  to?: RouteLocationRaw
  danger?: boolean
  disabled?: boolean
}>()
</script>

<template>
  <component
    :is="to ? RouterLink : 'button'"
    class="st-row-action"
    :class="{ 'st-row-action--danger': danger }"
    :to="to"
    :type="to ? undefined : 'button'"
    :disabled="to ? undefined : disabled"
    :title="title"
  >
    <svg
      aria-hidden="true"
      focusable="false"
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="1.8"
      stroke-linecap="round"
      stroke-linejoin="round"
    >
      <g v-if="icon === 'view'">
        <path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12Z" />
        <circle cx="12" cy="12" r="2.5" />
      </g>
      <g v-else-if="icon === 'edit'">
        <path d="m14 6 4 4M4 20l4.5-1 11-11a2.8 2.8 0 0 0-4-4l-11 11L4 20Z" />
      </g>
      <g v-else-if="icon === 'delete'">
        <path d="M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7" />
      </g>
      <g v-else-if="icon === 'history'">
        <path d="M3 12a9 9 0 1 1 2.6 6.4M3 6v6h6m3-5v5l3 2" />
      </g>
      <g v-else-if="icon === 'key'">
        <path d="M14 3a5 5 0 0 0-4.6 7L3 16.5V21h4v-3h3v-3l2.9-2.9A5 5 0 1 0 14 3Z" />
        <circle cx="15" cy="7.5" r="0.5" />
      </g>
      <g v-else-if="icon === 'camera'">
        <path d="M4 6h12v12H4zM16 10l4-2v8l-4-2" />
      </g>
      <g v-else-if="icon === 'toggle'">
        <rect x="2" y="7" width="20" height="10" rx="5" />
        <circle cx="8" cy="12" r="2" />
      </g>
      <path v-else-if="icon === 'add'" d="M12 5v14M5 12h14" />
      <path v-else d="M5 12h14" />
    </svg>
    <span><slot /></span>
  </component>
</template>

<style scoped>
.st-row-action {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.375rem;
  min-block-size: 2.25rem;
  margin-block: 0.125rem;
  margin-inline-start: 0.25rem;
  padding: 0.25rem 0.625rem;
  border: 1px solid var(--st-outline-variant);
  border-radius: var(--st-radius-sm);
  background: var(--st-surface);
  color: var(--st-text-main);
  text-decoration: none;
  white-space: nowrap;
  vertical-align: middle;
  font: 600 0.8125rem/1.25 var(--st-font);
  cursor: pointer;
}
.st-row-action svg {
  flex: none;
}
.st-row-action:not(:disabled):hover {
  background: var(--st-surface-container-low);
}
.st-row-action:focus-visible {
  outline: 2px solid var(--st-primary-container);
  outline-offset: 2px;
}
.st-row-action:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.st-row-action--danger {
  color: var(--st-danger);
}
@media (max-width: 820px) {
  .st-row-action {
    min-block-size: 2.75rem;
  }
}
</style>
