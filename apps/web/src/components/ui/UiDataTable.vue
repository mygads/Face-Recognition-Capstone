<script setup lang="ts">
defineProps<{
  caption: string
  tableClass?: string
  tableTestId?: string
  busy?: boolean
  mobileScrollHint?: string
}>()
</script>

<template>
  <div
    class="st-tablewrap st-datatable"
    role="region"
    :aria-label="caption"
    :aria-busy="busy || undefined"
    tabindex="0"
  >
    <p v-if="mobileScrollHint" class="st-datatable__mobile-hint">{{ mobileScrollHint }}</p>
    <table class="st-table" :class="tableClass" :data-testid="tableTestId">
      <caption class="visually-hidden">
        {{
          caption
        }}
      </caption>
      <slot />
    </table>
  </div>
</template>

<style scoped>
.st-datatable {
  max-inline-size: 100%;
  min-inline-size: 0;
  overscroll-behavior-inline: contain;
}
.st-datatable__mobile-hint {
  display: none;
  margin: 0;
  padding: 0.5rem 0.875rem;
  border-bottom: 1px solid var(--st-border);
  background: var(--st-surface-container-low);
  color: var(--st-on-surface-variant);
  font-size: var(--st-font-small);
  line-height: 1.45;
}
@media (max-width: 640px) {
  .st-datatable__mobile-hint {
    display: block;
  }
}
.st-datatable:focus-visible {
  outline: 2px solid var(--st-primary-container);
  outline-offset: 3px;
}
.st-datatable > .st-table {
  min-inline-size: var(--st-data-table-min, 38rem);
  font-size: 0.875rem;
  line-height: 1.45;
}
.st-datatable :deep(thead th) {
  padding: 0.75rem 0.875rem;
  font-size: 0.75rem;
  font-weight: 700;
  letter-spacing: 0.03em;
}
.st-datatable :deep(tbody td) {
  padding: 0.75rem 0.875rem;
  overflow-wrap: anywhere;
}
.st-datatable :deep(.st-badge) {
  min-inline-size: max-content;
  white-space: nowrap;
  word-break: normal;
  overflow-wrap: normal;
}
.st-datatable :deep(th.st-table__actions),
.st-datatable :deep(td.st-table__actions) {
  display: table-cell;
  text-align: end;
  vertical-align: middle;
  white-space: normal;
}
.st-datatable :deep(.st-table__actions > .st-btn),
.st-datatable :deep(.st-table__actions > .st-rowbtn),
.st-datatable :deep(.st-table__actions > .st-link) {
  margin: 0.125rem;
}
.st-datatable :deep(.devices-view__actions) {
  justify-content: flex-end;
}
.st-datatable :deep(.st-table__numeric) {
  text-align: end;
  font-variant-numeric: tabular-nums;
}
.st-datatable :deep(.st-table__empty) {
  color: var(--st-text-muted);
  text-align: center;
}
.st-datatable :deep(.st-table__empty > .st-empty) {
  padding: 1.25rem 0.75rem;
}
</style>

<style>
.st-data-filter-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 13rem), 1fr));
  gap: 0.75rem;
}

.st-data-filter-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  margin-block-start: 0.75rem;
}

.st-data-toolbar {
  min-inline-size: 0;
}

.st-data-toolbar > * {
  min-inline-size: 0;
  max-inline-size: 100%;
}

@media (max-width: 575px) {
  .st-data-toolbar > .st-search,
  .st-data-toolbar > .st-select,
  .st-data-toolbar > label {
    inline-size: 100%;
  }
}
</style>
