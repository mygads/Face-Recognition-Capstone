<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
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
const savingSection = ref<'session' | 'ews' | null>(null)
const isLoading = ref(false)

function formatError(err: unknown): string {
  if (err instanceof ApiError) return err.message
  return 'Kebijakan belum dapat dimuat.'
}

async function load(): Promise<void> {
  if (isLoading.value || savingSection.value) return
  isLoading.value = true
  message.value = null
  error.value = null
  try {
    const [sessionPolicy, riskPolicy] = await Promise.all([
      getSessionOpeningPolicy(),
      getAtRiskPolicy(),
    ])
    policy.value = sessionPolicy
    atRisk.value = riskPolicy
    form.value = {
      auto_open_minutes_before: policy.value.auto_open_minutes_before,
      auto_open_minutes_after: policy.value.auto_open_minutes_after,
      default_grace_period_minutes: policy.value.default_grace_period_minutes,
    }
    ewsForm.value = {
      window_days: atRisk.value.window_days ?? 30,
      absence_pct_threshold: atRisk.value.absence_pct_threshold ?? 20,
      late_count_threshold: atRisk.value.late_count_threshold ?? 3,
    }
  } catch (err) {
    error.value = formatError(err)
  } finally {
    isLoading.value = false
  }
}

async function save(section: 'session' | 'ews'): Promise<void> {
  if (savingSection.value || isLoading.value || !policy.value || !atRisk.value) return
  savingSection.value = section
  message.value = null
  error.value = null
  try {
    if (section === 'session') {
      policy.value = await saveSessionOpeningPolicy({ mode: policy.value.mode, ...form.value })
      message.value = 'Kebijakan tersimpan. Waktu pembukaan dan toleransi berlaku untuk sesi baru.'
    } else {
      atRisk.value = await updateAtRiskPolicy({ ...ewsForm.value })
      message.value = 'Ambang EWS tersimpan.'
    }
  } catch (err) {
    error.value = formatError(err)
  } finally {
    savingSection.value = null
  }
}

onMounted(() => void load())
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

    <div v-if="policy && atRisk" class="st-kpi">
      <UiStat
        label="Mulai boleh buka otomatis"
        :value="`${policy.auto_open_minutes_before} menit`"
        caption="Sebelum jadwal dimulai"
      />
      <UiStat
        label="Batas tepat waktu"
        :value="`+${policy.default_grace_period_minutes} menit`"
        caption="Sejak jadwal mulai (otomatis) atau sesi dibuka (manual)"
        tone="success"
      />
      <UiStat
        label="Batas buka otomatis"
        :value="`+${policy.auto_open_minutes_after} menit`"
        caption="Sesudah jadwal mulai"
      />
      <UiStat
        label="Ambang EWS"
        :value="`${atRisk.absence_pct_threshold}% / ${atRisk.late_count_threshold}×`"
        caption="Persentase absen / jumlah terlambat"
        tone="warning"
      />
    </div>

    <div v-if="policy && atRisk" class="st-grid2">
      <UiCard
        title="Waktu dan toleransi sesi"
        subtitle="Aturan ini berlaku untuk sesi baru. Sesi tetap berakhir pada jam selesai di jadwal."
      >
        <form class="st-form" @submit.prevent="save('session')">
          <fieldset class="policy-fields" :disabled="!!savingSection || isLoading">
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
              :disabled="!!savingSection || isLoading"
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
        <form class="st-form" @submit.prevent="save('ews')">
          <fieldset class="policy-fields" :disabled="!!savingSection || isLoading">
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
              ><span>Ambang absen (%)</span>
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
              :disabled="!!savingSection || isLoading"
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
