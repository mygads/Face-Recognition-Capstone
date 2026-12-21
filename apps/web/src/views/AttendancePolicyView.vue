<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import UiButton from '../components/ui/UiButton.vue'
import UiCard from '../components/ui/UiCard.vue'
import UiInput from '../components/ui/UiInput.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'
import UiStat from '../components/ui/UiStat.vue'
import {
  ApiError,
  getAtRiskPolicy,
  getSessionOpeningPolicy,
  saveSessionOpeningPolicy,
  updateAtRiskPolicy,
  type AtRiskPolicyResponse,
  type SessionOpeningPolicyResponse,
} from '../api/client'

const policy = ref<SessionOpeningPolicyResponse | null>(null)
const atRisk = ref<AtRiskPolicyResponse | null>(null)
const form = ref({
  auto_open_minutes_before: 0,
  auto_open_minutes_after: 15,
  default_grace_period_minutes: 15,
})
const ewsForm = ref({ window_days: 30, absence_pct_threshold: 20, late_count_threshold: 3 })
// Contoh waktu lokal (Asia/Jakarta) agar dampak angka mudah dibaca.
// Jadwal contoh 13.00–14.00 untuk sesi yang dibuka otomatis oleh sistem.
const exampleOpen = computed(() => {
  const before = form.value.auto_open_minutes_before
  const after = form.value.auto_open_minutes_after
  const pad = (n: number): string => String(n).padStart(2, '0')
  const start = 13 * 60
  const fmt = (m: number): string =>
    `${pad(Math.floor(m / 60) % 24)}.${pad(m % 60)}${m >= 1440 ? ' hari berikutnya' : ''}`
  const late = start + form.value.default_grace_period_minutes
  return (
    `Contoh jadwal 13.00–14.00: jendela buka otomatis ${fmt(start - before)}–${fmt(start + after)}. ` +
    `Untuk sesi otomatis, batas tepat waktu ${fmt(late)}. Sesi tetap ditutup pukul 14.00.`
  )
})
const zeroOpeningWindow = computed(
  () => form.value.auto_open_minutes_before === 0 && form.value.auto_open_minutes_after === 0,
)
const error = ref<string | null>(null)
const message = ref<string | null>(null)
type PolicySection = 'session' | 'ews'
const savingSection = ref<PolicySection | null>(null)
const loading = ref<Record<PolicySection, boolean>>({ session: false, ews: false })
const loadErrors = ref<Record<PolicySection, string | null>>({ session: null, ews: null })
const reads: Partial<Record<PolicySection, AbortController>> = {}
const isLoading = computed(() => loading.value.session || loading.value.ews)

function formatError(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return err.message
  return fallback
}

async function loadSection(section: PolicySection): Promise<void> {
  if (loading.value[section] || savingSection.value === section) return
  const controller = new AbortController()
  reads[section] = controller
  loading.value[section] = true
  loadErrors.value[section] = null
  try {
    if (section === 'session') {
      const saved = await getSessionOpeningPolicy(controller.signal)
      if (controller.signal.aborted) return
      policy.value = saved
      form.value = {
        auto_open_minutes_before: saved.auto_open_minutes_before,
        auto_open_minutes_after: saved.auto_open_minutes_after,
        default_grace_period_minutes: saved.default_grace_period_minutes,
      }
    } else {
      const saved = await getAtRiskPolicy(controller.signal)
      if (controller.signal.aborted) return
      atRisk.value = saved
      ewsForm.value = {
        window_days: saved.window_days ?? 30,
        absence_pct_threshold: saved.absence_pct_threshold ?? 20,
        late_count_threshold: saved.late_count_threshold ?? 3,
      }
    }
  } catch (err) {
    if (controller.signal.aborted) return
    const label = section === 'session' ? 'Kebijakan sesi' : 'Ambang EWS'
    loadErrors.value[section] =
      `${label} belum dapat dimuat. ${formatError(err, 'Coba muat ulang panel ini.')}`
  } finally {
    if (reads[section] === controller) {
      delete reads[section]
      loading.value[section] = false
    }
  }
}

async function load(): Promise<void> {
  if (isLoading.value || savingSection.value) return
  message.value = null
  error.value = null
  await Promise.all([loadSection('session'), loadSection('ews')])
}

async function save(section: PolicySection): Promise<void> {
  if (savingSection.value || loading.value[section] || loadErrors.value[section]) return
  const savedPolicy = policy.value
  if (section === 'session' ? !savedPolicy : !atRisk.value) return
  savingSection.value = section
  message.value = null
  error.value = null
  try {
    if (section === 'session' && savedPolicy) {
      policy.value = await saveSessionOpeningPolicy({ mode: savedPolicy.mode, ...form.value })
      message.value = 'Kebijakan tersimpan. Waktu pembukaan dan toleransi berlaku untuk sesi baru.'
    } else if (section === 'ews') {
      atRisk.value = await updateAtRiskPolicy({ ...ewsForm.value })
      message.value = 'Ambang EWS tersimpan.'
    }
  } catch (err) {
    error.value = formatError(err, 'Perubahan belum dapat disimpan.')
  } finally {
    savingSection.value = null
  }
}

onMounted(() => void load())
onBeforeUnmount(() => {
  reads.session?.abort()
  reads.ews?.abort()
})
</script>

<template>
  <div class="st-page" aria-label="Kebijakan presensi">
    <UiPageHeader
      eyebrow="Administrasi"
      title="Kebijakan Presensi Laboratorium"
      description="Atur jendela pembukaan otomatis, toleransi keterlambatan, dan ambang peringatan dini."
    >
      <template #actions>
        <UiButton
          variant="secondary"
          type="button"
          :disabled="isLoading || !!savingSection"
          @click="load"
          ><span class="st-material-icon" aria-hidden="true">refresh</span
          >{{ isLoading ? 'Memuat…' : 'Muat ulang' }}</UiButton
        >
      </template>
    </UiPageHeader>
    <p v-if="error" class="st-alert st-alert--error" role="alert">{{ error }}</p>
    <p v-if="message" class="st-alert st-alert--success" role="status">{{ message }}</p>

    <div v-if="(policy && !loadErrors.session) || (atRisk && !loadErrors.ews)" class="st-kpi">
      <UiStat
        v-if="policy && !loadErrors.session"
        label="Mulai boleh buka otomatis"
        :value="`${policy.auto_open_minutes_before} menit`"
        caption="Sebelum jadwal dimulai"
      />
      <UiStat
        v-if="policy && !loadErrors.session"
        label="Batas tepat waktu"
        :value="`+${policy.default_grace_period_minutes} menit`"
        caption="Sejak jadwal mulai (otomatis) atau sesi dibuka (manual)"
        tone="success"
      />
      <UiStat
        v-if="policy && !loadErrors.session"
        label="Batas buka otomatis"
        :value="`+${policy.auto_open_minutes_after} menit`"
        caption="Sesudah jadwal mulai"
      />
      <UiStat
        v-if="atRisk && !loadErrors.ews"
        label="Ambang EWS"
        :value="`${atRisk.absence_pct_threshold}% / ${atRisk.late_count_threshold}×`"
        caption="Persentase Alpha / jumlah keterlambatan"
        tone="warning"
      />
    </div>

    <div class="st-grid2">
      <UiCard
        title="Waktu dan toleransi sesi"
        subtitle="Aturan ini berlaku untuk sesi baru. Sesi tetap berakhir pada jam selesai di jadwal."
      >
        <div v-if="loadErrors.session || loading.session" class="st-form">
          <p v-if="loadErrors.session" class="st-alert st-alert--error" role="alert">
            {{ loadErrors.session }}
          </p>
          <p v-else class="st-table__muted" role="status">Memuat kebijakan sesi…</p>
          <UiButton
            v-if="loadErrors.session"
            type="button"
            variant="secondary"
            data-testid="policy-retry-session"
            @click="loadSection('session')"
          >
            Muat ulang kebijakan sesi
          </UiButton>
        </div>
        <form v-else-if="policy" class="st-form" @submit.prevent="save('session')">
          <fieldset class="policy-fields" :disabled="!!savingSection">
            <legend class="policy-legend">Parameter sesi</legend>
            <label class="st-field"
              ><span>Buka otomatis (menit sebelum jadwal)</span>
              <UiInput
                v-model.number="form.auto_open_minutes_before"
                type="number"
                required
                min="0"
                max="15"
                data-testid="policy-before"
              />
            </label>
            <label class="st-field"
              ><span>Batas buka otomatis (menit setelah jadwal mulai)</span>
              <UiInput
                v-model.number="form.auto_open_minutes_after"
                type="number"
                required
                min="0"
                max="15"
                data-testid="policy-after"
              />
            </label>
            <label class="st-field"
              ><span>Toleransi keterlambatan (menit, nilai awal sesi baru)</span>
              <UiInput
                v-model.number="form.default_grace_period_minutes"
                type="number"
                required
                min="0"
                max="1440"
                data-testid="policy-grace"
              />
            </label>
            <p class="st-table__muted" data-testid="policy-example">{{ exampleOpen }}</p>
            <p class="st-table__muted">
              Aturan buka otomatis berlaku untuk guru yang memilih mode otomatis. Petugas berizin
              tetap bisa membuka sesi secara manual pada hari jadwal, sebelum jam selesai. Sesi yang
              dibuka di luar rentang itu berstatus “Manual di luar batas otomatis”.
            </p>
            <p class="st-table__muted">
              Toleransi menentukan batas tepat waktu, bukan jam tutup. Untuk sesi otomatis,
              toleransi dihitung sejak jadwal mulai; untuk sesi manual, sejak sesi dibuka. Jam tutup
              tetap mengikuti akhir jadwal.
            </p>
            <p
              v-if="zeroOpeningWindow"
              class="st-alert"
              role="status"
              data-testid="policy-zero-window"
            >
              Jika kedua nilai 0, sistem hanya dapat membuka otomatis tepat pada jam mulai.
              Pemeriksaan berkala bisa melewatkan saat itu. Sesi tetap dapat dibuka manual.
            </p>
            <UiButton
              type="submit"
              variant="primary"
              :disabled="!!savingSection"
              data-testid="policy-save"
            >
              {{ savingSection === 'session' ? 'Menyimpan…' : 'Simpan kebijakan' }}
            </UiButton>
          </fieldset>
        </form>
      </UiCard>
      <UiCard
        title="Ambang peringatan dini (EWS)"
        subtitle="Tentukan kapan siswa masuk daftar peringatan dini."
      >
        <div v-if="loadErrors.ews || loading.ews" class="st-form">
          <p v-if="loadErrors.ews" class="st-alert st-alert--error" role="alert">
            {{ loadErrors.ews }}
          </p>
          <p v-else class="st-table__muted" role="status">Memuat ambang EWS…</p>
          <UiButton
            v-if="loadErrors.ews"
            type="button"
            variant="secondary"
            data-testid="policy-retry-ews"
            @click="loadSection('ews')"
          >
            Muat ulang ambang EWS
          </UiButton>
        </div>
        <form v-else-if="atRisk" class="st-form" @submit.prevent="save('ews')">
          <fieldset class="policy-fields" :disabled="!!savingSection">
            <legend class="policy-legend">Parameter peringatan dini</legend>
            <label class="st-field"
              ><span>Jendela analisis (hari)</span>
              <UiInput
                v-model.number="ewsForm.window_days"
                type="number"
                required
                min="1"
                max="180"
              />
            </label>
            <label class="st-field"
              ><span>Ambang Alpha (%)</span>
              <UiInput
                v-model.number="ewsForm.absence_pct_threshold"
                type="number"
                required
                min="0"
                max="100"
                step="any"
                data-testid="policy-ews-absent"
              />
            </label>
            <label class="st-field"
              ><span>Ambang terlambat (kali)</span>
              <UiInput
                v-model.number="ewsForm.late_count_threshold"
                type="number"
                required
                min="0"
                max="30"
                data-testid="policy-ews-late"
                aria-describedby="policy-ews-late-hint"
              />
            </label>
            <p id="policy-ews-late-hint" class="st-table__muted">
              Jika diisi 0, semua siswa yang memiliki sesi dalam jendela analisis masuk daftar
              pantauan, meski belum pernah terlambat.
            </p>
            <UiButton
              type="submit"
              variant="primary"
              :disabled="!!savingSection"
              data-testid="policy-save-ews"
            >
              {{ savingSection === 'ews' ? 'Menyimpan…' : 'Simpan ambang EWS' }}
            </UiButton>
          </fieldset>
        </form>
      </UiCard>
    </div>
  </div>
</template>

<style scoped>
.policy-fields {
  display: grid;
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
  gap: var(--st-space-md);
}
.policy-fields > .st-btn {
  justify-self: start;
}
.policy-fields > p {
  margin: 0;
}
.policy-legend {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  overflow: hidden;
  clip-path: inset(50%);
}
</style>
