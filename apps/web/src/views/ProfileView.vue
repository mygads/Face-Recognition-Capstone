<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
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
type OpeningMode = 'manual' | 'automatic'
type ReadState = 'loading' | 'ready' | 'error'
const openingMode = ref<OpeningMode | null>(null)
const savedOpeningMode = ref<OpeningMode | null>(null)
const manualOpeningInput = ref<HTMLInputElement | null>(null)
const automaticOpeningInput = ref<HTMLInputElement | null>(null)
const prefState = ref<ReadState>('loading')
const prefLoadError = ref<string | null>(null)
const prefSaveError = ref<string | null>(null)
const prefMessage = ref<string | null>(null)
const isSaving = ref(false)
const classesState = ref<ReadState>('loading')
const classesError = ref<string | null>(null)
const assignedClasses = ref<SchoolClass[]>([])
const canSave = computed(
  () =>
    isTeacher.value &&
    prefState.value === 'ready' &&
    openingMode.value !== null &&
    openingMode.value !== savedOpeningMode.value &&
    !isSaving.value,
)
let disposed = false
let preferenceReadPending = false
let classesReadPending = false

function formatError(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback
}

function ownsTeacherRead(accountId: string): boolean {
  return !disposed && isTeacher.value && auth.account?.id === accountId
}

async function loadPreference(event?: MouseEvent): Promise<void> {
  const trigger = event?.currentTarget
  const accountId = auth.account?.id
  if (!accountId || !ownsTeacherRead(accountId) || preferenceReadPending || isSaving.value) return
  preferenceReadPending = true
  prefState.value = 'loading'
  try {
    const pref = await getOpeningPreference()
    if (!ownsTeacherRead(accountId)) return
    const keepKeyboardContext = trigger && document.activeElement === trigger
    openingMode.value = pref.opening_mode
    savedOpeningMode.value = pref.opening_mode
    prefState.value = 'ready'
    prefLoadError.value = null
    if (keepKeyboardContext) {
      await nextTick()
      if (
        ownsTeacherRead(accountId) &&
        (document.activeElement === document.body || document.activeElement === trigger)
      ) {
        const selected =
          pref.opening_mode === 'automatic' ? automaticOpeningInput.value : manualOpeningInput.value
        if (selected?.checked) selected.focus()
      }
    }
  } catch (err) {
    if (!ownsTeacherRead(accountId)) return
    prefState.value = 'error'
    prefLoadError.value = formatError(err, 'Coba lagi tanpa menyimpan perubahan.')
  } finally {
    preferenceReadPending = false
  }
}

async function loadClasses(): Promise<void> {
  const accountId = auth.account?.id
  if (!accountId || !ownsTeacherRead(accountId) || classesReadPending) return
  classesReadPending = true
  classesState.value = 'loading'
  classesError.value = null
  try {
    const page = await listMyClasses({ limit: 100, offset: 0 })
    if (!ownsTeacherRead(accountId)) return
    assignedClasses.value = page.items
    classesState.value = 'ready'
  } catch (err) {
    if (!ownsTeacherRead(accountId)) return
    classesState.value = 'error'
    classesError.value = formatError(err, 'Coba lagi untuk membaca daftar kelas.')
  } finally {
    classesReadPending = false
  }
}

async function save(): Promise<void> {
  const accountId = auth.account?.id
  const requestedMode = openingMode.value
  if (!accountId || !ownsTeacherRead(accountId) || !canSave.value || !requestedMode) return
  isSaving.value = true
  prefMessage.value = null
  prefSaveError.value = null
  try {
    const pref = await saveOpeningPreference({ opening_mode: requestedMode })
    if (!ownsTeacherRead(accountId)) return
    openingMode.value = pref.opening_mode
    savedOpeningMode.value = pref.opening_mode
    prefMessage.value = 'Preferensi tersimpan. Berlaku untuk sesi berikutnya.'
  } catch (err) {
    if (ownsTeacherRead(accountId)) {
      prefSaveError.value = formatError(err, 'Preferensi belum tersimpan. Coba lagi.')
    }
  } finally {
    if (ownsTeacherRead(accountId)) isSaving.value = false
  }
}

async function finishPasswordChange(): Promise<void> {
  await auth.logout()
  await router.replace({ name: 'login', query: { passwordChanged: '1' } })
}

onMounted(() => {
  void loadPreference()
  void loadClasses()
})
onBeforeUnmount(() => {
  disposed = true
})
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
      <p
        v-if="prefState === 'loading' && !prefLoadError"
        class="st-table__muted"
        role="status"
        data-testid="opening-loading"
      >
        Memuat preferensi sesi…
      </p>
      <div v-else-if="prefLoadError" class="st-alert st-alert--error">
        <p role="alert" data-testid="opening-load-error">
          Preferensi sesi belum dapat dimuat. {{ prefLoadError }}
        </p>
        <UiButton
          type="button"
          variant="secondary"
          size="sm"
          data-testid="retry-opening-preference"
          :class="{ 'st-btn--disabled': prefState === 'loading' }"
          :aria-disabled="prefState === 'loading' || undefined"
          :aria-busy="prefState === 'loading'"
          @click="loadPreference"
        >
          Muat ulang preferensi
        </UiButton>
        <p v-if="prefState === 'loading'" class="st-table__muted" role="status">
          Memuat ulang preferensi sesi…
        </p>
      </div>
      <form @submit.prevent="save">
        <div class="st-radio-cards" role="group" aria-label="Cara sesi dibuka">
          <label
            class="st-radio-card"
            :class="{ 'st-radio-card--active': openingMode === 'manual' }"
          >
            <input
              ref="manualOpeningInput"
              v-model="openingMode"
              name="opening-mode"
              :disabled="prefState !== 'ready' || isSaving"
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
              ref="automaticOpeningInput"
              v-model="openingMode"
              name="opening-mode"
              :disabled="prefState !== 'ready' || isSaving"
              type="radio"
              value="automatic"
              data-testid="opening-automatic"
            />
            Sesi saya dibuka otomatis sesuai jadwal
          </label>
        </div>
        <p v-if="prefMessage" class="st-alert st-alert--success" role="status">{{ prefMessage }}</p>
        <p v-if="prefSaveError" class="st-alert st-alert--error" role="alert">
          {{ prefSaveError }}
        </p>
        <div class="profile-actions">
          <UiButton type="submit" variant="primary" :disabled="!canSave" data-testid="opening-save">
            <span class="st-material-icon" aria-hidden="true">save</span
            >{{ isSaving ? 'Menyimpan…' : 'Simpan preferensi' }}
          </UiButton>
        </div>
      </form>
    </UiCard>

    <UiCard v-if="isTeacher" title="Kelas yang ditugaskan" data-testid="profile-classes">
      <p v-if="classesState === 'loading'" class="st-table__muted" role="status">
        Memuat daftar kelas…
      </p>
      <div v-else-if="classesError" class="st-alert st-alert--error">
        <p role="alert" data-testid="profile-classes-error">
          Daftar kelas belum dapat dimuat. {{ classesError }}
        </p>
        <UiButton
          type="button"
          variant="secondary"
          size="sm"
          data-testid="retry-profile-classes"
          @click="loadClasses"
        >
          Muat ulang daftar kelas
        </UiButton>
      </div>
      <p v-else-if="!assignedClasses.length" class="st-table__muted">
        Belum ada kelas yang ditugaskan.
      </p>
      <ul v-else class="st-list">
        <li v-for="c in assignedClasses" :key="c.id" class="st-list__item">
          <span
            ><strong>{{ c.name }}</strong> <br /><span class="st-table__muted">{{
              c.code
            }}</span></span
          >
        </li>
      </ul>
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
