<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, defineAsyncComponent, computed } from 'vue'
import { useRoute } from 'vue-router'
import { getPublicDisplayProfile } from '../api/client'
import { UiButton } from '../components/ui'

const Display = defineAsyncComponent(() => import('./DisplayView.vue'))
const BrowserPreview = defineAsyncComponent(() => import('./BrowserCaptureView.vue'))
const route = useRoute()
const profile = ref<'AI_EDGE' | 'AI_CENTRAL' | 'AI_WEB_CENTRAL' | null>(null)
const loading = ref(true)
const failed = ref(false)
const localPreview = computed(
  () => profile.value === 'AI_WEB_CENTRAL' && route.query.preview === '1',
)
let generation = 0

async function load() {
  const current = ++generation
  loading.value = true
  failed.value = false
  profile.value = null
  try {
    const result = await getPublicDisplayProfile()
    if (current !== generation) return
    if (!['AI_EDGE', 'AI_CENTRAL', 'AI_WEB_CENTRAL'].includes(result.deployment_profile))
      throw new Error('Unknown profile')
    profile.value = result.deployment_profile
  } catch {
    if (current === generation) failed.value = true
  } finally {
    if (current === generation) loading.value = false
  }
}
onMounted(load)
onBeforeUnmount(() => {
  generation++
})
</script>

<template>
  <BrowserPreview v-if="localPreview" preview-only public-preview />
  <Display v-else-if="profile" :browser-mode="profile === 'AI_WEB_CENTRAL'" />
  <main v-else class="display-profile-state" aria-live="polite">
    <img src="/logo-sekolah.png" alt="Logo sekolah" width="64" height="64" />
    <h1>Presensi Praktikum</h1>
    <p v-if="loading" role="status">Menyiapkan layar presensi...</p>
    <template v-else-if="failed">
      <p role="alert">Profil kamera belum dapat dimuat.</p>
      <UiButton variant="primary" @click="load">Coba lagi</UiButton>
    </template>
  </main>
</template>

<style scoped>
.display-profile-state {
  min-height: 100dvh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 24px;
  background: #0b2036;
  color: #f1f5f9;
  text-align: center;
}
.display-profile-state h1,
.display-profile-state p {
  margin: 0;
}
</style>
