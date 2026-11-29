<script setup lang="ts">
import { useRouter } from 'vue-router'
import UiCard from '../components/ui/UiCard.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'
import PasswordChangeForm from '../components/PasswordChangeForm.vue'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()

async function finishPasswordChange(): Promise<void> {
  await auth.logout()
  await router.replace({ name: 'login', query: { passwordChanged: '1' } })
}
</script>

<template>
  <UiCard>
    <UiPageHeader
      eyebrow="Keamanan akun"
      title="Buat kata sandi baru"
      description="Kata sandi sementara hanya untuk masuk pertama kali. Ganti sebelum membuka aplikasi."
    />
    <PasswordChangeForm first-login @saved="finishPasswordChange" />
  </UiCard>
</template>
