<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    page: number
    totalPages: number
    total?: number
    pageSize?: number
    label?: string
    disabled?: boolean
  }>(),
  { total: undefined, pageSize: undefined, label: 'data' },
)
const emit = defineEmits<{ (e: 'update:page', v: number): void }>()
const pages = computed(() => {
  const start = Math.max(1, Math.min(props.page - 2, props.totalPages - 4))
  const end = Math.min(props.totalPages, start + 4)
  return Array.from({ length: Math.max(0, end - start + 1) }, (_, index) => start + index)
})
const displayedRange = computed(() => {
  if (props.total === undefined) return ''
  if (props.total === 0) return `0 ${props.label}`
  if (!props.pageSize) return `${props.total} ${props.label}`
  const first = (props.page - 1) * props.pageSize + 1
  const last = Math.min(props.page * props.pageSize, props.total)
  return first <= last
    ? `${first}–${last} dari ${props.total} ${props.label}`
    : `${props.total} ${props.label}`
})
function selectPage(page: number): void {
  if (!props.disabled && page >= 1 && page <= props.totalPages && page !== props.page) {
    emit('update:page', page)
  }
}
</script>

<template>
  <nav class="st-pager" :aria-label="`Navigasi halaman ${label}`">
    <p class="st-pager__info" role="status">
      <span v-if="displayedRange">{{ displayedRange }}</span>
      <span v-if="totalPages > 1">Halaman {{ page }} dari {{ totalPages }}</span>
    </p>
    <div v-if="totalPages > 1" class="st-pager__btns">
      <button type="button" :disabled="disabled || page <= 1" @click="selectPage(page - 1)">
        Sebelumnya
      </button>
      <button
        v-for="p in pages"
        :key="p"
        type="button"
        :aria-label="`Halaman ${p}`"
        :aria-current="p === page ? 'page' : undefined"
        :disabled="disabled"
        @click="selectPage(p)"
      >
        {{ p }}
      </button>
      <button
        type="button"
        :disabled="disabled || page >= totalPages"
        @click="selectPage(page + 1)"
      >
        Berikutnya
      </button>
    </div>
  </nav>
</template>

<style scoped>
.st-pager {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 12px 0 0;
  font-family: var(--st-font);
}
.st-pager__info {
  display: flex;
  flex-wrap: wrap;
  gap: 0.375rem 0.875rem;
  margin: 0;
  font-size: 0.8125rem;
  color: var(--st-text-muted);
}
.st-pager__btns {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}
.st-pager__btns button {
  min-width: 44px;
  min-height: 44px;
  padding: 0 8px;
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-sm);
  background: var(--st-surface);
  cursor: pointer;
  color: var(--st-text-main);
  font: 600 0.8125rem var(--st-font);
}
.st-pager__btns button:not(:disabled):hover {
  background: var(--st-surface-container-low);
}
.st-pager__btns button:focus-visible {
  outline: 2px solid var(--st-primary-container);
  outline-offset: 2px;
}
.st-pager__btns button:disabled {
  opacity: 0.5;
  cursor: default;
}
.st-pager__btns button[aria-current='page'] {
  background: var(--st-primary-container);
  color: var(--st-on-primary-container);
}
</style>
