<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  ApiError,
  listAtRiskStudents,
  listAttendanceSessions,
  listDevices,
  getAttendanceReportSummary,
  listLaborantAssignments,
  listLaboratories,
  listMyClasses,
  type AtRiskStudentRow,
  type AttendanceSession,
  type AttendanceReportSummary,
  type Device,
  type Laboratory,
  type SchoolClass,
} from '../api/client'
import { useAuthStore } from '../stores/auth'
import { formatDateTime } from '../utils/dateFormat'
import {
  FULL_QUEUE_GUIDANCE,
  queueSaturationLabel,
  queueSaturationState,
  type QueueSaturationState,
} from '../utils/queueSaturation'
import UiBadge from '../components/ui/UiBadge.vue'
import UiButton from '../components/ui/UiButton.vue'
import UiCard from '../components/ui/UiCard.vue'
import UiEmptyState from '../components/ui/UiEmptyState.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'
import UiSelect from '../components/ui/UiSelect.vue'

const auth = useAuthStore()
const router = useRouter()

const roles = computed(() => auth.account?.roles ?? [])
const perms = computed(() => (auth.account?.permissions ?? []) as string[])
const isAdmin = computed(() => roles.value.includes('ADMIN'))
const isTeacher = computed(() => !isAdmin.value && roles.value.includes('TEACHER'))
const canViewSessions = computed(
  () =>
    isAdmin.value ||
    perms.value.includes('session_view') ||
    perms.value.includes('session_operate'),
)
const canViewReports = computed(() => isAdmin.value || perms.value.includes('reports_read'))
const canOperateDevices = computed(() => isAdmin.value || perms.value.includes('device_operate'))
const canEnrollFaces = computed(() => isAdmin.value || perms.value.includes('enrollment_manage'))
const firstName = computed(() => (auth.account?.full_name ?? 'Staf').split(' ').at(0) ?? 'Staf')

const isLoading = ref(true)
const pageError = ref<string | null>(null)
const partialLoad = ref(false)
const labFilter = ref('')
const dateFilter = ref(jakartaDateInputValue())
const dateInputRef = ref<HTMLInputElement | null>(null)
const attendanceSummary = ref<AttendanceReportSummary | null>(null)
const attendanceSummaryLoading = ref(false)
const attendanceSummaryError = ref<string | null>(null)
let attendanceSummaryRequest = 0

const labs = ref<Laboratory[]>([])
const devices = ref<Device[]>([])
const deviceInventoryUnavailable = ref(false)
const activeSessions = ref<AttendanceSession[]>([])
const activeSessionsIncomplete = ref(false)
const atRisk = ref<AtRiskStudentRow[]>([])
const myClasses = ref<SchoolClass[]>([])
const myLabs = ref<{ laboratory_id: string; code: string | null; name: string | null }[]>([])

const todayLabel = computed(() => {
  try {
    return new Intl.DateTimeFormat('id-ID', {
      weekday: 'long',
      day: 'numeric',
      month: 'long',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      timeZone: 'Asia/Jakarta',
    }).format(new Date())
  } catch {
    return ''
  }
})

function errMsg(error: unknown): string {
  if (error instanceof ApiError) return error.message
  return 'Ringkasan belum dapat dimuat. Periksa koneksi lalu coba lagi.'
}

const visibleLabs = computed(() =>
  labFilter.value ? labs.value.filter((l) => l.id === labFilter.value) : labs.value,
)
const visibleDevices = computed(() =>
  labFilter.value
    ? devices.value.filter((device) => device.laboratory_id === labFilter.value)
    : devices.value,
)
const visibleSessions = computed(() => {
  if (!labFilter.value) return activeSessions.value
  const selectedLab = visibleLabs.value[0]
  return selectedLab ? sessionsForLab(selectedLab.name) : []
})
function isCameraReady(device: Device): boolean {
  return device.health_status === 'online' && queueSaturationState(device) !== 'full'
}

const onlineDevices = computed(() => visibleDevices.value.filter(isCameraReady).length)

const saturationCounts = computed(() => {
  const counts: Record<QueueSaturationState, number> = {
    full: 0,
    available: 0,
    stale: 0,
    unknown: 0,
  }
  for (const device of visibleDevices.value) {
    if (device.is_active !== false) counts[queueSaturationState(device)] += 1
  }
  return counts
})
const reportedSaturationCounts = computed(() =>
  (['full', 'available', 'stale', 'unknown'] as const)
    .map((state) => ({ state, count: saturationCounts.value[state] }))
    .filter(({ count }) => count > 0),
)

const queue = computed(() => {
  // The API marks recent devices with queue trouble as warning, not offline.
  const reported = devices.value.filter(
    (device) =>
      (device.health_status === 'online' || device.health_status === 'warning') &&
      device.pending_events != null &&
      device.dead_letter_events != null,
  )
  return {
    reported: reported.length,
    pending: reported.reduce((total, device) => total + (device.pending_events ?? 0), 0),
    failed: reported.reduce((total, device) => total + (device.dead_letter_events ?? 0), 0),
  }
})

function sessionsForLab(labName: string): AttendanceSession[] {
  return activeSessions.value.filter((s) => s.laboratory_name === labName)
}

function labOnline(labName: string): number {
  return devices.value.filter((d) => d.laboratory_name === labName && isCameraReady(d)).length
}

function labDeviceCount(labName: string): number {
  return devices.value.filter((d) => d.laboratory_name === labName).length
}

function atRiskReason(row: AtRiskStudentRow): string {
  if (row.reasons.includes('sering_terlambat'))
    return `Terlambat ${row.late_count}x dari ${row.total_sessions} sesi`
  return `Alpha ${row.absent_count} kali dari ${row.total_sessions} sesi`
}

function jakartaDateInputValue(): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Jakarta',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date())
  const value = Object.fromEntries(parts.map((part) => [part.type, part.value]))
  return `${value.year}-${value.month}-${value.day}`
}

async function loadAttendanceSummary(): Promise<void> {
  if (!isAdmin.value) return
  const requestId = ++attendanceSummaryRequest
  attendanceSummary.value = null
  attendanceSummaryError.value = null
  if (!dateFilter.value) {
    attendanceSummaryLoading.value = false
    return
  }
  attendanceSummaryLoading.value = true
  try {
    const result = await getAttendanceReportSummary({
      starts_on: dateFilter.value,
      ends_on: dateFilter.value,
      timezone_name: 'Asia/Jakarta',
      laboratory_id: labFilter.value || undefined,
    })
    if (requestId === attendanceSummaryRequest) attendanceSummary.value = result
  } catch (error) {
    if (requestId === attendanceSummaryRequest) attendanceSummaryError.value = errMsg(error)
  } finally {
    if (requestId === attendanceSummaryRequest) attendanceSummaryLoading.value = false
  }
}

function openDatePicker(): void {
  const input = dateInputRef.value
  if (!input) return
  if (typeof input.showPicker === 'function') input.showPicker()
  else {
    input.focus()
    input.click()
  }
}

const DEVICE_PAGE_SIZE = 100
const MAX_DEVICE_PAGES = 20

async function readDeviceInventory(): Promise<Device[]> {
  const rows = new Map<string, Device>()
  let expectedTotal: number | null = null
  // Do not present the first slice as a complete inventory. If a changing
  // device list cannot be read coherently, the operator can retry it.
  for (let index = 0; index < MAX_DEVICE_PAGES; index += 1) {
    const page = await listDevices({ limit: DEVICE_PAGE_SIZE, offset: rows.size })
    const total = page.pagination.total
    if (
      !Number.isSafeInteger(total) ||
      total < 0 ||
      total > MAX_DEVICE_PAGES * DEVICE_PAGE_SIZE ||
      (expectedTotal !== null && total !== expectedTotal) ||
      page.items.length > DEVICE_PAGE_SIZE ||
      rows.size + page.items.length > total
    ) {
      throw new Error('Inventaris kamera belum lengkap.')
    }
    expectedTotal = total
    for (const row of page.items) {
      if (!row.device_id || rows.has(row.device_id)) {
        throw new Error('Inventaris kamera berubah saat dimuat.')
      }
      rows.set(row.device_id, row)
    }
    if (rows.size === total) return [...rows.values()]
    if (!page.items.length) break
  }
  throw new Error('Inventaris kamera belum lengkap.')
}

async function load(): Promise<void> {
  isLoading.value = true
  pageError.value = null
  partialLoad.value = false
  activeSessionsIncomplete.value = false
  deviceInventoryUnavailable.value = false
  function withFallback<T, U>(request: Promise<T>, fallback: U): Promise<T | U> {
    return request.catch(() => {
      partialLoad.value = true
      return fallback
    })
  }
  async function runningSessions(): Promise<AttendanceSession[]> {
    const pages = await Promise.all(
      (['active', 'manual_override'] as const).map((status) =>
        withFallback(listAttendanceSessions({ status, limit: 100, offset: 0 }), null),
      ),
    )
    activeSessionsIncomplete.value = pages.some((page) => page === null)
    const sessions = new Map<string, AttendanceSession>()
    for (const page of pages) for (const item of page?.items ?? []) sessions.set(item.id, item)
    return [...sessions.values()].sort(
      (first, second) => Date.parse(second.opened_at) - Date.parse(first.opened_at),
    )
  }
  try {
    if (isAdmin.value) {
      const [labPage, devPage, running, riskPage] = await Promise.all([
        withFallback(listLaboratories({ limit: 100, offset: 0 }), { items: [] as Laboratory[] }),
        withFallback(readDeviceInventory(), null),
        runningSessions(),
        withFallback(listAtRiskStudents({ limit: 25, offset: 0 }), {
          items: [] as AtRiskStudentRow[],
        }),
      ])
      labs.value = labPage.items ?? []
      deviceInventoryUnavailable.value = devPage === null
      devices.value = devPage ?? []
      activeSessions.value = running
      atRisk.value = (riskPage.items ?? []) as AtRiskStudentRow[]
      await loadAttendanceSummary()
    } else if (isTeacher.value) {
      const [clsPage, running, riskPage] = await Promise.all([
        withFallback(listMyClasses({ limit: 50 }), { items: [] as SchoolClass[] }),
        runningSessions(),
        withFallback(listAtRiskStudents({ limit: 25, offset: 0 }), {
          items: [] as AtRiskStudentRow[],
        }),
      ])
      myClasses.value = clsPage.items ?? []
      const classNames = new Set(myClasses.value.map((c) => c.name))
      activeSessions.value = running.filter((s) => classNames.has(s.class_name))
      atRisk.value = (riskPage.items ?? []) as AtRiskStudentRow[]
    } else {
      const accountId = auth.account?.id
      const assign = accountId
        ? await withFallback(listLaborantAssignments(accountId), {
            items: [] as typeof myLabs.value,
          })
        : { items: [] as typeof myLabs.value }
      myLabs.value = assign.items ?? []
      const labNames = new Set(myLabs.value.map((a) => a.name ?? '').filter(Boolean))
      const [labPage, devPage, running] = await Promise.all([
        withFallback(listLaboratories({ limit: 100, offset: 0 }), { items: [] as Laboratory[] }),
        canOperateDevices.value
          ? withFallback(readDeviceInventory(), null)
          : Promise.resolve([] as Device[]),
        canViewSessions.value ? runningSessions() : Promise.resolve([] as AttendanceSession[]),
      ])
      labs.value = (labPage.items ?? []).filter((l) => labNames.has(l.name))
      const assignedLabIds = new Set(myLabs.value.map((lab) => lab.laboratory_id))
      deviceInventoryUnavailable.value = devPage === null
      devices.value = (devPage ?? []).filter((device) => assignedLabIds.has(device.laboratory_id))
      activeSessions.value = running.filter((s) => labNames.has(s.laboratory_name))
    }
  } catch (error) {
    pageError.value = errMsg(error)
  } finally {
    isLoading.value = false
  }
}

watch([dateFilter, labFilter], () => {
  if (isAdmin.value) void loadAttendanceSummary()
})

function go(path: string): void {
  void router.push(path)
}

onMounted(load)
</script>

<template>
  <div class="st-page dashboard" data-testid="dashboard-page">
    <UiCard v-if="isLoading"><p role="status">Memuat ringkasan…</p></UiCard>
    <UiCard v-else-if="pageError">
      <p class="master-data__alert" role="alert">{{ pageError }}</p>
      <UiButton variant="outlined" @click="load">Coba lagi</UiButton>
    </UiCard>
    <template v-else>
      <div v-if="partialLoad" class="dashboard__warning" role="status">
        <p>Sebagian ringkasan tidak dapat dimuat. Angka atau daftar yang kosong belum tentu nol.</p>
        <UiButton variant="outlined" size="sm" @click="load">Muat ulang</UiButton>
      </div>
      <!-- ADMIN -->
      <template v-if="isAdmin">
        <UiPageHeader
          title="Dashboard Admin"
          eyebrow="Ruang kerja · Admin"
          description="Pantau presensi, kondisi kamera, dan siswa yang perlu perhatian."
        >
          <template #actions>
            <div class="dashboard__filters" role="group" aria-label="Filter dashboard">
              <label class="dashboard__filter">
                <span>Laboratorium</span>
                <UiSelect v-model="labFilter" aria-label="Filter laboratorium">
                  <option value="">Semua laboratorium</option>
                  <option v-for="lab in labs" :key="lab.id" :value="lab.id">{{ lab.name }}</option>
                </UiSelect>
              </label>
              <div class="dashboard__filter">
                <label for="dashboard-date">Tanggal rekap</label>
                <div class="dashboard__date-filter">
                  <input
                    id="dashboard-date"
                    ref="dateInputRef"
                    v-model="dateFilter"
                    class="st-input"
                    type="date"
                    aria-label="Filter tanggal"
                  />
                  <button
                    class="dashboard__calendar-button"
                    type="button"
                    aria-label="Buka kalender"
                    title="Buka kalender"
                    @click="openDatePicker"
                  >
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path d="M7 2v3m10-3v3M4 9h16M5 4h14a1 1 0 0 1 1 1v15H4V5a1 1 0 0 1 1-1Z" />
                      <path d="M8 13h2m4 0h2m-8 4h2m4 0h2" />
                    </svg>
                  </button>
                </div>
              </div>
            </div>
          </template>
        </UiPageHeader>

        <div class="st-kpi">
          <UiCard>
            <p class="st-kpi__label">Sesi Praktikum Aktif</p>
            <p class="st-kpi__value">
              <template v-if="!activeSessionsIncomplete"
                >{{ visibleSessions.length }} Sesi</template
              >
              <template v-else-if="visibleSessions.length">
                {{ visibleSessions.length }} sesi terverifikasi
              </template>
              <UiBadge
                :tone="!activeSessionsIncomplete && visibleSessions.length ? 'present' : 'neutral'"
                data-testid="dashboard-active-session-status"
              >
                {{
                  activeSessionsIncomplete
                    ? visibleSessions.length
                      ? 'Data sebagian'
                      : 'Belum diketahui'
                    : visibleSessions.length
                      ? 'Berjalan'
                      : 'Tidak aktif'
                }}
              </UiBadge>
            </p>
          </UiCard>
          <UiCard>
            <p class="st-kpi__label">Kesiapan Perangkat Kamera</p>
            <p
              v-if="deviceInventoryUnavailable"
              class="st-kpi__value"
              data-testid="dashboard-device-kpi"
            >
              Belum diketahui
            </p>
            <p v-else class="st-kpi__value" data-testid="dashboard-device-kpi">
              {{ onlineDevices }} / {{ visibleDevices.length }}
              <UiBadge :tone="onlineDevices ? 'present' : 'neutral'"
                >Online
                {{
                  visibleDevices.length
                    ? Math.round((onlineDevices / visibleDevices.length) * 100)
                    : 0
                }}%</UiBadge
              >
            </p>
            <div
              v-if="!deviceInventoryUnavailable && visibleDevices.length"
              data-testid="dashboard-queue-saturation"
            >
              <p class="st-listrow__desc">Kapasitas antrean saat dashboard dimuat:</p>
              <p
                v-for="{ state, count } in reportedSaturationCounts"
                :key="state"
                class="st-listrow__desc"
              >
                {{ queueSaturationLabel[state] }}: {{ count }} perangkat
              </p>
              <p v-if="saturationCounts.full" class="st-listrow__desc">
                {{ FULL_QUEUE_GUIDANCE }}
              </p>
            </div>
          </UiCard>
          <UiCard>
            <p class="st-kpi__label">Siswa Terpantau EWS</p>
            <p class="st-kpi__value">
              {{ atRisk.length }} Siswa <UiBadge tone="neutral">Seluruh sekolah</UiBadge>
            </p>
          </UiCard>
        </div>

        <UiCard
          title="Ringkasan presensi"
          :subtitle="`Rekap kehadiran untuk ${dateFilter || 'tanggal yang dipilih'}`"
          data-testid="dashboard-attendance-summary"
        >
          <UiEmptyState
            v-if="!dateFilter"
            title="Pilih tanggal rekap"
            description="Ringkasan kehadiran akan tampil untuk tanggal yang dipilih."
          />
          <p v-else-if="attendanceSummaryLoading" role="status">Memuat rekap presensi…</p>
          <p v-else-if="attendanceSummaryError" class="master-data__alert" role="alert">
            {{ attendanceSummaryError }}
          </p>
          <div v-else-if="attendanceSummary" class="st-kpi dashboard__attendance-summary">
            <div>
              <p class="st-kpi__label">Total roster</p>
              <p class="st-kpi__value" data-testid="report-total">
                {{ attendanceSummary.total_rows }}
              </p>
            </div>
            <div>
              <p class="st-kpi__label">Hadir</p>
              <p class="st-kpi__value" data-testid="report-present">
                {{ attendanceSummary.present_count }}
              </p>
            </div>
            <div>
              <p class="st-kpi__label">Terlambat</p>
              <p class="st-kpi__value" data-testid="report-late">
                {{ attendanceSummary.late_count }}
              </p>
            </div>
            <div>
              <p class="st-kpi__label">Alpha</p>
              <p class="st-kpi__value" data-testid="report-absent">
                {{ attendanceSummary.absent_count }}
              </p>
            </div>
            <div>
              <p class="st-kpi__label">Izin</p>
              <p class="st-kpi__value" data-testid="report-excused">
                {{ attendanceSummary.excused_count }}
              </p>
            </div>
          </div>
        </UiCard>

        <UiEmptyState
          v-if="!visibleLabs.length"
          title="Belum ada laboratorium"
          description="Status sesi dan perangkat akan tampil setelah laboratorium terdaftar."
        />
        <div
          v-else
          class="st-grid2 dashboard__lab-grid"
          :class="{ 'dashboard__lab-grid--single': visibleLabs.length === 1 }"
        >
          <UiCard
            v-for="lab in visibleLabs"
            :key="lab.id"
            :title="lab.name"
            subtitle="Status sesi saat ini"
          >
            <template #header>
              <UiBadge v-if="deviceInventoryUnavailable" tone="neutral"
                >Status kamera belum diketahui</UiBadge
              >
              <UiBadge v-else :tone="labOnline(lab.name) > 0 ? 'present' : 'neutral'">
                {{
                  labDeviceCount(lab.name)
                    ? `${labOnline(lab.name)}/${labDeviceCount(lab.name)} Kamera Siap`
                    : 'Belum Ada Perangkat'
                }}
              </UiBadge>
            </template>
            <div class="st-list">
              <div v-for="s in sessionsForLab(lab.name)" :key="s.id" class="st-listrow">
                <div>
                  <p class="st-listrow__title">
                    {{ s.subject }} · {{ s.class_name }} · {{ s.teacher_name }}
                  </p>
                  <p class="st-listrow__desc">
                    {{ s.student_count }} siswa ·
                    {{ s.status === 'manual_override' ? 'Override manual' : 'Otomatis' }}
                  </p>
                </div>
                <UiButton variant="outlined" @click="go(`/app/sessions/${s.id}`)"
                  >Detail sesi</UiButton
                >
              </div>
              <UiEmptyState
                v-if="!sessionsForLab(lab.name).length"
                :title="
                  activeSessionsIncomplete
                    ? 'Status sesi belum dapat dipastikan'
                    : 'Tidak ada sesi aktif'
                "
                :description="
                  activeSessionsIncomplete
                    ? 'Sebagian daftar sesi belum dapat dimuat.'
                    : 'Belum ada sesi berjalan di laboratorium ini.'
                "
              />
            </div>
          </UiCard>
        </div>

        <div class="st-grid2">
          <UiCard title="Aksi cepat">
            <template #header
              ><UiButton variant="primary" @click="go('/app/sessions')"
                >Buka Sesi Presensi</UiButton
              ></template
            >
            <div class="st-list">
              <div class="st-listrow">
                <div>
                  <p class="st-listrow__title">Perbarui kehadiran langsung</p>
                  <p class="st-listrow__desc">
                    Guru dan laboran yang berizin dapat mengubah status hadir, terlambat, izin, atau
                    Alpha langsung dari detail sesi.
                  </p>
                </div>
                <UiButton variant="text" @click="go('/app/sessions')">Ke Sesi</UiButton>
              </div>
              <div class="st-listrow">
                <div>
                  <p class="st-listrow__title">Daftarkan wajah siswa</p>
                  <p class="st-listrow__desc">
                    Tambahkan atau perbarui acuan wajah siswa untuk pemindaian saat presensi.
                  </p>
                </div>
                <UiButton variant="text" @click="go('/app/enrollment')">Ke Pendaftaran</UiButton>
              </div>
            </div>
          </UiCard>
          <UiCard title="Peringatan dini dan aktivitas staf">
            <template #header
              ><UiButton variant="outlined" @click="go('/app/accounts')"
                >Kelola Staf</UiButton
              ></template
            >
            <div class="st-list">
              <div class="st-listrow">
                <div>
                  <p class="st-listrow__title">EWS: {{ atRisk.length }} siswa melewati ambang</p>
                  <p class="st-listrow__desc">
                    Pantau siswa yang sering terlambat atau berstatus Alpha.
                  </p>
                </div>
                <UiButton variant="text" @click="go('/app/ews')">Lihat EWS</UiButton>
              </div>
              <div class="st-listrow">
                <div>
                  <p class="st-listrow__title">Audit aktivitas staf</p>
                  <p class="st-listrow__desc">
                    Perubahan akun, penugasan, dan pembaruan kehadiran tercatat.
                  </p>
                </div>
                <UiButton variant="text" @click="go('/app/audit')">Audit</UiButton>
              </div>
            </div>
          </UiCard>
        </div>
      </template>

      <!-- GURU -->
      <template v-else-if="isTeacher">
        <UiPageHeader
          :title="`Selamat datang, ${firstName}`"
          eyebrow="Ruang kerja · Guru"
          description="Pantau praktikum aktif dan rekapitulasi kehadiran kelas penugasan Anda"
        >
          <template #actions
            ><span class="st-chip st-chip--on">{{ todayLabel }}</span></template
          >
        </UiPageHeader>

        <p
          v-if="activeSessionsIncomplete && activeSessions.length"
          class="st-table__muted"
          role="status"
        >
          Sebagian daftar sesi belum dapat dimuat.
        </p>
        <UiCard v-if="activeSessions[0]" :title="activeSessions[0].subject">
          <template #header>
            <UiBadge tone="present">Sedang Berlangsung</UiBadge>
            <UiButton variant="primary" @click="go(`/app/sessions/${activeSessions[0].id}`)"
              >Pantau Sesi</UiButton
            >
          </template>
          <p class="st-listrow__desc">
            {{ activeSessions[0].laboratory_name }} · Kelas {{ activeSessions[0].class_name }} ·
            {{ activeSessions[0].student_count }} siswa
          </p>
        </UiCard>
        <UiEmptyState
          v-else
          :title="
            activeSessionsIncomplete ? 'Status sesi belum dapat dipastikan' : 'Tidak ada sesi aktif'
          "
          :description="
            activeSessionsIncomplete
              ? 'Sebagian daftar sesi belum dapat dimuat.'
              : 'Belum ada praktikum berjalan pada kelas penugasan Anda.'
          "
        />

        <div class="st-grid2">
          <UiCard title="Kelas Penugasan Aktif">
            <template #header
              ><UiButton variant="text" @click="go('/app/my-classes')"
                >Buka Roster Kelas</UiButton
              ></template
            >
            <div class="st-list">
              <div v-for="c in myClasses" :key="c.id" class="st-listrow">
                <div>
                  <p class="st-listrow__title">{{ c.name }}</p>
                  <p class="st-listrow__desc">Tahun ajaran {{ c.academic_year }}</p>
                </div>
                <UiBadge tone="present">Aktif</UiBadge>
              </div>
              <UiEmptyState
                v-if="!myClasses.length"
                title="Belum ada penugasan kelas"
                description="Hubungi admin untuk penugasan kelas."
              />
            </div>
          </UiCard>
          <UiCard title="Peringatan Dini (EWS)">
            <template #header
              ><UiButton variant="text" @click="go('/app/ews')"
                >Tindak Lanjut EWS</UiButton
              ></template
            >
            <div class="st-list">
              <div
                v-for="row in atRisk.slice(0, 3)"
                :key="row.student_id"
                class="st-listrow"
                data-testid="at-risk-row"
              >
                <div>
                  <p class="st-listrow__title">EWS: {{ row.full_name }}</p>
                  <p class="st-listrow__desc">{{ atRiskReason(row) }}</p>
                </div>
                <UiButton variant="text" @click="go('/app/ews')">Lihat Detail</UiButton>
              </div>
              <UiEmptyState
                v-if="!atRisk.length"
                title="Tidak ada peringatan yang ditampilkan"
                description="Daftar ini menampilkan siswa yang melewati ambang peringatan dini."
              />
            </div>
          </UiCard>
        </div>
      </template>

      <!-- LABORAN -->
      <template v-else>
        <UiPageHeader
          title="Dashboard Laboran"
          eyebrow="Ruang kerja · Laboran"
          :description="
            myLabs.length
              ? `Kesiapan perangkat, sesi presensi, dan laporan operasional di ${myLabs.map((l) => l.name ?? l.code).join(', ')}`
              : 'Menunggu penugasan laboratorium dari admin'
          "
        />
        <div v-if="!myLabs.length" class="master-data__alert" role="alert">
          Belum ada penugasan laboratorium. Hubungi admin agar perangkat, sesi, dan pendaftaran
          wajah dapat diakses.
        </div>
        <div class="st-grid2">
          <UiCard v-if="canOperateDevices" title="Perangkat dan kamera">
            <div class="st-list">
              <div v-for="d in devices.slice(0, 3)" :key="d.device_id" class="st-listrow">
                <div>
                  <p class="st-listrow__title">{{ d.name }}</p>
                  <p class="st-listrow__desc">
                    Terakhir terhubung:
                    {{ d.last_seen_at ? formatDateTime(d.last_seen_at, 'Asia/Jakarta') : '-' }}
                  </p>
                  <p
                    v-if="d.is_active !== false"
                    class="st-listrow__desc"
                    data-testid="dashboard-device-queue-saturation"
                    :data-state="queueSaturationState(d)"
                  >
                    {{ queueSaturationLabel[queueSaturationState(d)] }}
                  </p>
                </div>
                <UiBadge
                  :tone="
                    isCameraReady(d)
                      ? 'present'
                      : d.health_status === 'warning' || queueSaturationState(d) === 'full'
                        ? 'late'
                        : 'neutral'
                  "
                >
                  {{
                    isCameraReady(d)
                      ? 'Kamera siap'
                      : d.health_status === 'offline'
                        ? 'Offline'
                        : d.health_status === 'warning' || queueSaturationState(d) === 'full'
                          ? 'Perlu perhatian'
                          : '-'
                  }}
                </UiBadge>
              </div>
              <UiEmptyState
                v-if="!devices.length"
                title="Belum ada perangkat"
                description="Perangkat laboratorium akan tampil di sini setelah ditugaskan."
              />
            </div>
            <div class="dashboard__card-actions">
              <UiButton variant="primary" @click="go('/app/camera-preview')"
                >Preview kamera</UiButton
              >
            </div>
          </UiCard>
          <div class="st-list">
            <UiCard
              v-if="canViewSessions"
              title="Sesi Presensi"
              :subtitle="
                activeSessionsIncomplete
                  ? activeSessions.length
                    ? `${activeSessions.length} sesi terverifikasi (data sebagian).`
                    : 'Status sesi belum dapat dipastikan.'
                  : `${activeSessions.length} sesi berjalan pada lab penugasan Anda.`
              "
            >
              <UiButton variant="primary" @click="go('/app/sessions')">Pantau sesi</UiButton>
            </UiCard>
            <UiCard
              v-if="canViewReports"
              title="Laporan Kehadiran"
              subtitle="Rekap kehadiran kelas di laboratorium penugasan."
            >
              <UiButton variant="primary" @click="go('/app/reports')">Lihat laporan</UiButton>
            </UiCard>
          </div>
        </div>
        <UiCard
          v-if="canOperateDevices"
          title="Antrean dan sinkronisasi"
          subtitle="Status antrean pengiriman perangkat lab penugasan saat dashboard dimuat"
        >
          <p
            v-for="{ state, count } in reportedSaturationCounts"
            :key="state"
            class="st-listrow__desc"
          >
            {{ queueSaturationLabel[state] }}: {{ count }} perangkat
          </p>
          <p
            v-if="saturationCounts.full"
            class="st-listrow__desc"
            data-testid="dashboard-queue-full-guidance"
          >
            {{ FULL_QUEUE_GUIDANCE }}
          </p>
          <UiEmptyState
            v-if="!queue.reported"
            title="Status antrean belum tersedia"
            description="Perangkat perlu terhubung dan mengirim laporan antrean lengkap."
          />
          <template v-else>
            <p class="st-kpi__value">
              {{ queue.pending }} menunggu
              <UiBadge :tone="queue.failed ? 'absent' : queue.pending ? 'late' : 'neutral'">
                {{ queue.failed }} gagal dikirim
              </UiBadge>
            </p>
            <p class="st-listrow__desc">
              {{ queue.reported }} dari {{ devices.length }} perangkat penugasan mengirim laporan
              antrean.
            </p>
          </template>
        </UiCard>
        <UiCard
          v-if="canEnrollFaces"
          title="Pendaftaran Wajah"
          subtitle="Kelola acuan wajah siswa di laboratorium penugasan."
        >
          <UiButton variant="primary" @click="go('/app/enrollment')">Pendaftaran Wajah</UiButton>
        </UiCard>
      </template>
    </template>
  </div>
</template>

<style scoped>
.dashboard__filters {
  display: grid;
  grid-template-columns: repeat(2, minmax(8.5rem, 1fr));
  align-items: end;
  gap: 0.75rem;
  max-width: 100%;
}
.dashboard__filter {
  display: grid;
  gap: 0.25rem;
  min-width: 0;
  color: var(--st-text-muted);
  font-size: 0.8rem;
  font-weight: 600;
}
.dashboard__filter :deep(select) {
  width: 100%;
  min-width: 0;
}
.dashboard__date-filter {
  position: relative;
  display: flex;
  align-items: center;
  width: 100%;
}
.dashboard__date-filter .st-input {
  width: 100%;
  min-width: 0;
  min-height: 44px;
  padding: 0 44px 0 14px;
  border: 1px solid var(--st-outline-variant);
  border-radius: var(--st-radius-sm);
  background-color: var(--st-surface);
  color: var(--st-text-main);
  font: 400 var(--st-font-body) / var(--st-leading-body) var(--st-font);
}
.dashboard__date-filter .st-input::-webkit-calendar-picker-indicator {
  display: none;
}
.dashboard__lab-grid--single {
  grid-template-columns: minmax(0, 1fr);
}
.dashboard__calendar-button {
  position: absolute;
  right: 4px;
  display: grid;
  width: 36px;
  height: 36px;
  z-index: 1;
  place-items: center;
  border: 0;
  border-radius: var(--st-radius-sm);
  background: transparent;
  color: var(--st-text-muted);
  cursor: pointer;
}
.dashboard__calendar-button:hover,
.dashboard__calendar-button:focus-visible {
  background: var(--st-surface-container);
  color: var(--st-primary);
}
.dashboard__calendar-button svg {
  width: 20px;
  height: 20px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 1.7;
}
.dashboard__attendance-summary {
  grid-template-columns: repeat(5, minmax(0, 1fr));
}
.dashboard__card-actions {
  margin-top: 0.75rem;
}
.dashboard__warning {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.75rem 1rem;
  border: 1px solid var(--st-border);
  border-radius: var(--st-radius-sm);
  background: var(--st-warning-tint);
  color: var(--st-text-main);
}
.dashboard__warning p {
  margin: 0;
  font-size: 0.875rem;
}
@media (max-width: 760px) {
  .dashboard__attendance-summary {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 480px) {
  .dashboard__filters {
    grid-template-columns: minmax(0, 1fr);
  }
}
.st-kpi__label {
  margin: 0 0 6px;
  font-size: 0.72rem;
  font-weight: 600;
  color: var(--st-text-muted);
}
.st-kpi__value {
  margin: 0;
  font-size: 1.5rem;
  font-weight: 800;
  color: var(--st-text-main);
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
