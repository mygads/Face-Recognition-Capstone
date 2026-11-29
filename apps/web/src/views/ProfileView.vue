<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import PasswordChangeForm from '../components/PasswordChangeForm.vue'
import { useAuthStore } from '../stores/auth'
import { permissionLabel } from '../utils/permissions'
import UiButton from '../components/ui/UiButton.vue'
import UiCard from '../components/ui/UiCard.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'
import {
  ApiError,
  getOpeningPreference,
  listMyClasses,
  saveOpeningPreference,
  type SchoolClass,
} from '../api/client'

const auth = useAuthStore()
const router = useRouter()
const isTeacher = computed(() => auth.account?.roles.includes('TEACHER') ?? false)
const roleLabels: Record<string, string> = { ADMIN: 'Admin', TEACHER: 'Guru', LABORANT: 'Laboran' }
const openingMode = ref<'manual' | 'automatic'>('manual')
const prefMessage = ref<string | null>(null)
const prefReady = ref(false)
const isSaving = ref(false)
const prefError = ref<string | null>(null)
const assignedClasses = ref<SchoolClass[]>([])

function formatError(err: unknown): string {
  if (err instanceof ApiError) return err.message
  return 'Data preferensi atau penugasan belum dapat dimuat. Muat ulang halaman untuk mencoba lagi.'
}

async function load(): Promise<void> {
  if (!isTeacher.value) return
  try {
    const pref = await getOpeningPreference()
    openingMode.value = pref.opening_mode
    prefReady.value = true
    const page = await listMyClasses({ limit: 100, offset: 0 })
    assignedClasses.value = page.items
  } catch (err) {
    prefError.value = formatError(err)
  }
}

async function save(): Promise<void> {
  if (!prefReady.value || isSaving.value) return
  isSaving.value = true
  prefMessage.value = null
  prefError.value = null
  try {
    await saveOpeningPreference({ opening_mode: openingMode.value })
    prefMessage.value = 'Preferensi tersimpan. Berlaku untuk sesi berikutnya.'
  } catch (err) {
    prefError.value =
      err instanceof ApiError ? err.message : 'Preferensi belum tersimpan. Coba lagi.'
  } finally {
    isSaving.value = false
  }
}

async function finishPasswordChange(): Promise<void> {
  await auth.logout()
  await router.replace({ name: 'login', query: { passwordChanged: '1' } })
}

onMounted(() => void load())
</script>

<template>
  <div class="st-page" aria-label="Profil akun">
    <UiPageHeader
      eyebrow="Akun"
      title="Profil akun"
      description="Informasi akun, penugasan, dan preferensi sesi."
    />
    <UiCard title="Informasi akun" :subtitle="auth.account?.full_name ?? 'Akun'">
      <dl class="st-def">
        <div>
          <dt>Email</dt>
          <dd>{{ auth.account?.email }}</dd>
        </div>
        <div>
          <dt>Peran</dt>
          <dd>{{ auth.account?.roles.map((role) => roleLabels[role] ?? role).join(', ') }}</dd>
        </div>
        <div>
          <dt>Hak akses saat ini</dt>
          <dd>
            <ul class="st-chips">
              <li v-for="perm in auth.account?.permissions ?? []" :key="perm" class="st-chip">
                {{ permissionLabel(perm) }}
              </li>
            </ul>
            <span v-if="!(auth.account?.permissions ?? []).length"
              >Belum ada hak akses yang ditampilkan.</span
            >
          </dd>
        </div>
      </dl>
    </UiCard>

    <UiCard
      v-if="isTeacher"
      title="Cara sesi saya dibuka"
      subtitle="Berlaku untuk jadwal praktikum Anda sendiri."
    >
      <form @submit.prevent="save">
        <div class="st-radio-cards" role="group" aria-label="Cara sesi dibuka">
          <label
            class="st-radio-card"
            :class="{ 'st-radio-card--active': openingMode === 'manual' }"
          >
            <input
              v-model="openingMode"
              name="opening-mode"
              :disabled="!prefReady || isSaving"
              type="radio"
              value="manual"
              data-testid="opening-manual"
            />
            Saya membuka sesi sendiri
          </label>
          <label
            class="st-radio-card"
            :class="{ 'st-radio-card--active': openingMode === 'automatic' }"
          >
            <input
              v-model="openingMode"
              name="opening-mode"
              :disabled="!prefReady || isSaving"
              type="radio"
              value="automatic"
              data-testid="opening-automatic"
            />
            Sesi saya dibuka otomatis sesuai jadwal
          </label>
        </div>
        <p v-if="prefMessage" class="st-alert st-alert--success" role="status">{{ prefMessage }}</p>
        <p v-if="prefError" class="st-alert st-alert--error" role="alert">{{ prefError }}</p>
        <div class="profile-actions">
          <UiButton
            type="submit"
            variant="primary"
            :disabled="!prefReady || isSaving"
            data-testid="opening-save"
          >
            <span class="st-material-icon" aria-hidden="true">save</span
            >{{ isSaving ? 'Menyimpan…' : 'Simpan preferensi' }}
          </UiButton>
        </div>
      </form>
      <div v-if="assignedClasses.length" data-testid="profile-classes">
        <h3 class="st-section">Kelas yang ditugaskan</h3>
        <ul class="st-list">
          <li v-for="c in assignedClasses" :key="c.id" class="st-list__item">
            <span
              ><strong>{{ c.name }}</strong
              ><br /><span class="st-table__muted">{{ c.code }}</span></span
            >
          </li>
        </ul>
      </div>
    </UiCard>

    <UiCard
      title="Ubah kata sandi"
      subtitle="Gunakan kata sandi unik yang tidak dipakai pada layanan lain."
    >
      <PasswordChangeForm @saved="finishPasswordChange" />
    </UiCard>
  </div>
</template>

<style scoped>
.profile-actions {
  margin-top: var(--st-space-md);
}
.st-def dd {
  overflow-wrap: anywhere;
}
</style>
