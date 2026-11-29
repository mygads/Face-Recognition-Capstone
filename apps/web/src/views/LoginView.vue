<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { isSafeRedirectPath } from '../router/index'
import { useAuthStore } from '../stores/auth'
import UiButton from '../components/ui/UiButton.vue'
import UiCard from '../components/ui/UiCard.vue'
import UiField from '../components/ui/UiField.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'
import UiInput from '../components/ui/UiInput.vue'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const email = ref('')
const password = ref('')

async function submitLogin(): Promise<void> {
  try {
    await auth.login(email.value, password.value)
    if (auth.passwordChangeRequired) {
      await router.replace({ name: 'change-password' })
      return
    }
    const requestedPath = route.query.redirect
    const safeDestination =
      isSafeRedirectPath(requestedPath) && router.resolve(requestedPath).matched.length > 0
        ? requestedPath
        : { name: 'dashboard' }

    await router.replace(safeDestination)
  } catch {
    // The auth store exposes a safe, user-facing message without request data.
  } finally {
    password.value = ''
  }
}
</script>
<template>
  <UiCard class="st-login">
    <UiPageHeader
      eyebrow="Akses staf"
      title="Portal Khusus Staf"
      description="Masuk dengan akun sekolah untuk mengelola sesi praktikum dan memantau presensi."
    />
    <p v-if="route.query.passwordChanged === '1'" class="st-login__success" role="status">
      Kata sandi berhasil diperbarui. Silakan masuk kembali.
    </p>
    <form class="st-login__form" @submit.prevent="submitLogin">
      <UiField label="Email sekolah" :required="true" :error="null">
        <UiInput
          id="login-email"
          v-model="email"
          name="username"
          type="email"
          autocomplete="username"
          placeholder="nama@sekolah.edu"
          required
          :disabled="auth.isLoading"
        />
      </UiField>
      <UiField label="Kata sandi" :required="true" :error="auth.errorMessage">
        <UiInput
          id="login-password"
          v-model="password"
          name="password"
          type="password"
          autocomplete="current-password"
          placeholder="Masukkan kata sandi"
          required
          :invalid="Boolean(auth.errorMessage)"
          :disabled="auth.isLoading"
        />
      </UiField>
      <UiButton type="submit" variant="primary" :disabled="auth.isLoading">
        {{ auth.isLoading ? 'Memverifikasi…' : 'Masuk' }}
      </UiButton>
    </form>
  </UiCard>
</template>

<style scoped>
.st-login__form {
  display: grid;
  gap: var(--st-space-md);
  margin-top: var(--st-space-md);
}
.st-login__success {
  margin: 0 0 var(--st-space-sm);
  padding: 10px 12px;
  border-radius: var(--st-radius-sm);
  background: var(--st-success-tint);
  color: var(--st-success);
  font-size: 0.82rem;
  font-weight: 600;
}
.st-login :deep(.st-btn) {
  width: 100%;
}
</style>
