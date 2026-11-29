<script setup lang="ts">
const schoolLogoUrl = '/logo-sekolah.png'
</script>

<template>
  <main class="auth-layout" data-testid="auth-layout">
    <div class="auth-panel">
      <header class="auth-brand">
        <img :src="schoolLogoUrl" alt="" width="60" height="60" />
        <div>
          <p class="auth-brand__name">Presensi Praktikum</p>
          <p class="auth-brand__school">SMA Taruna Nusantara Kampus Cimahi</p>
        </div>
      </header>
      <RouterView />
      <p class="auth-layout__footer">Presensi Praktikum · Sistem internal sekolah</p>
    </div>
  </main>
</template>

<style scoped>
.auth-layout {
  min-height: 100dvh;
  padding: clamp(1rem, 4vw, 2.5rem);
}
.auth-panel {
  display: grid;
  gap: var(--st-space-lg);
  width: min(100%, 440px);
  font-family: var(--st-font);
}
.auth-brand {
  display: flex;
  gap: var(--st-space-md);
  align-items: center;
}
.auth-brand img {
  object-fit: contain;
}
.auth-brand p {
  margin: 0;
}
.auth-brand__name {
  font-weight: 700;
  color: var(--st-text-main);
}
.auth-brand__school,
.auth-layout__footer {
  color: var(--st-text-muted);
  font-size: 0.8rem;
}
.auth-layout__footer {
  position: static;
  text-align: center;
}
.auth-panel :deep(.st-pagehead) {
  margin-bottom: var(--st-space-md);
}
.auth-panel :deep(.auth-card__form) {
  margin: 0;
}
</style>
