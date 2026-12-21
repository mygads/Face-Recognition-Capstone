<script setup lang="ts">
import UiDataTable from '../components/ui/UiDataTable.vue'
import UiRowAction from '../components/ui/UiRowAction.vue'
import UiPagination from '../components/ui/UiPagination.vue'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  ApiError,
  createEwsFollowUp,
  listAtRiskStudents,
  listAttendanceReportRows,
  listEwsFollowUps,
  updateEwsFollowUp,
  type AtRiskPage,
  type AttendanceReportRow,
  type EwsFollowUp,
} from '../api/client'
import { useAuthStore } from '../stores/auth'
import { attendanceStatusLabel } from '../utils/attendanceStatus'
import { formatDateTime } from '../utils/dateFormat'
import UiAvatar from '../components/ui/UiAvatar.vue'
import UiBadge from '../components/ui/UiBadge.vue'
import UiButton from '../components/ui/UiButton.vue'
import UiCard from '../components/ui/UiCard.vue'
import UiDrawer from '../components/ui/UiDrawer.vue'
import UiEmptyState from '../components/ui/UiEmptyState.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'
import UiStat from '../components/ui/UiStat.vue'
import UiTextarea from '../components/ui/UiTextarea.vue'

const auth = useAuthStore()
const canFollowUp = computed(() => {
  const perms = (auth.account?.permissions ?? []) as string[]
  if ((auth.account?.roles ?? []).includes('ADMIN')) return true
  return perms.includes('ews_follow_up')
})
const canViewReports = computed(() => {
  const perms = (auth.account?.permissions ?? []) as string[]
  if ((auth.account?.roles ?? []).includes('ADMIN')) return true
  return perms.includes('reports_read')
})
const page = ref<AtRiskPage | null>(null)
const currentPage = ref(1)
const pageSize = 20
const triggerLimit = 5
const watchlistTimezone = 'Asia/Jakarta'
const watchlistDateFormatter = new Intl.DateTimeFormat('id-ID', {
  timeZone: watchlistTimezone,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})
const totalPages = computed(() =>
  Math.max(1, Math.ceil((page.value?.pagination.total ?? 0) / pageSize)),
)
const selectedStudent = ref<string | null>(null)
const notes = ref<EwsFollowUp[]>([])
const triggerRows = ref<AttendanceReportRow[]>([])
const triggersLoading = ref(false)
const notesLoading = ref(false)
const notesError = ref<string | null>(null)
const triggersError = ref<string | null>(null)
const isSavingNotes = ref(false)
let detailVersion = 0
const noteText = ref('')
const isLoading = ref(false)
const failedPage = ref<number | null>(null)
let watchlistVersion = 0
const error = ref<string | null>(null)
const noteActionError = ref<string | null>(null)
type NoteCreateState =
  | { phase: 'pending' | 'check' | 'reviewed'; draft: string }
  | { phase: 'rejected'; draft: string; error: string }
const noteCreates = ref(new Map<string, NoteCreateState>())
const selectedNoteCreate = computed(() =>
  selectedStudent.value ? noteCreates.value.get(selectedStudent.value) : undefined,
)
const uncertainNote = computed(() => {
  const phase = selectedNoteCreate.value?.phase
  return phase === 'check' || phase === 'reviewed' ? phase : null
})
const noteWritePending = computed(
  () => isSavingNotes.value || selectedNoteCreate.value?.phase === 'pending',
)
let notesReadVersion = 0
let disposed = false
const message = ref<string | null>(null)
const hasTriggerTimestamp = computed(() =>
  Number.isFinite(new Date(page.value?.generated_at ?? Number.NaN).getTime()),
)
const selectedStudentNumber = computed(() => selectedRow.value?.student_number ?? '')
const selectedRow = computed(
  () => page.value?.items.find((s) => s.student_id === selectedStudent.value) ?? null,
)
const openNotesCount = computed(() => notes.value.filter((n) => n.status === 'open').length)
const riskTone = computed(() => {
  if (!page.value || !selectedRow.value) return 'late'
  return selectedRow.value.absence_pct >= page.value.effective_absence_pct_threshold
    ? 'absent'
    : 'late'
})
const riskLabel = computed(() =>
  riskTone.value === 'absent' ? 'Tingkat Risiko: Tinggi' : 'Tingkat Risiko: Sedang',
)

function watchlistDate(value: Date): string {
  const parts = watchlistDateFormatter.formatToParts(value)
  return ['year', 'month', 'day']
    .map((type) => parts.find((part) => part.type === type)?.value)
    .join('-')
}

function sourceLabel(source: AttendanceReportRow['source']): string {
  if (source === 'face_recognition') return 'Rekaman biometrik'
  if (source === 'manual') return 'Penanda manual'
  if (source === 'system') return 'Tercatat oleh sistem'
  return 'Sumber tidak tercatat'
}

function formatError(err: unknown): string {
  if (err instanceof ApiError) return err.message
  return 'Data peringatan dini belum dapat dimuat.'
}

async function load(nextPage = currentPage.value): Promise<void> {
  if (isLoading.value || selectedStudent.value !== null) return
  const version = ++watchlistVersion
  const isCurrent = () => version === watchlistVersion
  isLoading.value = true
  error.value = null
  try {
    const result = await listAtRiskStudents({ limit: pageSize, offset: (nextPage - 1) * pageSize })
    if (!isCurrent()) return
    page.value = result
    currentPage.value = nextPage
    failedPage.value = null
  } catch (err) {
    if (isCurrent()) {
      error.value = formatError(err)
      failedPage.value = nextPage
    }
  } finally {
    if (isCurrent()) isLoading.value = false
  }
}

function reloadWatchlist(): void {
  void load(failedPage.value ?? currentPage.value)
}

function isCurrentDetail(studentId: string, version: number): boolean {
  return selectedStudent.value === studentId && detailVersion === version
}

function resetDetail(): void {
  notes.value = []
  triggerRows.value = []
  noteText.value = ''
  message.value = null
  noteActionError.value = null
  notesError.value = null
  triggersError.value = null
  notesLoading.value = false
  triggersLoading.value = false
  isSavingNotes.value = false
}

function rememberInterruptedNoteDraft(): void {
  const pending = selectedNoteCreate.value
  if (pending && pending.phase !== 'pending') pending.draft = noteText.value
}

function closeDetail(): void {
  rememberInterruptedNoteDraft()
  detailVersion += 1
  selectedStudent.value = null
  resetDetail()
}

async function loadNotes(studentId: string, version: number, supersede = false): Promise<boolean> {
  if (!isCurrentDetail(studentId, version) || (notesLoading.value && !supersede)) return false
  const request = ++notesReadVersion
  const isCurrent = () => request === notesReadVersion && isCurrentDetail(studentId, version)
  notesError.value = null
  notesLoading.value = true
  try {
    const result = await listEwsFollowUps(studentId)
    if (!isCurrent()) return false
    notes.value = result
    return true
  } catch (err) {
    if (isCurrent()) {
      notes.value = []
      notesError.value = formatError(err)
    }
    return false
  } finally {
    if (isCurrent()) notesLoading.value = false
  }
}

async function loadTriggerRows(studentId: string, version: number): Promise<void> {
  if (!canViewReports.value || !isCurrentDetail(studentId, version) || triggersLoading.value) return
  triggersError.value = null
  triggersLoading.value = true
  try {
    const snapshot = page.value
    const ends = new Date(snapshot?.generated_at ?? Number.NaN)
    if (!snapshot || !Number.isFinite(ends.getTime())) {
      triggersError.value =
        'Waktu daftar pantauan belum tersedia. Tutup panel lalu muat ulang daftar pantauan.'
      return
    }
    // Use the same Jakarta calendar day as the server's watchlist, even
    // when the phone clock is wrong or the drawer is opened after midnight.
    const starts = new Date(ends.getTime() - snapshot.effective_window_days * 24 * 60 * 60 * 1000)
    const query = {
      starts_on: watchlistDate(starts),
      ends_on: watchlistDate(ends),
      opened_through: ends.toISOString(),
      timezone_name: watchlistTimezone,
      student_id: studentId,
      limit: triggerLimit,
    }
    // Filter before pagination; recent present sessions must not hide older triggers.
    const [absences, lateArrivals] = await Promise.all([
      // Like the watchlist, only use absences from finalized sessions.
      // Keep the cutoff fixed even when this drawer is opened later.
      listAttendanceReportRows({
        ...query,
        status: 'absent',
        closed_through: query.opened_through,
      }),
      listAttendanceReportRows({ ...query, status: 'late' }),
    ])
    if (isCurrentDetail(studentId, version) && canViewReports.value) {
      triggerRows.value = [...absences.items, ...lateArrivals.items]
        .sort((a, b) => Date.parse(b.session_opened_at) - Date.parse(a.session_opened_at))
        .slice(0, triggerLimit)
    }
  } catch (err) {
    if (isCurrentDetail(studentId, version) && canViewReports.value) {
      triggersError.value = formatError(err)
    }
  } finally {
    if (isCurrentDetail(studentId, version)) triggersLoading.value = false
  }
}

function openStudent(studentId: string): void {
  if (isLoading.value || !page.value?.items.some((item) => item.student_id === studentId)) return
  rememberInterruptedNoteDraft()
  const version = ++detailVersion
  resetDetail()
  selectedStudent.value = studentId
  const interrupted = selectedNoteCreate.value
  if (interrupted) noteText.value = interrupted.draft
  if (interrupted?.phase === 'rejected') noteActionError.value = interrupted.error
  void loadNotes(studentId, version)
  void loadTriggerRows(studentId, version)
}

async function retryNotes(): Promise<void> {
  const studentId = selectedStudent.value
  const version = detailVersion
  if (!studentId || noteWritePending.value) return
  if (await loadNotes(studentId, version)) {
    if (isCurrentDetail(studentId, version) && uncertainNote.value === 'check') {
      noteCreates.value.set(studentId, { phase: 'reviewed', draft: noteText.value })
    }
  }
}

function allowNoteResend(): void {
  if (
    selectedStudent.value &&
    uncertainNote.value === 'reviewed' &&
    !notesLoading.value &&
    !notesError.value
  ) {
    noteCreates.value.delete(selectedStudent.value)
  }
}

function retryTriggers(): void {
  const studentId = selectedStudent.value
  if (!studentId || !hasTriggerTimestamp.value) return
  void loadTriggerRows(studentId, detailVersion)
}

async function saveNoteAction(
  action: (studentId: string) => Promise<unknown>,
  afterSave?: () => void,
): Promise<void> {
  const studentId = selectedStudent.value
  const version = detailVersion
  if (
    !studentId ||
    !canFollowUp.value ||
    noteWritePending.value ||
    notesLoading.value ||
    notesError.value
  )
    return
  isSavingNotes.value = true
  noteActionError.value = null
  message.value = null
  try {
    await action(studentId)
    if (!isCurrentDetail(studentId, version)) return
    afterSave?.()
    await loadNotes(studentId, version)
  } catch (err) {
    if (isCurrentDetail(studentId, version)) noteActionError.value = formatError(err)
  } finally {
    if (isCurrentDetail(studentId, version)) isSavingNotes.value = false
  }
}

async function addNote(): Promise<void> {
  const studentId = selectedStudent.value
  const draft = noteText.value
  if (
    !studentId ||
    !draft.trim() ||
    !canFollowUp.value ||
    noteWritePending.value ||
    uncertainNote.value ||
    notesLoading.value ||
    notesError.value
  )
    return

  noteCreates.value.set(studentId, { phase: 'pending', draft })
  noteActionError.value = null
  message.value = null
  try {
    await createEwsFollowUp(studentId, draft.trim())
  } catch (err) {
    if (disposed) return
    const definitivelyRejected =
      err instanceof ApiError && err.status >= 400 && err.status < 500 && err.status !== 408
    if (definitivelyRejected) {
      const error = formatError(err)
      noteCreates.value.set(studentId, { phase: 'rejected', draft, error })
      if (selectedStudent.value === studentId) noteActionError.value = error
    } else {
      noteCreates.value.set(studentId, { phase: 'check', draft })
    }
    return
  }
  if (disposed) return
  noteCreates.value.delete(studentId)
  if (selectedStudent.value !== studentId) return
  noteText.value = ''
  message.value = 'Catatan tindak lanjut tersimpan.'
  // A reopened drawer may still have a pre-acknowledgement read in flight.
  await loadNotes(studentId, detailVersion, true)
}

function markDone(note: EwsFollowUp): void {
  if (!notes.value.some((current) => current.id === note.id)) return
  void saveNoteAction(
    (studentId) => updateEwsFollowUp(studentId, note.id, 'done'),
    () => {
      message.value = 'Catatan tindak lanjut ditandai selesai.'
    },
  )
}

onMounted(() => void load())
onBeforeUnmount(() => {
  disposed = true
  noteCreates.value.clear()
  watchlistVersion += 1
  detailVersion += 1
})
</script>

<template>
  <div class="st-page" aria-label="Peringatan dini">
    <UiPageHeader
      eyebrow="Pemantauan"
      title="Sistem Peringatan Dini (Early Warning System)"
      description="Pantau ketidakhadiran dan keterlambatan praktikum berdasarkan ambang dan periode yang ditetapkan."
    >
      <template #actions>
        <UiButton
          variant="secondary"
          type="button"
          data-testid="reload-ews-watchlist"
          :disabled="isLoading"
          @click="reloadWatchlist"
        >
          {{ error ? 'Coba lagi muat daftar pantauan' : 'Muat ulang daftar pantauan' }}
        </UiButton>
        <UiButton
          v-if="canFollowUp && (page?.items.length ?? 0) > 0"
          variant="primary"
          type="button"
          :disabled="isLoading"
          @click="page && openStudent(page.items[0].student_id)"
          >Buka detail siswa pertama</UiButton
        >
      </template>
    </UiPageHeader>
    <p v-if="page" class="st-table__muted" data-testid="ews-thresholds">
      Periode pantau: {{ page.effective_window_days }} hari · ambang Alpha
      {{ page.effective_absence_pct_threshold }}% · ambang terlambat
      {{ page.effective_late_count_threshold }} kali
    </p>
    <p v-if="isLoading" class="st-table__muted" role="status">Memuat daftar pantauan…</p>
    <p v-if="error" class="st-alert st-alert--error" role="alert">
      <template v-if="page && failedPage !== null">
        Halaman {{ failedPage }} belum dapat dimuat. Masih menampilkan halaman {{ currentPage }}.
      </template>
      {{ error }}
    </p>

    <div v-if="page" class="st-kpi">
      <UiStat
        label="Ambang keterlambatan"
        :value="`≥ ${page.effective_late_count_threshold} sesi`"
        caption="Sesi terlambat dalam jendela pantau"
        tone="warning"
      />
      <UiStat
        label="Ambang Alpha (tanpa keterangan)"
        :value="`≥ ${page.effective_absence_pct_threshold}%`"
        caption="Persentase Alpha selama periode pantau"
        tone="danger"
      />
      <UiStat
        label="Siswa dalam pantauan"
        :value="`${page.pagination.total} siswa`"
        :caption="`${page.items.length} siswa pada halaman ini`"
        tone="info"
      />
    </div>

    <UiCard
      title="Daftar pantauan siswa"
      subtitle="Siswa yang mencapai ambang ketidakhadiran atau keterlambatan dalam periode pantau."
    >
      <UiDataTable
        caption="Siswa yang perlu perhatian"
        :busy="isLoading"
        mobile-scroll-hint="Geser tabel ke samping untuk melihat status dan aksi."
      >
        <thead>
          <tr>
            <th scope="col" class="st-table__numeric">No.</th>
            <th scope="col">Nomor siswa</th>
            <th scope="col">Nama siswa</th>
            <th scope="col">Kelas</th>
            <th scope="col">Indikator pemicu</th>
            <th scope="col">Jumlah kejadian</th>
            <th scope="col">Status</th>
            <th scope="col" class="st-table__actions">Aksi</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!page?.items.length">
            <td colspan="8" class="st-table__empty">
              <UiEmptyState
                :title="
                  isLoading
                    ? 'Memuat data peringatan dini…'
                    : error
                      ? 'Peringatan dini belum dapat dimuat'
                      : 'Belum ada siswa yang perlu perhatian'
                "
              />
            </td>
          </tr>
          <tr
            v-for="(st, i) in page?.items ?? []"
            v-else
            :key="st.student_id"
            data-testid="ews-row"
          >
            <td class="st-table__numeric">{{ (currentPage - 1) * pageSize + i + 1 }}</td>
            <td class="st-table__mono">{{ st.student_number }}</td>
            <td>
              <span class="st-table__who"><UiAvatar :name="st.full_name" />{{ st.full_name }}</span>
            </td>
            <td>{{ st.class_name }}</td>
            <td>
              <UiBadge
                :tone="
                  page && st.absence_pct >= page.effective_absence_pct_threshold ? 'absent' : 'late'
                "
              >
                {{
                  page && st.absence_pct >= page.effective_absence_pct_threshold
                    ? 'Akumulasi Alpha'
                    : 'Akumulasi Terlambat'
                }}
              </UiBadge>
            </td>
            <td class="st-table__mono">
              {{ st.absence_pct }}% Alpha · {{ st.late_count }} kali terlambat
            </td>
            <td>
              <UiBadge
                :tone="
                  page && st.absence_pct >= page.effective_absence_pct_threshold ? 'absent' : 'late'
                "
              >
                {{
                  page && st.absence_pct >= page.effective_absence_pct_threshold
                    ? 'Perlu Tindak Lanjut'
                    : 'Dipantau'
                }}
              </UiBadge>
            </td>
            <td class="st-table__actions">
              <UiRowAction
                title="Lihat detail siswa"
                icon="view"
                :disabled="isLoading"
                @click="openStudent(st.student_id)"
              >
                Detail siswa
              </UiRowAction>
              <UiRowAction
                v-if="canViewReports"
                icon="history"
                title="Lihat riwayat kehadiran"
                :to="`/app/reports?student_number=${st.student_number}`"
                data-testid="ews-to-report"
                >Riwayat</UiRowAction
              >
            </td>
          </tr>
        </tbody>
      </UiDataTable>
      <UiPagination
        :page="currentPage"
        :total-pages="totalPages"
        :page-size="pageSize"
        :total="page?.pagination.total ?? 0"
        :disabled="isLoading"
        label="siswa terpantau"
        @update:page="load"
      />
    </UiCard>

    <UiDrawer v-if="selectedStudent !== null" title="Detail peringatan dini" @close="closeDetail">
      <div v-if="selectedStudent" data-testid="ews-detail">
        <p v-if="noteActionError" class="st-alert st-alert--error" role="alert">
          {{ noteActionError }}
        </p>
        <p v-if="message" class="st-alert st-alert--success" role="status">{{ message }}</p>
        <div v-if="selectedRow" class="st-ewshead">
          <p class="st-ewshead__name">
            {{ selectedRow.full_name }}
            <span class="st-table__muted">(NIS: {{ selectedRow.student_number }})</span>
          </p>
          <p class="st-ewshead__chips">
            <UiBadge tone="info">{{ selectedRow.class_name }}</UiBadge>
            <UiBadge :tone="openNotesCount > 0 ? 'absent' : 'late'"
              >Status: {{ openNotesCount > 0 ? 'Terbuka' : 'Dipantau' }}</UiBadge
            >
          </p>
          <p v-if="notes[0]?.author_name" class="st-table__muted">{{ notes[0].author_name }}</p>
        </div>
        <div class="st-ewssec">
          <div class="st-ewssec__head">
            <h3>Ringkasan pemicu sistem</h3>
            <UiBadge :tone="riskTone">{{ riskLabel }}</UiBadge>
          </div>
          <p v-if="selectedRow" class="st-table__muted">
            {{ selectedRow.absent_count }} kali Alpha · {{ selectedRow.late_count }} kali terlambat
            dari {{ selectedRow.total_sessions }} sesi terpantau.
          </p>
        </div>
        <div class="st-ewssec">
          <div class="st-ewssec__head">
            <h3>Sesi terkait pemicu EWS (WIB)</h3>
            <span v-if="canViewReports && !triggersLoading && !triggersError" class="st-chip"
              >{{ triggerRows.length }} sesi ditampilkan</span
            >
          </div>
          <p v-if="!canViewReports" class="st-table__muted">
            Rincian sesi membutuhkan izin Lihat Laporan. Ringkasan pemicu di atas tetap tersedia.
          </p>
          <p v-else-if="triggersLoading" class="st-table__muted" role="status">
            Memuat sesi terkait…
          </p>
          <div v-else-if="triggersError">
            <p class="st-alert st-alert--error" role="alert">
              Rincian sesi belum dapat dimuat. {{ triggersError }}
            </p>
            <UiButton
              v-if="hasTriggerTimestamp"
              variant="secondary"
              type="button"
              data-testid="retry-ews-triggers"
              @click="retryTriggers"
            >
              Coba lagi muat sesi terkait
            </UiButton>
          </div>
          <ol v-else-if="triggerRows.length" class="st-ewslist">
            <li
              v-for="(row, idx) in triggerRows"
              :key="row.attendance_record_id ?? row.session_id"
              class="st-ewslist__item"
            >
              <span class="st-ewslist__num" aria-hidden="true">{{ idx + 1 }}</span>
              <div>
                <p class="st-listrow__title">{{ row.subject || 'Sesi praktikum' }}</p>
                <p class="st-listrow__desc">
                  {{ formatDateTime(row.session_opened_at, watchlistTimezone) }} ·
                  {{ row.laboratory_name }}
                </p>
                <p class="st-listrow__desc">
                  {{ sourceLabel(row.source) }}{{ row.note ? ` · ${row.note}` : '' }}
                </p>
              </div>
              <UiBadge :tone="row.status === 'absent' ? 'absent' : 'late'">{{
                attendanceStatusLabel(row.status)
              }}</UiBadge>
            </li>
          </ol>
          <p v-else class="st-table__muted">
            Tidak ada catatan Alpha atau terlambat dalam periode pantau.
          </p>
        </div>
        <div class="st-ewssec">
          <div class="st-ewssec__head">
            <h3>Riwayat tindak lanjut</h3>
            <span v-if="!notesLoading && !notesError" class="st-table__muted"
              >{{ openNotesCount }} catatan aktif</span
            >
          </div>
        </div>
        <p v-if="notesLoading" class="st-table__muted" role="status">Memuat tindak lanjut…</p>
        <div v-else-if="notesError">
          <p class="st-alert st-alert--error" role="alert">
            Riwayat tindak lanjut belum dapat dimuat. {{ notesError }}
          </p>
          <UiButton
            variant="secondary"
            type="button"
            data-testid="retry-ews-notes"
            :disabled="noteWritePending"
            @click="retryNotes"
          >
            Coba lagi muat riwayat
          </UiButton>
        </div>
        <p v-else-if="!notes.length" class="st-table__muted">Belum ada catatan tindak lanjut.</p>
        <ul v-else class="st-list">
          <li v-for="n in notes" :key="n.id" class="st-list__item" data-testid="ews-note">
            <div>
              <p class="st-listrow__title">{{ n.author_name ?? 'Petugas' }}</p>
              <p class="st-listrow__desc">
                {{ n.status === 'done' ? 'Selesai' : 'Terbuka' }} ·
                {{ formatDateTime(n.created_at, watchlistTimezone) }}
              </p>
              <p>{{ n.note }}</p>
            </div>
            <UiButton
              v-if="n.status === 'open' && canFollowUp"
              variant="secondary"
              type="button"
              :disabled="noteWritePending"
              @click="markDone(n)"
              >Tandai selesai</UiButton
            >
          </li>
        </ul>
        <div v-if="canFollowUp && uncertainNote" class="st-ewssec">
          <p class="st-alert st-alert--warning" role="alert">
            Catatan mungkin sudah tersimpan. Periksa riwayat terbaru sebelum mengirim ulang agar
            tidak membuat duplikat.
          </p>
          <UiButton
            v-if="uncertainNote === 'check' && !notesError"
            variant="secondary"
            type="button"
            :disabled="notesLoading || noteWritePending"
            data-testid="check-ews-note-after-unknown"
            @click="retryNotes"
          >
            Periksa riwayat terbaru
          </UiButton>
          <UiButton
            v-else-if="uncertainNote === 'reviewed' && !notesError"
            variant="secondary"
            type="button"
            :disabled="notesLoading || noteWritePending"
            data-testid="allow-ews-note-resend"
            @click="allowNoteResend"
          >
            Sudah diperiksa, izinkan kirim ulang
          </UiButton>
        </div>
        <form
          v-if="canFollowUp"
          style="display: grid; gap: 8px; margin-top: 12px"
          @submit.prevent="addNote"
        >
          <label class="st-field"
            ><span>Catatan tindak lanjut</span>
            <UiTextarea
              v-model="noteText"
              data-testid="ews-note-input"
              maxlength="2000"
              required
              :disabled="noteWritePending"
              rows="3"
            />
          </label>
          <div class="st-detailactions">
            <RouterLink
              v-if="canViewReports && selectedStudentNumber"
              class="st-btnlink"
              :to="{ path: '/app/reports', query: { student_number: selectedStudentNumber } }"
              >Lihat Laporan Siswa</RouterLink
            >
            <UiButton
              type="submit"
              variant="primary"
              data-testid="ews-note-save"
              :disabled="
                noteWritePending ||
                notesLoading ||
                !!notesError ||
                !!uncertainNote ||
                !noteText.trim()
              "
            >
              {{ noteWritePending ? 'Menyimpan…' : 'Tambah tindak lanjut' }}
            </UiButton>
          </div>
        </form>
        <RouterLink
          v-else-if="canViewReports && selectedStudentNumber"
          class="st-link"
          :to="{ path: '/app/reports', query: { student_number: selectedStudentNumber } }"
          >Lihat Laporan Siswa</RouterLink
        >
      </div>
    </UiDrawer>
  </div>
</template>
