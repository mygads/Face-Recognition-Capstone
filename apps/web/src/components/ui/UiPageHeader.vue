<script setup lang="ts">
defineProps<{ title: string; description?: string; eyebrow?: string }>()
</script>

<template>
  <header class="st-pagehead">
    <div class="st-pagehead__text">
      <p v-if="eyebrow" class="st-pagehead__eyebrow">{{ eyebrow }}</p>
      <h1 class="st-pagehead__title">{{ title }}</h1>
      <p v-if="description" class="st-pagehead__desc">{{ description }}</p>
    </div>
    <div v-if="$slots.actions" class="st-pagehead__actions"><slot name="actions" /></div>
  </header>
</template>

<style scoped>
.st-pagehead {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--st-space-md);
  margin-block-end: var(--st-space-lg);
  font-family: var(--st-font);
}
.st-pagehead__text {
  flex: 1 1 24rem;
  min-width: 0;
}
.st-pagehead__eyebrow {
  margin: 0 0 4px;
  font-size: var(--st-font-eyebrow);
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--st-text-muted);
}
.st-pagehead__title {
  margin: 0;
  font-size: var(--st-font-page-title);
  line-height: var(--st-leading-title);
  overflow-wrap: anywhere;
  font-weight: 700;
  color: var(--st-text-main);
  letter-spacing: -0.01em;
}
.st-pagehead__desc {
  margin: var(--st-space-sm) 0 0;
  max-width: 75ch;
  font-size: var(--st-font-body);
  line-height: var(--st-leading-body);
  overflow-wrap: anywhere;
  color: var(--st-text-muted);
}
.st-pagehead__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  max-width: 100%;
  gap: var(--st-space-sm);
}
@media (max-width: 640px) {
  .st-pagehead {
    margin-block-end: var(--st-space-md);
  }
  .st-pagehead__text,
  .st-pagehead__actions {
    flex-basis: 100%;
  }
  /* Slot markup is authored by the view; :slotted applies these rules to it. */
  .st-pagehead__actions :slotted(*) {
    flex: 1 1 11rem;
    max-width: 100%;
    min-width: 0;
    white-space: normal;
  }
}
</style>
