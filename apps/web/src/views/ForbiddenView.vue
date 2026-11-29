<script setup lang="ts">
import UiCard from '../components/ui/UiCard.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'
</script>

<template>
  <div class="st-page">
    <UiCard>
      <UiPageHeader
        eyebrow="Izin akun"
        title="Akses tidak tersedia"
        description="Halaman ini tidak termasuk dalam akses akun Anda. Kembali ke ringkasan untuk melihat menu yang tersedia."
      />
      <RouterLink class="forbidden-back" to="/app/dashboard"
        ><span class="st-material-icon" aria-hidden="true">arrow_back</span>Kembali ke ringkasan
      </RouterLink>
    </UiCard>
  </div>
</template>

<style scoped>
.forbidden-back {
  display: inline-flex;
  min-height: 44px;
  gap: 8px;
  align-items: center;
  padding: 0 16px;
  background: var(--st-secondary);
  border-radius: var(--st-radius-sm);
  color: var(--st-on-primary);
  font: 600 0.875rem var(--st-font);
  text-decoration: none;
}
.forbidden-back:hover {
  background: var(--st-primary-container);
}
.forbidden-back:focus-visible {
  outline: 2px solid var(--st-primary-container);
  outline-offset: 3px;
}
</style>
