<script setup lang="ts">
import { defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { getCaptureCapabilities, type CaptureCapabilities } from '../api/browserCapture'
import { useAuthStore } from '../stores/auth'
import { UiButton, UiPageHeader } from '../components/ui'

const EdgePreview = defineAsyncComponent(() => import('./CameraPreviewView.vue'))
const BrowserPreview = defineAsyncComponent(() => import('./BrowserCaptureView.vue'))
const auth = useAuthStore()
const profile = ref<CaptureCapabilities['deployment_profile'] | null>(null)
const loading = ref(true)
const error = ref('')
let epoch = 0

async function refresh() {
  const current = ++epoch
  profile.value = null
  loading.value = true
  error.value = ''
  try {
    const result = await getCaptureCapabilities()
    if (current !== epoch) return
    if (!['AI_EDGE', 'AI_CENTRAL', 'AI_WEB_CENTRAL'].includes(result.deployment_profile))
      throw new Error('Profil tidak dikenal')
    profile.value = result.deployment_profile
  } catch {
    if (current === epoch)
      error.value = 'Profil AI tidak dapat dipastikan. Muat ulang sebelum membuka kamera.'
  } finally {
    if (current === epoch) loading.value = false
  }
}
onMounted(refresh)
watch(() => auth.account?.id, refresh)
onBeforeUnmount(() => {
  epoch++
})
</script>

<template>
  <EdgePreview v-if="profile === 'AI_EDGE'" />
  <BrowserPreview v-else-if="profile === 'AI_WEB_CENTRAL'" preview-only />
  <div v-else class="st-page">
    <UiPageHeader
      eyebrow="Infrastruktur"
      title="Preview Kamera"
      description="Kamera sesuai profil instalasi aktif."
    />
    <p v-if="loading" role="status">Memeriksa profil AI...</p>
    <template v-else-if="error">
      <p class="st-alert st-alert--error" role="alert">{{ error }}</p>
      <UiButton variant="secondary" @click="refresh">Muat ulang</UiButton>
    </template>
    <template v-else-if="profile === 'AI_CENTRAL'">
      <section class="master-data__panel">
        <h2>AI Central / STB Gateway</h2>
        <p>
          Preview identitas lintas kelas melalui gateway belum didukung. Periksa status perangkat
          dan kamera pada menu Perangkat. Uji kamera browser bukan pengujian kamera STB dan tidak
          mencatat presensi.
        </p>
        <RouterLink class="st-btn st-btn--secondary" :to="{ name: 'devices' }"
          >Periksa perangkat STB</RouterLink
        >
      </section>
    </template>
  </div>
</template>
