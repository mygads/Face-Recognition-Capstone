<script setup lang="ts">
import UiDataTable from '../components/ui/UiDataTable.vue'
import UiPagination from '../components/ui/UiPagination.vue'
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import {
  UiBadge,
  UiButton,
  UiCard,
  UiEmptyState,
  UiInput,
  UiPageHeader,
  UiSearchInput,
  UiSelect,
  UiStat,
} from '../components/ui'

const route = useRoute()
import {
  ApiError,
  downloadAttendanceReport,
  getAttendanceReportSummary,
  listAttendanceReportRows,
  listAttendanceSessions,
  listSchedules,
  type AttendanceReportQuery,
  type AttendanceReportRow,
  type AttendanceReportSummary,
  type AttendanceSession,
  type Schedule,
} from '../api/client'
import { triggerDownload } from '../utils/download'
import { formatDateTime } from '../utils/dateFormat'
import { attendanceStatusLabel } from '../utils/attendanceStatus'

const reportTimezone = 'Asia/Jakarta'
const reportCalendar = new Intl.DateTimeFormat('en-CA', {
  timeZone: reportTimezone,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})

const pageSize = 20
const filters = reactive({
  starts_on: reportDate(-6),
  ends_on: reportDate(0),
  student_number: '',
  class_id: '',
  laboratory_id: '',
  session_id: '',
  status: '',
})
const schedules = ref<Schedule[]>([])
const sessions = ref<AttendanceSession[]>([])
const auth = useAuthStore()
function hasPermission(permission: string): boolean {
  return (
    auth.account?.roles.includes('ADMIN') === true ||
    ((auth.account?.permissions ?? []) as string[]).includes(permission)
  )
}
const canExport = computed(() => hasPermission('reports_export'))
const canViewEws = computed(() => hasPermission('ews_read'))
const canLoadScheduleOptions = computed(() => hasPermission('schedule_read'))
const canLoadSessionOptions = computed(() => hasPermission('session_view'))
const canUpdateAttendance = computed(
  () =>
    canLoadSessionOptions.value &&
    (hasPermission('attendance_manual') || hasPermission('attendance_correct_closed')),
)
const loadingScheduleOptions = ref(false)
const scheduleOptionsError = ref(false)
const loadingSessionOptions = ref(false)
const sessionOptionsError = ref(false)
const scopeLabel = computed(() => {
  const roles = auth.account?.roles ?? []
  if (roles.includes('ADMIN')) return 'Cakupan: seluruh sekolah'
  if (roles.includes('TEACHER')) return 'Cakupan: kelas yang ditugaskan kepada Anda'
  return 'Cakupan: laboratorium dan kelas sesuai izin Anda'
})
function minutesLate(row: AttendanceReportRow): number | null {
  return row.minutes_late ?? null
}
const summary = ref<AttendanceReportSummary | null>(null)
const rows = ref<AttendanceReportRow[]>([])
const total = ref(0)
const tableSearch = ref('')
const reportColumns = [
  { key: 'session_time', label: 'Waktu sesi' },
  { key: 'student', label: 'Siswa' },
  { key: 'class', label: 'Kelas' },
  { key: 'lab', label: 'Laboratorium' },
  { key: 'subject', label: 'Praktikum' },
  { key: 'teacher', label: 'Guru' },
  { key: 'status', label: 'Status' },
  { key: 'late', label: 'Terlambat' },
  { key: 'note', label: 'Catatan' },
  { key: 'arrived', label: 'Waktu datang' },
  { key: 'recorded', label: 'Waktu tercatat' },
] as const
const columnToggle = ref<HTMLDetailsElement | null>(null)

function closeColumnOptions(event: KeyboardEvent): void {
  const disclosure = columnToggle.value
  if (!disclosure?.open) return
  event.preventDefault()
  event.stopPropagation()
  disclosure.open = false
  disclosure.querySelector('summary')?.focus()
}

const hiddenCols = ref<string[]>([])
function colVisible(key: string): boolean {
  return !hiddenCols.value.includes(key)
}
const visibleColCount = computed(() => reportColumns.filter((c) => colVisible(c.key)).length || 1)
function changeColumnVisibility(key: string, event: Event): void {
  const checkbox = event.target as HTMLInputElement
  if (checkbox.checked) {
    hiddenCols.value = hiddenCols.value.filter((column) => column !== key)
  } else if (visibleColCount.value > 1) {
    hiddenCols.value = [...hiddenCols.value, key]
  } else {
    checkbox.checked = true
  }
}
const visibleRows = computed(() => {
  const q = tableSearch.value.trim().toLowerCase()
  if (!q) return rows.value
  return rows.value.filter(
    (row) =>
      row.student_name.toLowerCase().includes(q) || row.student_number.toLowerCase().includes(q),
  )
})
const page = ref(0)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const appliedQuery = ref<AttendanceReportQuery | null>(null)
const isLoading = ref(false)
const downloading = ref<'csv' | 'xlsx' | null>(null)
const errorMessage = ref<string | null>(null)
const exportFeedback = ref<
  | { state: 'pending' | 'ready'; label: string }
  | { state: 'error'; label: string; message: string }
  | null
>(null)
const hasUnappliedFilters = computed(() => {
  const current = appliedQuery.value
  if (!current) return false
  const draft = buildQuery(0)
  return (Object.keys(draft) as (keyof AttendanceReportQuery)[]).some(
    (key) => draft[key] !== current[key],
  )
})
const canDownload = computed(
  () =>
    canExport.value &&
    !isLoading.value &&
    !downloading.value &&
    summary.value !== null &&
    appliedQuery.value !== null &&
    !hasUnappliedFilters.value,
)
const reportLoadFailed = ref(false)
const classOptions = computed(() => {
  const options = new Map<string, Schedule>()
  schedules.value.forEach((schedule) => options.set(schedule.class_id, schedule))
  return [...options.values()]
})
const laboratoryOptions = computed(() => {
  const options = new Map<string, Schedule>()
  schedules.value.forEach((schedule) => options.set(schedule.laboratory_id, schedule))
  return [...options.values()]
})

function reportDate(dayOffset: number): string {
  const fields = reportCalendar.formatToParts(new Date())
  const ymd = ['year', 'month', 'day'].map(
    (type) => fields.find((field) => field.type === type)?.value,
  )
  // Shift calendar dates, not elapsed local hours, on the reporting zone's date.
  const calendarDay = new Date(ymd.join('-') + 'T00:00:00Z')
  calendarDay.setUTCDate(calendarDay.getUTCDate() + dayOffset)
  return calendarDay.toISOString().slice(0, 10)
}

function formatError(error: unknown): string {
  if (error instanceof ApiError) {
    const details = error.details?.map((item) => `${item.field}: ${item.message}`)
    return details?.length ? details.join(' · ') : error.message
  }
  return 'Permintaan tidak dapat diproses. Coba lagi.'
}

function buildQuery(offset: number): AttendanceReportQuery {
  return {
    starts_on: filters.starts_on,
    ends_on: filters.ends_on,
    timezone_name: reportTimezone,
    limit: pageSize,
    offset,
    student_number: filters.student_number.trim() || undefined,
    class_id: filters.class_id || undefined,
    laboratory_id: filters.laboratory_id || undefined,
    session_id: filters.session_id || undefined,
    status: filters.status ? (filters.status as AttendanceReportQuery['status']) : undefined,
  }
}

async function applyFilters(): Promise<void> {
  if (isLoading.value) return
  page.value = 0
  reportLoadFailed.value = false
  isLoading.value = true
  errorMessage.value = null
  const query = buildQuery(0)
  try {
    const [reportSummary, reportRows] = await Promise.all([
      getAttendanceReportSummary(query),
      listAttendanceReportRows(query),
    ])
    appliedQuery.value = query
    summary.value = reportSummary
    rows.value = reportRows.items
    total.value = reportRows.pagination.total
  } catch (error) {
    reportLoadFailed.value = true
    appliedQuery.value = null
    summary.value = null
    rows.value = []
    total.value = 0
    errorMessage.value = formatError(error)
  } finally {
    isLoading.value = false
  }
}

async function goToPage(nextPage: number): Promise<void> {
  if (
    isLoading.value ||
    nextPage < 0 ||
    nextPage >= totalPages.value ||
    nextPage === page.value ||
    !appliedQuery.value
  ) {
    return
  }
  isLoading.value = true
  errorMessage.value = null
  try {
    const query = { ...appliedQuery.value, offset: nextPage * pageSize }
    const result = await listAttendanceReportRows(query)
    if (nextPage > 0 && query.offset >= result.pagination.total) {
      // Concurrent corrections can remove the requested page. Re-enter at
      // offset zero once, using the applied query rather than form drafts.
      const firstPage = { ...query, offset: 0 }
      const [freshSummary, freshRows] = await Promise.all([
        getAttendanceReportSummary(firstPage),
        listAttendanceReportRows(firstPage),
      ])
      summary.value = freshSummary
      rows.value = freshRows.items
      total.value = freshRows.pagination.total
      page.value = 0
    } else {
      rows.value = result.items
      total.value = result.pagination.total
      page.value = nextPage
    }
  } catch (error) {
    errorMessage.value = formatError(error)
  } finally {
    isLoading.value = false
  }
}

function exportScopeLabel(query: AttendanceReportQuery): string {
  const labels = [`${query.starts_on} s.d. ${query.ends_on} (WIB)`]
  if (query.student_number) labels.push(`NIS/NISN: ${query.student_number}`)
  if (query.class_id) {
    const name = classOptions.value.find((cls) => cls.class_id === query.class_id)?.class_name
    labels.push(`Kelas: ${name ?? query.class_id}`)
  }
  if (query.laboratory_id) {
    const name = laboratoryOptions.value.find(
      (lab) => lab.laboratory_id === query.laboratory_id,
    )?.laboratory_name
    labels.push(`Lab: ${name ?? query.laboratory_id}`)
  }
  if (query.session_id) {
    const session = sessions.value.find(({ id }) => id === query.session_id)
    labels.push(`Sesi: ${session ? sessionLabel(session) : query.session_id}`)
  }
  if (query.status) labels.push(`Status: ${attendanceStatusLabel(query.status)}`)
  return labels.join(' · ')
}

async function exportReport(format: 'csv' | 'xlsx'): Promise<void> {
  const applied = appliedQuery.value
  if (!canDownload.value || !applied) return
  const query = { ...applied }
  const label = `${format.toUpperCase()} (${exportScopeLabel(query)})`
  downloading.value = format
  exportFeedback.value = { state: 'pending', label }
  try {
    const { blob, filename } = await downloadAttendanceReport(query, format)
    triggerDownload(blob, filename)
    exportFeedback.value = { state: 'ready', label }
  } catch (error) {
    exportFeedback.value = { state: 'error', label, message: formatError(error) }
  } finally {
    downloading.value = null
  }
}

function pct(part: number, whole: number): string {
  if (!whole) return '0%'
  return `${((part / whole) * 100).toFixed(1)}%`
}

function formatDate(value: string | null): string {
  return value ? formatDateTime(value, reportTimezone) : '-'
}

function sessionLabel(session: AttendanceSession): string {
  return `${formatDate(session.opened_at)} · ${session.subject} · ${session.class_name}`
}

function resetFilters(): void {
  if (isLoading.value) return
  tableSearch.value = ''
  Object.assign(filters, {
    starts_on: reportDate(-6),
    ends_on: reportDate(0),
    student_number: '',
    class_id: '',
    laboratory_id: '',
    session_id: '',
    status: '',
  })
  void applyFilters()
}

async function loadScheduleOptions(): Promise<void> {
  if (!canLoadScheduleOptions.value || loadingScheduleOptions.value) return
  loadingScheduleOptions.value = true
  scheduleOptionsError.value = false
  try {
    const schedulePage = await listSchedules({ limit: 100, offset: 0 })
    schedules.value = schedulePage.items
  } catch {
    scheduleOptionsError.value = true
  } finally {
    loadingScheduleOptions.value = false
  }
}

async function loadSessionOptions(): Promise<void> {
  if (!canLoadSessionOptions.value || loadingSessionOptions.value) return
  loadingSessionOptions.value = true
  sessionOptionsError.value = false
  try {
    const sessionPage = await listAttendanceSessions({ limit: 100, offset: 0 })
    sessions.value = sessionPage.items
  } catch {
    sessionOptionsError.value = true
  } finally {
    loadingSessionOptions.value = false
  }
}

onMounted(async () => {
  // Filter dapat dipulihkan dari URL (mis. tautan EWS ?student_number=...).
  const query = route.query
  const pick = (key: string): string => {
    const value = query[key]
    return typeof value === 'string' ? value : ''
  }
  if (pick('student_number')) filters.student_number = pick('student_number')
  if (pick('status')) filters.status = pick('status')
  if (pick('class_id')) filters.class_id = pick('class_id')
  if (pick('laboratory_id')) filters.laboratory_id = pick('laboratory_id')
  if (pick('session_id')) filters.session_id = pick('session_id')
  if (pick('starts_on')) filters.starts_on = pick('starts_on')
  if (pick('ends_on')) filters.ends_on = pick('ends_on')
  await Promise.all([loadScheduleOptions(), loadSessionOptions(), applyFilters()])
})
</script>

<template>
  <div class="st-page" aria-label="Laporan kehadiran">
    <UiPageHeader
      eyebrow="Arsip & Rekapitulasi"
      title="Laporan Kehadiran"
      description="Lihat rekap kehadiran praktikum laboratorium."
    >
      <template #actions>
        <UiButton
          variant="primary"
          type="button"
          :disabled="!canDownload"
          :aria-describedby="canExport ? 'reports-export-scope' : undefined"
          data-testid="export-csv"
          @click="exportReport('csv')"
        >
          {{ downloading === 'csv' ? 'Menyiapkan CSV…' : ''
          }}<span v-if="downloading !== 'csv'" class="st-material-icon" aria-hidden="true"
            >download</span
          ><span v-if="downloading !== 'csv'">Ekspor Rekap (CSV)</span>
        </UiButton>
        <UiButton
          variant="secondary"
          type="button"
          :disabled="!canDownload"
          :aria-describedby="canExport ? 'reports-export-scope' : undefined"
          data-testid="export-xlsx"
          @click="exportReport('xlsx')"
        >
          {{ downloading === 'xlsx' ? 'Menyiapkan XLSX…' : 'XLSX' }}
        </UiButton>
      </template>
    </UiPageHeader>
    <p class="st-table__muted" data-testid="reports-scope">{{ scopeLabel }}</p>
    <p class="st-table__muted">Tanggal filter dan waktu pada tabel menggunakan WIB.</p>
    <p v-if="!canExport" class="st-table__muted">
      Ekspor membutuhkan izin “Ekspor Laporan”. Minta admin mengaktifkan delegasi bila perlu.
    </p>
    <p v-else id="reports-export-scope" class="st-table__muted" role="status">
      <span v-if="isLoading">Tunggu hasil filter selesai dimuat sebelum mengekspor.</span>
      <span v-else-if="hasUnappliedFilters">Terapkan perubahan filter sebelum mengekspor.</span>
      <span v-else>
        Ekspor memakai filter laporan yang sudah diterapkan, bukan pencarian pada halaman tabel.
        Waktu di CSV/XLSX menyertakan offset zona waktu (misalnya +00:00 untuk UTC), bukan tampilan
        WIB.
      </span>
    </p>
    <div role="status" data-testid="report-export-status">
      <p v-if="exportFeedback?.state === 'pending'" class="st-table__muted">
        Sedang menyiapkan {{ exportFeedback.label }}.
      </p>
      <p v-else-if="exportFeedback?.state === 'ready'" class="st-table__muted">
        Unduhan {{ exportFeedback.label }} dikirim ke browser.
      </p>
    </div>
    <p v-if="exportFeedback?.state === 'error'" class="st-alert st-alert--error" role="alert">
      Ekspor belum dapat disiapkan: {{ exportFeedback.label }}. {{ exportFeedback.message }}
    </p>

    <UiCard title="Filter laporan">
      <template #header>
        <UiButton variant="secondary" type="button" :disabled="isLoading" @click="resetFilters">
          Reset filter
        </UiButton>
      </template>
      <form aria-label="Filter laporan" @submit.prevent="applyFilters">
        <div class="reports__filters st-data-filter-grid">
          <label class="st-field"
            ><span>Mulai tanggal</span><UiInput v-model="filters.starts_on" type="date" required
          /></label>
          <label class="st-field"
            ><span>Sampai tanggal</span
            ><UiInput v-model="filters.ends_on" type="date" required :min="filters.starts_on"
          /></label>
          <label class="st-field"
            ><span>Siswa · NIS/NISN</span
            ><UiInput v-model="filters.student_number" type="text" placeholder="Contoh: 2401"
          /></label>
          <label v-if="canLoadScheduleOptions" class="st-field"
            ><span>Laboratorium</span>
            <UiSelect
              v-model="filters.laboratory_id"
              :disabled="loadingScheduleOptions || scheduleOptionsError"
            >
              <option value="">Semua laboratorium</option>
              <option
                v-for="lab in laboratoryOptions"
                :key="lab.laboratory_id"
                :value="lab.laboratory_id"
              >
                {{ lab.laboratory_name }}
              </option>
            </UiSelect>
          </label>
          <label v-if="canLoadScheduleOptions" class="st-field"
            ><span>Kelas</span>
            <UiSelect
              v-model="filters.class_id"
              :disabled="loadingScheduleOptions || scheduleOptionsError"
            >
              <option value="">Semua kelas</option>
              <option v-for="cls in classOptions" :key="cls.class_id" :value="cls.class_id">
                {{ cls.class_name }}
              </option>
            </UiSelect>
          </label>
          <label v-if="canLoadSessionOptions" class="st-field"
            ><span>Sesi Praktikum</span>
            <UiSelect
              v-model="filters.session_id"
              :disabled="loadingSessionOptions || sessionOptionsError"
            >
              <option value="">Semua sesi</option>
              <option v-for="session in sessions" :key="session.id" :value="session.id">
                {{ sessionLabel(session) }}
              </option>
            </UiSelect>
          </label>
          <label class="st-field"
            ><span>Status Kehadiran</span>
            <UiSelect v-model="filters.status">
              <option value="">Semua Status</option>
              <option value="present">{{ attendanceStatusLabel('present') }}</option>
              <option value="late">{{ attendanceStatusLabel('late') }}</option>
              <option value="absent">{{ attendanceStatusLabel('absent') }}</option>
              <option value="excused">{{ attendanceStatusLabel('excused') }}</option>
              <option value="not_recorded">{{ attendanceStatusLabel('not_recorded') }}</option>
            </UiSelect>
          </label>
        </div>
        <p v-if="!canLoadScheduleOptions || !canLoadSessionOptions" class="st-table__muted">
          Pilihan filter mengikuti izin jadwal dan sesi akun ini.
        </p>
        <p v-if="loadingScheduleOptions" class="st-table__muted" role="status">
          Memuat pilihan kelas dan laboratorium…
        </p>
        <div v-else-if="canLoadScheduleOptions && scheduleOptionsError">
          <p class="st-table__muted" role="status">
            Pilihan kelas dan laboratorium belum dapat dimuat. Filter lain tetap tersedia.
          </p>
          <UiButton
            type="button"
            variant="secondary"
            size="sm"
            data-testid="retry-report-schedule-options"
            @click="loadScheduleOptions"
          >
            Muat ulang pilihan kelas dan lab
          </UiButton>
        </div>
        <p v-if="loadingSessionOptions" class="st-table__muted" role="status">
          Memuat pilihan sesi…
        </p>
        <div v-else-if="canLoadSessionOptions && sessionOptionsError">
          <p class="st-table__muted" role="status">
            Pilihan sesi belum dapat dimuat. Filter lain tetap tersedia.
          </p>
          <UiButton
            type="button"
            variant="secondary"
            size="sm"
            data-testid="retry-report-session-options"
            @click="loadSessionOptions"
          >
            Muat ulang pilihan sesi
          </UiButton>
        </div>
        <div class="st-data-filter-actions">
          <UiButton
            variant="primary"
            type="submit"
            :class="{ 'st-btn--disabled': isLoading }"
            :aria-disabled="isLoading || undefined"
            :aria-busy="isLoading"
          >
            {{ isLoading ? 'Memuat…' : 'Terapkan filter' }}
          </UiButton>
        </div>
      </form>
    </UiCard>

    <p v-if="errorMessage" class="st-alert st-alert--error" role="alert">{{ errorMessage }}</p>

    <div v-if="summary" class="st-kpi" aria-label="Ringkasan kehadiran">
      <UiStat
        label="Total baris laporan"
        :value="summary.total_rows"
        :caption="`${total} baris untuk filter ini`"
        icon="groups"
        :progress="100"
      />
      <UiStat
        label="Hadir tepat waktu"
        :value="summary.present_count"
        :caption="`${pct(summary.present_count, summary.total_rows)} dari total`"
        tone="success"
        icon="check_circle"
        :progress="(summary.present_count / Math.max(1, summary.total_rows)) * 100"
      />
      <UiStat
        label="Terlambat"
        :value="summary.late_count"
        :caption="`${pct(summary.late_count, summary.total_rows)} dari total`"
        tone="warning"
        icon="schedule"
        :progress="(summary.late_count / Math.max(1, summary.total_rows)) * 100"
      />
      <UiStat
        label="Absen"
        :value="summary.absent_count"
        :caption="`${pct(summary.absent_count, summary.total_rows)} dari total`"
        tone="danger"
        icon="cancel"
        :progress="(summary.absent_count / Math.max(1, summary.total_rows)) * 100"
      />
    </div>

    <div v-if="summary && summary.absent_count > 0" class="st-notice st-notice--info" role="note">
      <span class="st-material-icon st-notice__icon" aria-hidden="true">info</span>
      <div class="st-notice__text">
        <strong>Catatan kehadiran berstatus absen</strong>
        <p>
          {{ summary.absent_count }} catatan berstatus absen. Petugas yang memiliki izin dapat
          memperbaruinya melalui Sesi Presensi.
        </p>
      </div>
      <RouterLink v-if="canUpdateAttendance" class="st-btnlink" to="/app/sessions"
        >Perbarui di Sesi Presensi →</RouterLink
      >
    </div>

    <UiCard
      class="reports__attendance-card"
      title="Daftar Presensi Peserta Praktikum"
      :subtitle="`${total} entri`"
    >
      <template #header>
        <div class="reports__tabletools">
          <UiSearchInput
            v-model="tableSearch"
            placeholder="Cari di halaman ini…"
            aria-label="Cari NIS atau nama siswa"
          />
          <details ref="columnToggle" class="st-coltoggle" @keydown.esc="closeColumnOptions">
            <summary><span class="st-material-icon" aria-hidden="true">tune</span>Kolom</summary>
            <div class="st-coltoggle__panel" role="group" aria-label="Visibilitas kolom">
              <label v-for="c in reportColumns" :key="c.key">
                <input
                  type="checkbox"
                  :checked="colVisible(c.key)"
                  :disabled="visibleColCount === 1 && colVisible(c.key)"
                  @change="changeColumnVisibility(c.key, $event)"
                />
                {{ c.label }}
              </label>
            </div>
          </details>
        </div>
      </template>
      <UiDataTable
        caption="Rincian laporan kehadiran"
        mobile-scroll-hint="Geser tabel ke samping untuk melihat kolom lain."
        table-class="reports__table"
        :busy="isLoading"
      >
        <thead>
          <tr>
            <th v-if="colVisible('session_time')" scope="col">Waktu sesi</th>
            <th v-if="colVisible('student')" scope="col">Siswa</th>
            <th v-if="colVisible('class')" scope="col">Kelas</th>
            <th v-if="colVisible('lab')" scope="col">Laboratorium</th>
            <th v-if="colVisible('subject')" scope="col">Praktikum</th>
            <th v-if="colVisible('teacher')" scope="col">Guru</th>
            <th v-if="colVisible('status')" scope="col">Status</th>
            <th v-if="colVisible('late')" scope="col">Terlambat</th>
            <th v-if="colVisible('note')" scope="col">Catatan</th>
            <th v-if="colVisible('arrived')" scope="col">Waktu datang</th>
            <th v-if="colVisible('recorded')" scope="col">Waktu tercatat</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="isLoading">
            <td :colspan="visibleColCount" class="st-table__empty">
              <UiEmptyState title="Memuat laporan…" />
            </td>
          </tr>
          <tr v-else-if="visibleRows.length === 0">
            <td :colspan="visibleColCount" class="st-table__empty">
              <UiEmptyState
                :title="
                  reportLoadFailed
                    ? 'Laporan belum dapat dimuat'
                    : tableSearch.trim()
                      ? 'Tidak ada siswa yang cocok di halaman ini'
                      : 'Tidak ada data untuk filter ini'
                "
                :description="
                  reportLoadFailed
                    ? 'Coba terapkan ulang filter untuk memuat data.'
                    : tableSearch.trim()
                      ? 'Ubah pencarian atau gunakan filter NIS/NISN untuk mencari seluruh hasil laporan.'
                      : 'Ubah rentang tanggal atau filter untuk menampilkan laporan.'
                "
              />
            </td>
          </tr>
          <tr v-for="row in visibleRows" v-else :key="`${row.session_id}-${row.student_id}`">
            <td v-if="colVisible('session_time')" data-label="Waktu sesi" class="st-table__mono">
              {{ formatDate(row.session_opened_at) }}
            </td>
            <td v-if="colVisible('student')" data-label="Siswa">
              <strong>{{ row.student_name }}</strong
              ><span class="st-table__sub">{{ row.student_number }}</span>
            </td>
            <td v-if="colVisible('class')" data-label="Kelas">{{ row.class_name }}</td>
            <td v-if="colVisible('lab')" data-label="Laboratorium">{{ row.laboratory_name }}</td>
            <td v-if="colVisible('subject')" data-label="Praktikum">{{ row.subject }}</td>
            <td v-if="colVisible('teacher')" data-label="Guru">{{ row.teacher_name }}</td>
            <td v-if="colVisible('status')" data-label="Status">
              <UiBadge
                :tone="
                  row.status === 'present'
                    ? 'present'
                    : row.status === 'late'
                      ? 'late'
                      : row.status === 'absent'
                        ? 'absent'
                        : row.status === 'excused'
                          ? 'excused'
                          : 'neutral'
                "
                >{{ attendanceStatusLabel(row.status) }}</UiBadge
              >
            </td>
            <td v-if="colVisible('late')" data-label="Terlambat">
              <small v-if="minutesLate(row) != null">telat {{ minutesLate(row) }} mnt</small>
              <span v-else class="st-table__muted">-</span>
            </td>
            <td v-if="colVisible('note')" data-label="Catatan">
              <small v-if="row.note">{{ row.note }}</small>
              <span v-else class="st-table__muted">-</span>
            </td>
            <td v-if="colVisible('arrived')" data-label="Waktu datang" class="st-table__mono">
              {{ formatDate(row.occurred_at ?? null) }}
            </td>
            <td v-if="colVisible('recorded')" data-label="Waktu tercatat" class="st-table__mono">
              {{ formatDate(row.recorded_at) }}
            </td>
          </tr>
        </tbody>
      </UiDataTable>
      <UiPagination
        :page="page + 1"
        :total-pages="totalPages"
        :page-size="pageSize"
        :total="total"
        :disabled="isLoading"
        label="baris laporan"
        @update:page="goToPage($event - 1)"
      />
    </UiCard>

    <UiCard
      v-if="canViewEws"
      title="Siswa perlu perhatian"
      subtitle="Daftar pantauan dan catatan tindak lanjut tersedia di halaman Peringatan Dini."
      data-testid="ews-panel"
    >
      <template #header>
        <RouterLink class="st-btnlink" to="/app/ews">Buka Peringatan Dini</RouterLink>
      </template>
    </UiCard>
  </div>
</template>

<style scoped>
.st-coltoggle > summary:focus-visible {
  outline: 2px solid var(--st-primary-container);
  outline-offset: 2px;
}

@media (max-width: 480px) {
  .reports__attendance-card :deep(.st-card__head) {
    flex-direction: column;
    align-items: stretch;
  }

  .reports__tabletools {
    flex-direction: column;
    align-items: stretch;
    min-inline-size: 0;
  }

  .st-coltoggle {
    min-inline-size: 0;
  }

  .st-coltoggle__panel {
    position: static;
    min-inline-size: 0;
    margin-block-start: 0.375rem;
  }

  .st-coltoggle__panel label {
    min-block-size: 2.75rem;
  }
}
</style>
