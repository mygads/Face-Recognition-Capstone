<script setup lang="ts">
import UiDataTable from '../components/ui/UiDataTable.vue'
import UiRowAction from '../components/ui/UiRowAction.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import UiAvatar from '../components/ui/UiAvatar.vue'
import UiBadge from '../components/ui/UiBadge.vue'
import UiButton from '../components/ui/UiButton.vue'
import UiCard from '../components/ui/UiCard.vue'
import UiDrawer from '../components/ui/UiDrawer.vue'
import UiEmptyState from '../components/ui/UiEmptyState.vue'
import UiField from '../components/ui/UiField.vue'
import UiInput from '../components/ui/UiInput.vue'
import UiModal from '../components/ui/UiModal.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'
import { formatApiError } from '../utils/apiError'
import UiSearchInput from '../components/ui/UiSearchInput.vue'
import UiSelect from '../components/ui/UiSelect.vue'
import { useRoute, useRouter } from 'vue-router'
import { formatDateTime } from '../utils/dateFormat'
import { attendanceStatusLabel } from '../utils/attendanceStatus'
import { useAuthStore } from '../stores/auth'
import {
  ApiError,
  closeAttendanceSession,
  getAttendanceSessionStatus,
  getSessionDashboardSnapshot,
  getSessionOpeningPolicy,
  getSessionRoster,
  listAttendanceSessions,
  listOpenableSchedules,
  markManualAttendance,
  openAttendanceSession,
  type AttendanceSession,
  type ManualMarkRequest,
  type OpenableSchedule,
  type SessionDashboardSnapshot,
  type SessionRosterEntry,
  sessionDashboardWebSocketUrl,
} from '../api/client'

const weekdays = ['Senin', 'Selasa', 'Rabu', 'Kamis', 'Jumat', 'Sabtu', 'Minggu']
const auth = useAuthStore()
const route = useRoute() as unknown as { params: Record<string, unknown> } | undefined
const router = useRouter() as ReturnType<typeof useRouter> | undefined
const isSessionDetailRoute = computed(() => typeof route?.params.sessionId === 'string')
const isTeacher = computed(() => auth.account?.roles.includes('TEACHER') ?? false)
const isLaborant = computed(
  () => !isAdmin.value && (auth.account?.roles ?? []).includes('LABORANT'),
)
const schedules = ref<OpenableSchedule[]>([])
const sessions = ref<AttendanceSession[]>([])
// Capture the current policy when a teacher asks to open a session.
const gracePeriodMinutes = ref<number | null>(null)
const checkingPolicyScheduleId = ref<string | null>(null)
let openingPolicyRequest: AbortController | null = null
const openingScheduleId = ref<string | null>(null)
const closingSessionId = ref<string | null>(null)
const isLoading = ref(false)
const isSessionDetailLoading = ref(false)
const pageError = ref<string | null>(null)
const listRefreshError = ref<string | null>(null)
const hasLoadedList = ref(false)
const canUseSessionList = computed(
  () => hasLoadedList.value && !isLoading.value && !listRefreshError.value,
)
const successMessage = ref<string | null>(null)
const selected = ref<AttendanceSession | null>(null)
const roster = ref<SessionRosterEntry[]>([])
const isRosterLoading = ref(false)
const rosterError = ref<string | null>(null)
const rosterCard = ref<HTMLElement | null>(null)
const editingRosterStudentId = ref<string | null>(null)
const editingRosterEntry = computed(
  () => roster.value.find((entry) => entry.student_id === editingRosterStudentId.value) ?? null,
)
type AttendanceDraft = {
  status: string
  note: string
  saving: boolean
  error: string | null
  noteInvalid: boolean
}
const markDrafts = reactive<Record<string, AttendanceDraft>>({})
const attendanceEditForm = ref<HTMLFormElement | null>(null)
const manualMarkMessage = ref<string | null>(null)
const isAdmin = computed(() => auth.account?.roles.includes('ADMIN') ?? false)
const staffPermissions = computed(() => (auth.account?.permissions ?? []) as string[])
const canReadReports = computed(
  () => isAdmin.value || staffPermissions.value.includes('reports_read'),
)
const canOperateSessions = computed(
  () => isAdmin.value || isTeacher.value || staffPermissions.value.includes('session_operate'),
)
// Izin dibedakan per status sesi (selaras dengan backend state-aware):
// sesi berjalan -> izin tandai manual; sesi closed -> izin koreksi khusus;
// sesi cancelled -> tidak dapat ditulis lewat jalur ini (untuk semua role).
const canManualMarkActive = computed(
  () => isAdmin.value || isTeacher.value || staffPermissions.value.includes('attendance_manual'),
)
const canCorrectClosed = computed(
  () => isAdmin.value || staffPermissions.value.includes('attendance_correct_closed'),
)
// Sesi terpilih yang sudah closed: form manual menjadi koreksi pascasesi
// (alasan wajib, tercatat audit, butuh izin khusus).
const isClosedSelected = computed(() => selected.value?.status === 'closed')
const isCancelledSelected = computed(() => selected.value?.status === 'cancelled')
const attendanceReasonRequired = computed(
  () => isClosedSelected.value || Boolean(editingRosterEntry.value?.record_status),
)
const attendanceReasonLabel = computed(() =>
  isClosedSelected.value
    ? 'Alasan koreksi'
    : attendanceReasonRequired.value
      ? 'Alasan perubahan'
      : 'Alasan atau keterangan',
)
const canManualMark = computed(() => {
  if (isCancelledSelected.value) return false
  if (isClosedSelected.value) return canCorrectClosed.value
  return canManualMarkActive.value
})

function formatError(error: unknown): string {
  return formatApiError(error, 'Permintaan tidak dapat diproses. Coba lagi.')
}

function manualMarkError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === 'attendance_already_recorded') {
      return 'Presensi siswa ini sudah tercatat. Muat ulang daftar.'
    }
    if (error.code === 'session_inactive') {
      if (isCancelledSelected.value)
        return 'Sesi dibatalkan dan tidak dapat dikoreksi. Buat jadwal pengganti bila perlu.'
      return 'Sesi sudah ditutup. Koreksi pascasesi memerlukan izin Koreksi Sesi Tertutup.'
    }
    if (error.code === 'reason_required') {
      return 'Alasan wajib diisi untuk koreksi sesi tertutup.'
    }
    if (error.code === 'student_not_in_session_roster') {
      return 'Siswa tidak termasuk roster sesi ini.'
    }
    if (error.code === 'student_not_found') {
      return 'Siswa tidak ditemukan.'
    }
    return formatError(error)
  }
  return 'Permintaan tidak dapat diproses. Coba lagi.'
}

function weekdayName(day: number): string {
  return weekdays[day] ?? '-'
}

function displayTime(value: string): string {
  return value.slice(0, 5)
}

function sessionTimezoneLabel(timezone: string): string {
  switch (timezone) {
    case 'Asia/Jakarta':
    case 'Asia/Pontianak':
      return 'WIB'
    case 'Asia/Makassar':
    case 'Asia/Ujung_Pandang':
      return 'WITA'
    case 'Asia/Jayapura':
      return 'WIT'
    default:
      return timezone
  }
}

function sessionOpenTime(item: { opened_at: string; timezone_name: string }): string {
  const parsed = new Date(item.opened_at)
  if (Number.isNaN(parsed.getTime())) return displayTime(item.opened_at.slice(11, 16))
  return parsed.toLocaleTimeString('id-ID', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    timeZone: item.timezone_name || 'Asia/Jakarta',
  })
}

function displayDateTime(value: string, timezone: string): string {
  return formatDateTime(value, timezone)
}

function sessionStatusLabel(status: AttendanceSession['status']): string {
  if (status === 'active') return 'Aktif'
  if (status === 'manual_override') return 'Manual di luar batas otomatis'
  if (status === 'cancelled') return 'Dibatalkan'
  return 'Ditutup'
}

function sessionStatusClass(status: AttendanceSession['status']): string {
  if (status === 'active') return 'status-badge--active'
  if (status === 'manual_override') return 'status-badge--warning'
  return 'status-badge--inactive'
}

function displaySessionSubject(subject: string): string {
  return subject.replace(/^(Pertemuan)\s*(\d+)\b/i, '$1 $2')
}

function draftFor(studentId: string): AttendanceDraft {
  let draft = markDrafts[studentId]
  if (!draft) {
    draft = { status: 'present', note: '', saving: false, error: null, noteInvalid: false }
    markDrafts[studentId] = draft
  }
  return draft
}

type RosterStatusFilter = 'all' | 'unmarked' | 'present' | 'late' | 'absent' | 'excused'
const rosterSearch = ref('')
const rosterStatusFilter = ref<RosterStatusFilter>('all')

const rosterStatusFilters: { value: RosterStatusFilter; label: string }[] = [
  { value: 'all', label: 'Semua' },
  { value: 'unmarked', label: attendanceStatusLabel('not_recorded') },
  { value: 'present', label: attendanceStatusLabel('present') },
  { value: 'late', label: attendanceStatusLabel('late') },
  { value: 'absent', label: attendanceStatusLabel('absent') },
  { value: 'excused', label: attendanceStatusLabel('excused') },
]

const rosterStatusCounts = computed<Record<RosterStatusFilter, number>>(() => {
  const counts: Record<RosterStatusFilter, number> = {
    all: roster.value.length,
    unmarked: 0,
    present: 0,
    late: 0,
    absent: 0,
    excused: 0,
  }
  for (const entry of roster.value) {
    const status = effectiveRosterStatus(entry)
    if (status === null || status === undefined) {
      counts.unmarked += 1
    } else {
      counts[status] += 1
    }
  }
  return counts
})

function effectiveRosterStatus(entry: SessionRosterEntry): SessionRosterEntry['record_status'] {
  // Closed sessions treat unrecorded roster members as absent. This is an
  // effective status only; corrections still create an audited record.
  if (selected.value?.status === 'closed' && entry.record_status == null) return 'absent'
  return entry.record_status
}

const filteredRoster = computed(() => {
  const query = rosterSearch.value.trim().toLowerCase()
  return roster.value.filter((entry) => {
    const status = effectiveRosterStatus(entry)
    if (rosterStatusFilter.value === 'unmarked') {
      if (status !== null && status !== undefined) return false
    } else if (rosterStatusFilter.value !== 'all' && status !== rosterStatusFilter.value) {
      return false
    }
    if (!query) return true
    return (
      entry.full_name.toLowerCase().includes(query) ||
      entry.student_number.toLowerCase().includes(query)
    )
  })
})

const activeSessions = computed(() =>
  sessions.value.filter((item) => item.status === 'active' || item.status === 'manual_override'),
)
const historySessions = computed(() =>
  sessions.value.filter((item) => item.status !== 'active' && item.status !== 'manual_override'),
)
type SessionTab = 'ready' | 'active' | 'history'
const currentTab = ref<SessionTab>('ready')
const sessionTabs = computed(() => [
  {
    id: 'ready' as const,
    label: 'Siap dibuka',
    icon: 'event_available',
    count: schedules.value.length,
  },
  {
    id: 'active' as const,
    label: 'Berlangsung',
    icon: 'play_circle',
    count: activeSessions.value.length,
  },
  {
    id: 'history' as const,
    label: 'Riwayat',
    icon: 'history',
    count: historySessions.value.length,
  },
])
function moveTabFocus(event: KeyboardEvent, tab: SessionTab): void {
  const tabs = sessionTabs.value
  const index = tabs.findIndex((item) => item.id === tab)
  let next: number
  switch (event.key) {
    case 'ArrowRight':
      next = (index + 1) % tabs.length
      break
    case 'ArrowLeft':
      next = (index + tabs.length - 1) % tabs.length
      break
    case 'Home':
      next = 0
      break
    case 'End':
      next = tabs.length - 1
      break
    default:
      return
  }
  event.preventDefault()
  currentTab.value = tabs[next].id
  void nextTick(() => document.getElementById('session-tab-' + currentTab.value)?.focus())
}
const closingSession = computed(
  () => sessions.value.find((item) => item.id === confirmCloseId.value) ?? null,
)
let closeRosterGeneration = 0
const closeRoster = ref<SessionRosterEntry[] | null>(null)
const closeRosterLoading = ref(false)
const closeRosterError = ref<string | null>(null)
const closeUnmarked = computed(
  () => closeRoster.value?.filter((entry) => entry.record_status == null).length ?? 0,
)
const closePresent = computed(
  () => closeRoster.value?.filter((entry) => entry.record_status === 'present').length ?? 0,
)
const closeLate = computed(
  () => closeRoster.value?.filter((entry) => entry.record_status === 'late').length ?? 0,
)
const closeAbsent = computed(() => {
  if (!closeRoster.value) return 0
  const alreadyAbsent = closeRoster.value.filter((entry) => entry.record_status === 'absent').length
  return alreadyAbsent + closeUnmarked.value
})
const closeExcused = computed(
  () => closeRoster.value?.filter((entry) => entry.record_status === 'excused').length ?? 0,
)

const liveRoster = ref<
  Record<
    string,
    { present: number; late: number; recorded: number; notPresent: number; total: number }
  >
>({})
const detailLiveState = ref<'idle' | 'connecting' | 'live' | 'polling' | 'reconnecting'>('idle')
const detailLiveLabel = computed(() => {
  if (isClosedSelected.value || isCancelledSelected.value) {
    if (detailLiveState.value === 'live') return 'Pembaruan riwayat aktif'
    if (detailLiveState.value === 'polling') return 'Pembaruan riwayat setiap 5 detik'
    if (detailLiveState.value === 'connecting') return 'Menghubungkan pembaruan riwayat…'
    if (detailLiveState.value === 'reconnecting') return 'Menyambungkan ulang pembaruan riwayat…'
    return 'Pembaruan riwayat tidak aktif'
  }
  if (detailLiveState.value === 'live') return 'Pembaruan langsung aktif'
  if (detailLiveState.value === 'polling') return 'Pembaruan otomatis setiap 5 detik'
  if (detailLiveState.value === 'connecting') return 'Menghubungkan pembaruan…'
  if (detailLiveState.value === 'reconnecting') return 'Menyambungkan ulang…'
  return 'Pembaruan langsung tidak aktif'
})
let detailPollingTimer: ReturnType<typeof setInterval> | null = null
let detailReconnectTimer: ReturnType<typeof setTimeout> | null = null
let detailSocket: WebSocket | null = null
let detailStreamGeneration = 0
let detailReconnectDelayMs = 1000
let detailPollInFlight = false
let detailSnapshotFingerprint = ''
let detailSocketSnapshotVersion = 0

async function refreshLiveRoster(
  items: AttendanceSession[],
  isCurrent: () => boolean,
): Promise<void> {
  const next: typeof liveRoster.value = {}
  await Promise.all(
    items.map(async (item) => {
      try {
        const snapshot = await getSessionDashboardSnapshot(item.id)
        const summary = snapshot.summary
        next[item.id] = {
          present: summary.present,
          late: summary.late,
          recorded: summary.present + summary.late + summary.excused + summary.absent,
          notPresent: summary.not_present,
          total: summary.total_roster,
        }
      } catch {
        /* panel live roster disembunyikan bila gagal dimuat */
      }
    }),
  )
  if (isCurrent()) liveRoster.value = next
}

let listRequest = 0
let detailRequest = 0
let rosterRequest = 0
let detailSelectionVersion = 0

function isSelectedSession(sessionId: string): boolean {
  const routeId = route?.params.sessionId
  return selected.value?.id === sessionId && (typeof routeId !== 'string' || routeId === sessionId)
}

function clearDetailSelection(): void {
  detailSelectionVersion += 1
  detailRequest += 1
  rosterRequest += 1
  stopDetailLiveUpdates()
  selected.value = null
  roster.value = []
  isSessionDetailLoading.value = false
  isRosterLoading.value = false
  rosterError.value = null
  manualMarkMessage.value = null
  editingRosterStudentId.value = null
  for (const id of Object.keys(markDrafts)) delete markDrafts[id]
}

async function reload(): Promise<void> {
  const rawSessionId = route?.params.sessionId
  if (typeof rawSessionId === 'string') {
    await loadSessionDetail(rawSessionId)
    return
  }

  const request = ++listRequest
  const isCurrent = () => request === listRequest && !isSessionDetailRoute.value
  isLoading.value = true
  pageError.value = null
  try {
    const [available, page] = await Promise.all([
      listOpenableSchedules(),
      listAttendanceSessions({ limit: 50, offset: 0 }),
    ])
    if (!isCurrent()) return
    schedules.value = available
    sessions.value = page.items
    if (!hasLoadedList.value && !available.length)
      currentTab.value = activeSessions.value.length
        ? 'active'
        : historySessions.value.length
          ? 'history'
          : 'ready'
    hasLoadedList.value = true
    listRefreshError.value = null
    void refreshLiveRoster(
      page.items.filter((s) => s.status !== 'closed' && s.status !== 'cancelled'),
      isCurrent,
    )
  } catch (error) {
    if (isCurrent()) listRefreshError.value = formatError(error)
  } finally {
    if (isCurrent()) isLoading.value = false
  }
}

function dashboardFingerprint(snapshot: SessionDashboardSnapshot): string {
  return JSON.stringify({
    status: snapshot.session_status,
    summary: snapshot.summary,
    activity: snapshot.recent_activity.map((activity) => [
      activity.id,
      activity.occurred_at,
      activity.attendance_status,
      activity.recognition_outcome,
      activity.decision_reason,
    ]),
  })
}

function applyDashboardSnapshot(snapshot: SessionDashboardSnapshot, sessionId: string): void {
  if (snapshot.session_id !== sessionId || !isSelectedSession(sessionId) || !selected.value) return
  selected.value = {
    ...selected.value,
    status: snapshot.session_status,
    student_count: snapshot.summary.total_roster,
  }
  const fingerprint = dashboardFingerprint(snapshot)
  if (fingerprint !== detailSnapshotFingerprint) {
    detailSnapshotFingerprint = fingerprint
    void loadRoster(sessionId, true)
  }
}

function parseDashboardMessage(
  rawData: unknown,
  sessionId: string,
): SessionDashboardSnapshot | null {
  if (typeof rawData !== 'string') return null
  try {
    const message: unknown = JSON.parse(rawData)
    if (!message || typeof message !== 'object') return null
    const envelope = message as { type?: unknown; data?: unknown }
    if (envelope.type !== 'snapshot' || !envelope.data || typeof envelope.data !== 'object') {
      return null
    }
    const snapshot = envelope.data as SessionDashboardSnapshot
    if (
      snapshot.session_id !== sessionId ||
      !snapshot.summary ||
      !Array.isArray(snapshot.recent_activity)
    ) {
      return null
    }
    return snapshot
  } catch {
    return null
  }
}

function startDetailPolling(sessionId: string, generation: number): void {
  if (detailPollingTimer) return
  const poll = async () => {
    if (generation !== detailStreamGeneration || detailPollInFlight) return
    detailPollInFlight = true
    const socketVersion = detailSocketSnapshotVersion
    try {
      const snapshot = await getSessionDashboardSnapshot(sessionId)
      // A poll already in flight must not undo a snapshot received after
      // the WebSocket connection recovered.
      if (
        generation !== detailStreamGeneration ||
        socketVersion !== detailSocketSnapshotVersion ||
        detailLiveState.value === 'live'
      )
        return
      applyDashboardSnapshot(snapshot, sessionId)
      detailLiveState.value = 'polling'
    } catch {
      if (generation === detailStreamGeneration && !detailSocket) {
        detailLiveState.value = 'reconnecting'
      }
    } finally {
      if (generation === detailStreamGeneration) detailPollInFlight = false
    }
  }
  void poll()
  detailPollingTimer = setInterval(() => void poll(), 5000)
}

function scheduleDetailReconnect(sessionId: string, generation: number): void {
  if (detailReconnectTimer || generation !== detailStreamGeneration) return
  const delay = detailReconnectDelayMs
  detailReconnectDelayMs = Math.min(detailReconnectDelayMs * 2, 15_000)
  detailReconnectTimer = setTimeout(() => {
    detailReconnectTimer = null
    connectDetailSocket(sessionId, generation)
  }, delay)
}

function connectDetailSocket(sessionId: string, generation: number): void {
  if (generation !== detailStreamGeneration || typeof WebSocket === 'undefined') return
  if (!auth.getValidAccessToken()) {
    detailLiveState.value = 'polling'
    startDetailPolling(sessionId, generation)
    scheduleDetailReconnect(sessionId, generation)
    return
  }

  detailLiveState.value = 'connecting'
  let socket: WebSocket
  try {
    socket = new WebSocket(sessionDashboardWebSocketUrl(sessionId))
  } catch {
    detailLiveState.value = 'polling'
    startDetailPolling(sessionId, generation)
    scheduleDetailReconnect(sessionId, generation)
    return
  }
  detailSocket = socket
  socket.onopen = () => {
    if (generation !== detailStreamGeneration || detailSocket !== socket) {
      socket.close()
      return
    }
    const token = auth.getValidAccessToken()
    if (!token) {
      socket.close()
      return
    }
    socket.send(JSON.stringify({ type: 'authenticate', access_token: token }))
  }
  socket.onmessage = (event: MessageEvent) => {
    if (generation !== detailStreamGeneration || detailSocket !== socket) return
    const snapshot = parseDashboardMessage(event.data, sessionId)
    if (!snapshot) return
    detailSocketSnapshotVersion += 1
    applyDashboardSnapshot(snapshot, sessionId)
    detailLiveState.value = 'live'
    detailReconnectDelayMs = 1000
    if (detailPollingTimer) clearInterval(detailPollingTimer)
    detailPollingTimer = null
  }
  socket.onclose = () => {
    if (generation !== detailStreamGeneration || detailSocket !== socket) return
    detailSocket = null
    detailLiveState.value = 'polling'
    startDetailPolling(sessionId, generation)
    scheduleDetailReconnect(sessionId, generation)
  }
  socket.onerror = () => {
    if (generation !== detailStreamGeneration || detailSocket !== socket) return
    detailLiveState.value = 'reconnecting'
    socket.close()
  }
}

function stopDetailLiveUpdates(): void {
  detailStreamGeneration += 1
  if (detailPollingTimer) clearInterval(detailPollingTimer)
  if (detailReconnectTimer) clearTimeout(detailReconnectTimer)
  detailPollingTimer = null
  detailReconnectTimer = null
  detailPollInFlight = false
  detailSnapshotFingerprint = ''
  const socket = detailSocket
  detailSocket = null
  if (socket) {
    socket.onopen = null
    socket.onmessage = null
    socket.onclose = null
    socket.onerror = null
    socket.close()
  }
  detailLiveState.value = 'idle'
}

function startDetailLiveUpdates(sessionId: string): void {
  stopDetailLiveUpdates()
  const generation = detailStreamGeneration
  detailReconnectDelayMs = 1000
  if (typeof WebSocket === 'undefined') {
    detailLiveState.value = 'polling'
    startDetailPolling(sessionId, generation)
    return
  }
  detailLiveState.value = 'connecting'
  startDetailPolling(sessionId, generation)
  connectDetailSocket(sessionId, generation)
}

onMounted(async () => {
  await reload()
})

onBeforeUnmount(() => {
  dismissCloseDialog()
  listRequest += 1
  clearOpenIntent()
  clearDetailSelection()
})

watch(
  () => route?.params.sessionId,
  (rawSessionId) => {
    listRequest += 1
    clearOpenIntent()
    isLoading.value = false
    clearDetailSelection()
    if (typeof rawSessionId === 'string') {
      void loadSessionDetail(rawSessionId)
    } else {
      void reload()
    }
  },
)

function clearOpenIntent(): void {
  const previous = openingPolicyRequest
  openingPolicyRequest = null
  previous?.abort()
  checkingPolicyScheduleId.value = null
  confirmOpenSchedule.value = null
  gracePeriodMinutes.value = null
  openScheduleTrigger = null
}

async function askOpenSession(schedule: OpenableSchedule, event: MouseEvent): Promise<void> {
  if (
    isSessionDetailRoute.value ||
    !canOperateSessions.value ||
    !canUseSessionList.value ||
    openingPolicyRequest ||
    confirmOpenSchedule.value ||
    openingScheduleId.value !== null
  )
    return
  const controller = new AbortController()
  openingPolicyRequest = controller
  const isCurrent = () => openingPolicyRequest === controller && !isSessionDetailRoute.value
  // Disabling the trigger for the policy request can blur it before the dialog mounts.
  openScheduleTrigger =
    event.currentTarget instanceof HTMLButtonElement ? event.currentTarget : null
  checkingPolicyScheduleId.value = schedule.id
  pageError.value = null
  gracePeriodMinutes.value = null
  try {
    const policy = await getSessionOpeningPolicy(controller.signal)
    if (!isCurrent() || !canOperateSessions.value || !canUseSessionList.value) return
    const currentGrace = policy.default_grace_period_minutes
    if (!Number.isInteger(currentGrace) || currentGrace < 0 || currentGrace > 1440) {
      throw new Error('Invalid grace period')
    }
    const currentSchedule = schedules.value.find(({ id }) => id === schedule.id)
    if (!currentSchedule) {
      pageError.value = 'Jadwal ini tidak lagi tersedia untuk dibuka. Periksa daftar jadwal.'
      return
    }
    gracePeriodMinutes.value = currentGrace
    confirmOpenSchedule.value = currentSchedule
  } catch {
    if (isCurrent()) {
      pageError.value = 'Toleransi dari Kebijakan Presensi belum dapat dimuat. Coba buka sesi lagi.'
    }
  } finally {
    if (isCurrent()) {
      openingPolicyRequest = null
      checkingPolicyScheduleId.value = null
      if (!confirmOpenSchedule.value) void restoreOpenScheduleFocus()
    }
  }
}

async function restoreOpenScheduleFocus(): Promise<void> {
  const trigger = openScheduleTrigger
  openScheduleTrigger = null
  await nextTick()
  if (!isSessionDetailRoute.value && trigger?.isConnected && !trigger.disabled) trigger.focus()
}

function cancelOpenSession(): void {
  confirmOpenSchedule.value = null
  gracePeriodMinutes.value = null
  void restoreOpenScheduleFocus()
}

async function confirmOpenSession(): Promise<void> {
  const schedule = confirmOpenSchedule.value
  const grace = gracePeriodMinutes.value
  confirmOpenSchedule.value = null
  gracePeriodMinutes.value = null
  if (!schedule || grace === null || isSessionDetailRoute.value || !canOperateSessions.value) return
  if (!canUseSessionList.value || !schedules.value.some(({ id }) => id === schedule.id)) {
    pageError.value = 'Periksa daftar jadwal terbaru sebelum mencoba membuka sesi lagi.'
    void restoreOpenScheduleFocus()
    return
  }
  openScheduleTrigger = null
  await openSession(schedule, grace)
}

async function openSession(schedule: OpenableSchedule, grace: number): Promise<void> {
  openingScheduleId.value = schedule.id
  pageError.value = null
  successMessage.value = null
  try {
    const created = await openAttendanceSession(schedule.id, grace)
    successMessage.value =
      created.status === 'manual_override'
        ? 'Sesi ' +
          created.subject +
          ' dibuka di luar batas otomatis dengan ' +
          created.student_count +
          ' siswa dalam daftar peserta.'
        : 'Sesi ' +
          created.subject +
          ' dibuka dengan ' +
          created.student_count +
          ' siswa dalam daftar peserta.'
    currentTab.value = 'active'
    await reload()
  } catch (error) {
    if (error instanceof ApiError && error.code === 'session_already_active') {
      // Race with another opener (or the auto-open worker): the schedule left
      // the openable list on the server, so refresh before telling the teacher.
      await reload()
      if (!pageError.value && !listRefreshError.value) {
        pageError.value = 'Sesi untuk jadwal ini sudah dibuka. Daftar dimuat ulang.'
      }
    } else {
      pageError.value = formatError(error)
    }
  } finally {
    openingScheduleId.value = null
  }
}

const confirmOpenSchedule = ref<OpenableSchedule | null>(null)
let openScheduleTrigger: HTMLButtonElement | null = null
const confirmCloseId = ref<string | null>(null)

function dismissCloseDialog(): void {
  closeRosterGeneration += 1
  confirmCloseId.value = null
}

async function askClose(item: AttendanceSession): Promise<void> {
  const generation = ++closeRosterGeneration
  confirmCloseId.value = item.id
  const isCurrent = () => generation === closeRosterGeneration && confirmCloseId.value === item.id
  closeRoster.value = null
  closeRosterError.value = null
  closeRosterLoading.value = true
  try {
    const freshRoster = await getSessionRoster(item.id)
    if (isCurrent()) closeRoster.value = freshRoster
  } catch (error) {
    if (isCurrent()) closeRosterError.value = formatError(error)
  } finally {
    if (isCurrent()) closeRosterLoading.value = false
  }
}

function retryCloseRoster(): void {
  if (closingSession.value) void askClose(closingSession.value)
}

async function closeSession(item: AttendanceSession): Promise<void> {
  closingSessionId.value = item.id
  pageError.value = null
  dismissCloseDialog()
  try {
    await closeAttendanceSession(item.id)
    successMessage.value = 'Sesi ' + item.subject + ' telah ditutup.'
    currentTab.value = 'history'
    await reload()
  } catch (error) {
    pageError.value = formatError(error)
  } finally {
    closingSessionId.value = null
  }
}

async function showStatus(item: AttendanceSession): Promise<void> {
  if (router && route?.params.sessionId !== item.id) {
    await router.push({ name: 'session-detail', params: { sessionId: item.id } })
    return
  }
  await loadSessionDetail(item.id)
}

async function loadSessionDetail(sessionId: string): Promise<void> {
  if (selected.value?.id !== sessionId) clearDetailSelection()
  const request = ++detailRequest
  const isCurrent = () => {
    const routeId = route?.params.sessionId
    return request === detailRequest && (typeof routeId !== 'string' || routeId === sessionId)
  }
  // Invalidate roster reads started before this refresh.
  rosterRequest += 1
  isRosterLoading.value = false
  stopDetailLiveUpdates()
  isSessionDetailLoading.value = true
  pageError.value = null
  manualMarkMessage.value = null
  editingRosterStudentId.value = null
  try {
    const status = await getAttendanceSessionStatus(sessionId)
    if (!isCurrent()) return
    selected.value = status
    await loadRoster(sessionId)
    if (isCurrent() && route?.params.sessionId === sessionId) {
      startDetailLiveUpdates(sessionId)
    }
  } catch (error) {
    if (isCurrent()) pageError.value = formatError(error)
  } finally {
    if (isCurrent()) isSessionDetailLoading.value = false
  }
}

async function returnToSessionList(): Promise<void> {
  if (router) {
    await router.push({ name: 'sessions' })
  } else {
    clearDetailSelection()
  }
}

function openAttendanceEditor(entry: SessionRosterEntry): void {
  if (!canManualMark.value) return
  const draft = draftFor(entry.student_id)
  draft.status = effectiveRosterStatus(entry) ?? 'present'
  draft.note = ''
  draft.error = null
  draft.noteInvalid = false
  manualMarkMessage.value = null
  editingRosterStudentId.value = entry.student_id
}

function closeAttendanceEditor(): void {
  editingRosterStudentId.value = null
}

function updateAttendanceNote(studentId: string, value: string): void {
  const draft = draftFor(studentId)
  draft.note = value
  if (draft.noteInvalid && value.trim() && value.trim().length <= 500) {
    draft.error = null
    draft.noteInvalid = false
  }
}

async function submitEditedAttendance(): Promise<void> {
  if (editingRosterEntry.value) await submitManualMark(editingRosterEntry.value)
}

async function loadRoster(sessionId: string, preserveView = false): Promise<void> {
  if (!isSelectedSession(sessionId)) return
  const request = ++rosterRequest
  const isCurrent = () => request === rosterRequest && isSelectedSession(sessionId)
  isRosterLoading.value = true
  rosterError.value = null
  try {
    const result = await getSessionRoster(sessionId)
    if (!isCurrent()) return
    roster.value = result
    if (!preserveView) {
      rosterSearch.value = ''
      rosterStatusFilter.value = 'all'
    }
  } catch (error) {
    if (!isCurrent()) return
    roster.value = []
    rosterError.value = formatError(error)
  } finally {
    if (isCurrent()) isRosterLoading.value = false
  }
}

async function retryRoster(event: MouseEvent): Promise<void> {
  const sessionId = selected.value?.id
  if (!sessionId || !rosterError.value || isRosterLoading.value) return
  const scope = detailSelectionVersion
  const restoreFocus = document.activeElement === event.currentTarget
  await loadRoster(sessionId, true)
  await nextTick()
  if (
    restoreFocus &&
    scope === detailSelectionVersion &&
    isSelectedSession(sessionId) &&
    document.activeElement === document.body
  ) {
    const selector = rosterError.value
      ? '[data-testid="retry-roster"]'
      : '[data-testid="roster-search"]'
    rosterCard.value?.querySelector<HTMLElement>(selector)?.focus()
  }
}

async function submitManualMark(entry: SessionRosterEntry): Promise<void> {
  const sessionId = selected.value?.id
  if (!sessionId || !isSelectedSession(sessionId)) return
  const scope = detailSelectionVersion
  const isCurrent = () => scope === detailSelectionVersion && isSelectedSession(sessionId)
  const draft = draftFor(entry.student_id)
  if (draft.saving) return
  draft.noteInvalid = false
  const rejectNote = (message: string): void => {
    draft.error = message
    draft.noteInvalid = true
    void nextTick(() => {
      if (isCurrent() && editingRosterStudentId.value === entry.student_id) {
        attendanceEditForm.value
          ?.querySelector<HTMLInputElement>('#attendance-edit-reason')
          ?.focus()
      }
    })
  }
  if (!['present', 'late', 'absent', 'excused'].includes(draft.status)) {
    draft.error = 'Pilih status kehadiran yang valid.'
    return
  }
  const trimmedNote = draft.note.trim()
  if (trimmedNote.length > 500) {
    rejectNote('Catatan maksimal 500 karakter.')
    return
  }
  if (isClosedSelected.value && !trimmedNote) {
    rejectNote('Sesi sudah ditutup: alasan wajib diisi untuk koreksi pascasesi.')
    return
  }
  if (entry.record_status && !trimmedNote) {
    rejectNote('Alasan perubahan wajib diisi saat memperbarui catatan.')
    return
  }
  draft.saving = true
  draft.error = null
  manualMarkMessage.value = null
  try {
    const body: ManualMarkRequest = {
      student_id: entry.student_id,
      status: draft.status as ManualMarkRequest['status'],
      ...(trimmedNote ? { note: trimmedNote } : {}),
    }
    await markManualAttendance(sessionId, body)
    if (!isCurrent()) return
    manualMarkMessage.value =
      'Kehadiran ' +
      entry.full_name +
      (effectiveRosterStatus(entry) ? ' diperbarui langsung.' : ' ditandai manual.')
    if (editingRosterStudentId.value === entry.student_id) closeAttendanceEditor()
    await loadRoster(sessionId, true)
  } catch (error) {
    if (isCurrent()) {
      if (error instanceof ApiError && error.code === 'reason_required') {
        rejectNote(manualMarkError(error))
      } else {
        draft.error = manualMarkError(error)
      }
    }
  } finally {
    draft.saving = false
  }
}
</script>

<template>
  <div class="st-page sessions-view">
    <UiPageHeader
      v-if="!isSessionDetailRoute"
      title="Sesi Presensi"
      description="Buka sesi, pantau kehadiran, dan tinjau sesi yang sudah selesai."
    >
      <template #actions>
        <RouterLink
          v-if="canOperateSessions"
          :to="{ name: 'browser-camera-test' }"
          class="st-btn st-btn--secondary"
          >Uji kamera browser (lokal)</RouterLink
        >
        <UiButton variant="secondary" :disabled="isLoading" @click="reload">Muat ulang</UiButton>
      </template>
    </UiPageHeader>

    <p v-if="pageError" class="st-alert st-alert--error" role="alert">{{ pageError }}</p>
    <p
      v-if="!isSessionDetailRoute && listRefreshError"
      class="st-alert st-alert--warning"
      role="alert"
      data-testid="sessions-list-stale"
    >
      Daftar sesi dan jadwal belum dapat dimuat.
      <span v-if="hasLoadedList">Data sebelumnya mungkin sudah berubah.</span>
      Pilih Muat ulang untuk memperbarui daftar. {{ listRefreshError }}
    </p>
    <p v-if="successMessage" class="st-alert st-alert--success" role="status">
      {{ successMessage }}
    </p>

    <p v-if="isSessionDetailRoute && isSessionDetailLoading" class="st-table__muted" role="status">
      Memuat detail sesi…
    </p>
    <UiButton
      v-if="isSessionDetailRoute && !selected"
      variant="text"
      size="sm"
      type="button"
      @click="returnToSessionList"
    >
      ← Kembali ke daftar sesi
    </UiButton>

    <div
      v-if="!isSessionDetailRoute && isTeacher"
      class="st-card"
      data-testid="teacher-opening-preference"
    >
      <h2 class="st-card__title">Mode pembukaan sesi saya</h2>
      <p class="st-table__muted">
        Pilihan mode (“Saya membuka sesi sendiri” / “Sesi saya dibuka otomatis sesuai jadwal”)
        dikelola di <RouterLink to="/app/profile">Profil &amp; Preferensi</RouterLink>.
      </p>
    </div>

    <div
      v-if="!isSessionDetailRoute"
      class="sessions-view__tabs"
      role="tablist"
      aria-label="Kategori sesi presensi"
    >
      <button
        v-for="tab in sessionTabs"
        :id="'session-tab-' + tab.id"
        :key="tab.id"
        type="button"
        role="tab"
        :aria-selected="currentTab === tab.id"
        :aria-controls="'session-panel-' + tab.id"
        :tabindex="currentTab === tab.id ? 0 : -1"
        class="sessions-view__tab"
        :class="{ 'is-active': currentTab === tab.id }"
        :data-testid="'session-tab-' + tab.id"
        @click="currentTab = tab.id"
        @keydown="moveTabFocus($event, tab.id)"
      >
        <span class="st-material-icon" aria-hidden="true">{{ tab.icon }}</span>
        <span>{{ tab.label }}</span>
        <span class="sessions-view__tab-count">{{ hasLoadedList ? tab.count : '-' }}</span>
      </button>
    </div>
    <!-- Siap dibuka hari ini -->
    <section
      v-if="!isSessionDetailRoute"
      v-show="currentTab === 'ready'"
      id="session-panel-ready"
      role="tabpanel"
      aria-labelledby="session-tab-ready"
      class="sessions-view__section"
    >
      <div class="st-sectionrow">
        <h2 id="openable-title" class="st-section">Jadwal siap dibuka</h2>
        <p class="st-table__muted">
          Batas tepat waktu mengikuti Kebijakan Presensi<span v-if="isAdmin">
            · <RouterLink to="/app/attendance-policy">Atur</RouterLink></span
          >
        </p>
      </div>
      <div v-if="schedules.length" class="sessions-view__openable-list">
        <article v-for="schedule in schedules" :key="schedule.id" class="st-card st-schedule">
          <div class="st-schedule__time">
            <strong>{{ displayTime(schedule.start_time) }}</strong>
            <small>sampai</small>
            <strong
              >{{ displayTime(schedule.end_time) }}
              {{ sessionTimezoneLabel(schedule.timezone_name) }}</strong
            >
          </div>
          <div class="st-schedule__main">
            <div class="st-schedule__tags">
              <UiBadge tone="info">{{ weekdayName(schedule.weekday) }}</UiBadge>
              <UiBadge tone="neutral">Menunggu Pembukaan</UiBadge>
            </div>
            <h3 class="st-card__title">{{ displaySessionSubject(schedule.subject) }}</h3>
            <p class="st-table__muted">
              {{ schedule.class_name }} · {{ schedule.laboratory_name }} ·
              {{ schedule.teacher_name }}
            </p>
            <p v-if="canOperateSessions">
              <UiButton
                variant="primary"
                :data-testid="'open-session-' + schedule.id"
                :disabled="
                  !canUseSessionList ||
                  openingScheduleId !== null ||
                  checkingPolicyScheduleId !== null
                "
                @click="askOpenSession(schedule, $event)"
              >
                <span class="st-material-icon" aria-hidden="true">door_open</span
                >{{
                  openingScheduleId === schedule.id
                    ? 'Membuka…'
                    : checkingPolicyScheduleId === schedule.id
                      ? 'Memuat kebijakan…'
                      : 'Buka Sesi Presensi'
                }}
              </UiButton>
            </p>
            <p v-else class="st-table__muted">
              Membutuhkan izin Operasikan Sesi untuk membuka pertemuan ini.
            </p>
            <p class="st-table__muted">
              Setelah sesi dibuka, siswa bisa melakukan presensi lewat pemindaian wajah.
            </p>
          </div>
        </article>
      </div>
      <p v-else-if="canUseSessionList" class="st-table__muted" data-testid="no-openable-schedules">
        Belum ada jadwal yang siap dibuka hari ini.
      </p>
    </section>

    <!-- Sedang berlangsung -->
    <section
      v-if="!isSessionDetailRoute"
      v-show="currentTab === 'active'"
      id="session-panel-active"
      role="tabpanel"
      aria-labelledby="session-tab-active"
      class="sessions-view__section"
    >
      <div class="st-sectionrow">
        <h2 id="active-title" class="st-section">Sesi berlangsung</h2>
        <p class="sessions-view__refresh-note" data-testid="sessions-auto-refresh">
          <span class="st-material-icon" aria-hidden="true">visibility</span>
          Buka detail sesi untuk pemantauan langsung
        </p>
      </div>
      <div v-if="activeSessions.length" class="sessions-view__active-list">
        <article v-for="item in activeSessions" :key="item.id" class="st-card st-session-live">
          <div class="st-session-live__main">
            <div class="st-schedule__tags">
              <UiBadge tone="present">Sesi Aktif</UiBadge>
              <UiBadge tone="neutral"
                >Mulai {{ sessionOpenTime(item) }}
                {{ sessionTimezoneLabel(item.timezone_name) }}</UiBadge
              >
              <span
                v-if="item.status === 'manual_override'"
                class="status-badge status-badge--warning"
                data-testid="session-status-override"
                >{{ sessionStatusLabel(item.status) }}</span
              >
            </div>
            <h3 class="st-card__title">{{ displaySessionSubject(item.subject) }}</h3>
            <div class="st-session-live__meta">
              <p>
                <small>Guru pengampu</small>
                <strong>{{ item.teacher_name }}</strong>
              </p>
              <p>
                <small>Dibuka</small>
                <strong>{{ displayDateTime(item.opened_at, item.timezone_name) }}</strong>
              </p>
              <p>
                <small>Mode</small>
                <strong>{{ item.opened_automatically ? 'Otomatis' : 'Manual' }}</strong>
              </p>
            </div>
            <div class="st-session-live__tiles">
              <div class="st-session-live__tile">
                <span class="st-material-icon" aria-hidden="true">groups</span>
                <span>
                  <small>Kelas</small>
                  <strong>{{ item.class_name }}</strong>
                  <small>{{ item.student_count }} peserta</small>
                </span>
              </div>
              <div class="st-session-live__tile">
                <span class="st-material-icon" aria-hidden="true">science</span>
                <span>
                  <small>Laboratorium</small>
                  <strong>{{ item.laboratory_name }}</strong>
                </span>
              </div>
              <div class="st-session-live__tile">
                <span class="st-material-icon" aria-hidden="true">videocam</span>
                <span>
                  <small>Pemindai</small>
                  <strong>Kamera laboratorium</strong>
                </span>
              </div>
            </div>
          </div>
          <aside
            v-if="liveRoster[item.id]"
            class="st-session-live__roster"
            aria-label="Roster langsung"
          >
            <p class="st-session-live__roster-head">
              <span><strong>Presensi tercatat</strong><small>Ringkasan kehadiran sesi</small></span>
              <strong>{{ liveRoster[item.id].recorded }} / {{ liveRoster[item.id].total }}</strong>
            </p>
            <div
              class="st-session-live__bar"
              role="presentation"
              :style="{
                '--done-pct':
                  Math.round(
                    (liveRoster[item.id].recorded / Math.max(1, liveRoster[item.id].total)) * 100,
                  ) + '%',
              }"
            />
            <div class="st-session-live__counts">
              <span
                ><strong>{{ liveRoster[item.id].present }}</strong
                ><small>Hadir</small></span
              >
              <span
                ><strong>{{ liveRoster[item.id].late }}</strong
                ><small>Terlambat</small></span
              >
              <span
                ><strong>{{ liveRoster[item.id].notPresent }}</strong
                ><small>Belum tercatat</small></span
              >
            </div>
            <UiButton
              variant="primary"
              :data-testid="'show-status-' + item.id"
              class="st-session-live__cta"
              @click="showStatus(item)"
              ><span class="st-material-icon" aria-hidden="true">visibility</span>Lihat detail
              sesi</UiButton
            >
            <UiButton
              v-if="canOperateSessions"
              variant="danger-soft"
              :data-testid="'close-session-' + item.id"
              :disabled="closingSessionId !== null"
              @click="askClose(item)"
              >Tutup sesi</UiButton
            >
          </aside>
          <div v-else class="st-schedule__actions">
            <p class="st-table__muted" role="status">Ringkasan kehadiran belum tersedia.</p>
            <UiButton
              variant="primary"
              :data-testid="'show-status-' + item.id"
              @click="showStatus(item)"
              >Pantau Sesi &amp; Roster</UiButton
            >
            <UiButton
              v-if="canOperateSessions"
              variant="danger-soft"
              :data-testid="'close-session-' + item.id"
              :disabled="closingSessionId !== null"
              @click="askClose(item)"
              >Tutup sesi</UiButton
            >
          </div>
        </article>
      </div>
      <p v-else-if="canUseSessionList" class="st-table__muted">
        Tidak ada sesi yang sedang berlangsung.
      </p>
    </section>

    <!-- Riwayat -->
    <section
      v-if="!isSessionDetailRoute"
      v-show="currentTab === 'history'"
      id="session-panel-history"
      role="tabpanel"
      aria-labelledby="session-tab-history"
      class="sessions-view__section"
    >
      <div class="st-sectionrow">
        <h2 id="history-title" class="st-section">Riwayat Sesi Terakhir</h2>
        <RouterLink v-if="canReadReports" class="st-link" to="/app/reports"
          >Lihat Semua Laporan →</RouterLink
        >
      </div>
      <div class="st-card">
        <UiDataTable caption="Riwayat sesi presensi" :busy="isLoading">
          <thead>
            <tr>
              <th scope="col">Tanggal &amp; Waktu</th>
              <th scope="col">Judul Praktikum</th>
              <th scope="col">Laboratorium</th>
              <th scope="col">Peserta dan toleransi</th>
              <th scope="col">Status Sesi</th>
              <th scope="col" class="st-table__actions">Aksi</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="isLoading">
              <td colspan="6" class="st-table__empty"><UiEmptyState title="Memuat sesi…" /></td>
            </tr>
            <tr v-else-if="!historySessions.length">
              <td colspan="6" class="st-table__empty">
                <UiEmptyState
                  :title="
                    listRefreshError ? 'Riwayat sesi belum dapat dimuat' : 'Belum ada riwayat sesi'
                  "
                  :description="
                    listRefreshError
                      ? 'Coba muat ulang halaman.'
                      : 'Sesi yang selesai akan muncul di sini.'
                  "
                />
              </td>
            </tr>
            <tr v-for="item in historySessions" v-else :key="item.id">
              <td>{{ displayDateTime(item.opened_at, item.timezone_name) }}</td>
              <td>
                <strong>{{ displaySessionSubject(item.subject) }}</strong
                ><br />
                <span class="st-table__muted">{{ item.class_name }}</span>
              </td>
              <td>{{ item.laboratory_name }}</td>
              <td>
                {{ item.student_count }} siswa · toleransi {{ item.grace_period_minutes }} menit
              </td>
              <td>
                <span
                  class="status-badge"
                  :class="sessionStatusClass(item.status)"
                  :data-testid="
                    item.status === 'manual_override' ? 'session-status-override' : undefined
                  "
                  >{{ sessionStatusLabel(item.status) }}</span
                >
              </td>
              <td class="st-table__actions">
                <UiRowAction
                  :data-testid="'show-status-' + item.id"
                  title="Lihat rekap sesi"
                  icon="view"
                  @click="showStatus(item)"
                >
                  Lihat Rekap →
                </UiRowAction>
              </td>
            </tr>
          </tbody>
        </UiDataTable>
      </div>
    </section>

    <!-- Detail sesi -->
    <section v-if="selected" class="sessions-view__detail" aria-labelledby="session-detail-title">
      <UiButton variant="text" size="sm" @click="returnToSessionList"
        >← Kembali ke daftar sesi</UiButton
      >
      <div
        v-if="!canOperateSessions"
        class="st-monitorbanner"
        role="note"
        data-testid="session-monitor-banner"
      >
        <span class="st-monitorbanner__icon" aria-hidden="true"
          ><span class="st-material-icon">visibility</span></span
        >
        <p>
          <strong v-if="isClosedSelected">Riwayat Sesi Tertutup</strong>
          <strong v-else-if="isCancelledSelected">Riwayat Sesi Dibatalkan</strong>
          <strong v-else>Mode Pantau Sesi Aktif</strong>
          <UiBadge tone="info">Izin terbatas</UiBadge><br />
          <template v-if="isClosedSelected">
            Sesi di {{ selected.laboratory_name }} sudah ditutup. Data kehadiran ditampilkan sebagai
            riwayat; perubahan yang sah dapat muncul saat data diperbarui.
            <template v-if="canManualMark">
              Anda dapat mengoreksi kehadiran dengan menyertakan alasan.
            </template>
            <template v-else>
              Izin Koreksi Sesi Tertutup diperlukan untuk mengubah kehadiran.
            </template>
          </template>
          <template v-else-if="isCancelledSelected">
            Sesi di {{ selected.laboratory_name }} dibatalkan. Data yang tercatat ditampilkan
            sebagai riwayat dan tidak dapat diubah.
          </template>
          <template v-else>
            Anda dapat memantau kehadiran sesi di {{ selected.laboratory_name }}, tetapi tidak dapat
            membuka atau menutup sesi.
            <template v-if="canManualMark">
              Anda juga dapat mencatat atau mengubah kehadiran.
            </template>
            <template v-else>
              Untuk mencatat atau mengubah kehadiran, diperlukan izin yang sesuai.
            </template>
          </template>
        </p>
        <span class="st-monitorbanner__chip">
          <span class="st-material-icon" aria-hidden="true">lock</span>
          {{
            isClosedSelected && canManualMark
              ? 'Akses koreksi terbatas'
              : isClosedSelected || isCancelledSelected
                ? 'Akses baca riwayat'
                : canManualMark
                  ? 'Akses pantau dan catat'
                  : isLaborant
                    ? 'Akses pantau saja'
                    : 'Akses baca saja'
          }}
        </span>
      </div>
      <UiPageHeader
        :title="`Detail Sesi: ${displaySessionSubject(selected.subject)}`"
        :description="`${selected.laboratory_name} · ${selected.class_name} · Pengampu ${selected.teacher_name}`"
      >
        <template #actions>
          <div class="sessions-view__detail-actions">
            <RouterLink
              v-if="
                selected.browser_capture_available &&
                canOperateSessions &&
                ['active', 'manual_override'].includes(selected.status)
              "
              :to="{ name: 'browser-capture', params: { sessionId: selected.id } }"
              class="st-btn st-btn--primary"
              >Presensi kamera browser</RouterLink
            >
            <span
              class="sessions-view__live-status"
              :data-state="detailLiveState"
              role="status"
              aria-live="polite"
              data-testid="session-live-status"
            >
              <span class="sessions-view__live-dot" aria-hidden="true" />
              {{ detailLiveLabel }}
            </span>
            <UiButton variant="secondary" type="button" @click="loadSessionDetail(selected.id)">
              <span class="st-material-icon" aria-hidden="true">refresh</span>
              Muat ulang
            </UiButton>
          </div>
        </template>
      </UiPageHeader>
      <div class="st-grid3 sessions-view__summary-grid">
        <UiCard title="Jumlah siswa" subtitle="Siswa di roster sesi">
          <p class="st-kpi">{{ selected.student_count }}</p>
        </UiCard>
        <UiCard
          title="Terdata"
          :subtitle="`${rosterStatusCounts.present + rosterStatusCounts.late} dari ${roster.length}`"
        >
          <p class="st-kpi">
            {{ rosterStatusCounts.present + rosterStatusCounts.late
            }}<small> / {{ roster.length }}</small>
          </p>
        </UiCard>
        <UiCard title="Belum tercatat" subtitle="Akan ditetapkan saat sesi ditutup">
          <p class="st-kpi">{{ rosterStatusCounts.unmarked }}</p>
        </UiCard>
      </div>

      <div ref="rosterCard" class="st-card sessions-view__roster-card">
        <h3 class="st-card__title">Roster sesi</h3>
        <form
          class="st-toolbar st-data-toolbar sessions-view__roster-toolbar"
          role="search"
          @submit.prevent
        >
          <UiSearchInput
            v-model="rosterSearch"
            placeholder="Nama atau NIS…"
            aria-label="Cari siswa"
            data-testid="roster-search"
            :disabled="isRosterLoading"
          />
          <div class="st-scope" role="group" aria-label="Filter status roster">
            <button
              v-for="option in rosterStatusFilters"
              :key="option.value"
              type="button"
              :class="{ 'st-scope--active': rosterStatusFilter === option.value }"
              :data-testid="'roster-filter-' + option.value"
              :aria-pressed="rosterStatusFilter === option.value"
              @click="rosterStatusFilter = option.value"
            >
              {{ option.label }} ({{ rosterStatusCounts[option.value] }})
            </button>
          </div>
        </form>
        <p v-if="isRosterLoading" class="st-table__muted">Memuat roster…</p>
        <div v-else-if="rosterError">
          <p class="st-alert st-alert--error" role="alert">
            Roster belum dapat diperbarui. {{ rosterError }}
          </p>
          <UiButton
            variant="secondary"
            type="button"
            data-testid="retry-roster"
            @click="retryRoster"
          >
            Muat ulang roster
          </UiButton>
        </div>
        <p v-else-if="roster.length === 0" class="st-table__muted">
          Belum ada siswa di roster sesi ini. Pastikan sesi yang dipilih sudah benar.
        </p>
        <p v-else-if="filteredRoster.length === 0" class="st-table__muted">
          Tidak ada siswa yang cocok dengan pencarian atau filter.
        </p>
        <UiDataTable
          v-else
          caption="Daftar presensi sesi"
          table-test-id="roster-table"
          :mobile-scroll-hint="
            canManualMark
              ? 'Geser tabel ke samping untuk melihat catatan, status, dan aksi.'
              : 'Geser tabel ke samping untuk melihat catatan dan status.'
          "
        >
          <thead>
            <tr>
              <th scope="col" class="st-table__numeric">No.</th>
              <th scope="col">Nama Siswa</th>
              <th scope="col">Waktu Presensi</th>
              <th scope="col">Catatan</th>
              <th scope="col">Status</th>
              <th v-if="canManualMark" scope="col" class="st-table__actions">Aksi</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="(entry, idx) in filteredRoster"
              :key="entry.student_id"
              data-testid="roster-row"
            >
              <td>{{ idx + 1 }}</td>
              <td>
                <span class="st-identity">
                  <UiAvatar :name="entry.full_name" />
                  <span
                    ><strong>{{ entry.full_name }}</strong
                    ><br /><span class="st-table__muted">{{ entry.student_number }}</span></span
                  >
                </span>
              </td>
              <td>
                <template v-if="entry.occurred_at || entry.recorded_at">
                  <div data-testid="roster-arrival">
                    Datang:
                    {{
                      entry.occurred_at
                        ? displayDateTime(
                            entry.occurred_at,
                            selected?.timezone_name ?? 'Asia/Jakarta',
                          )
                        : '-'
                    }}
                    <span v-if="entry.minutes_late != null">
                      · telat {{ entry.minutes_late }} mnt</span
                    >
                  </div>
                  <div
                    v-if="entry.recorded_at"
                    class="st-table__muted"
                    data-testid="roster-recorded"
                  >
                    Tercatat:
                    {{
                      displayDateTime(entry.recorded_at, selected?.timezone_name ?? 'Asia/Jakarta')
                    }}
                  </div>
                </template>
                <span v-else class="st-table__muted">-</span>
              </td>
              <td class="st-table__muted">{{ entry.record_note ?? '-' }}</td>
              <td>
                <UiBadge
                  :tone="
                    effectiveRosterStatus(entry) === 'present'
                      ? 'present'
                      : effectiveRosterStatus(entry) === 'late'
                        ? 'late'
                        : effectiveRosterStatus(entry) === 'excused'
                          ? 'info'
                          : effectiveRosterStatus(entry) === 'absent'
                            ? 'absent'
                            : 'neutral'
                  "
                >
                  {{ attendanceStatusLabel(effectiveRosterStatus(entry)) }}
                </UiBadge>
              </td>
              <td v-if="canManualMark" class="st-table__actions">
                <UiRowAction
                  :data-testid="'edit-attendance-' + entry.student_id"
                  :aria-label="'Edit kehadiran ' + entry.full_name"
                  title="Edit kehadiran"
                  icon="edit"
                  @click="openAttendanceEditor(entry)"
                >
                  Edit
                </UiRowAction>
              </td>
            </tr>
          </tbody>
        </UiDataTable>
      </div>

      <p v-if="manualMarkMessage" class="st-alert st-alert--success" role="status">
        {{ manualMarkMessage }}
      </p>
      <p v-if="!canManualMark && isCancelledSelected" class="st-alert" role="note">
        Sesi dibatalkan dan tidak dapat dikoreksi. Buat jadwal pengganti bila praktikum tetap
        dilaksanakan.
      </p>
      <p v-else-if="!canManualMark && isClosedSelected" class="st-table__muted">
        Sesi sudah ditutup: koreksi pascasesi membutuhkan izin Koreksi Sesi Tertutup.
      </p>
      <p v-else-if="!canManualMark" class="st-table__muted">
        Tandai atau ubah kehadiran membutuhkan izin yang sesuai.
      </p>
    </section>

    <UiDrawer
      v-if="editingRosterEntry && canManualMark"
      data-testid="attendance-edit-drawer"
      :title="
        effectiveRosterStatus(editingRosterEntry) ? 'Ubah kehadiran' : 'Tandai kehadiran manual'
      "
      :subtitle="`${editingRosterEntry.full_name} · ${editingRosterEntry.student_number}`"
      @close="closeAttendanceEditor"
    >
      <form
        id="attendance-edit-form"
        ref="attendanceEditForm"
        class="attendance-edit-form"
        novalidate
        @submit.prevent="submitEditedAttendance"
      >
        <p class="attendance-edit-form__summary">
          Status saat ini:
          <strong>{{ attendanceStatusLabel(effectiveRosterStatus(editingRosterEntry)) }}</strong>
        </p>
        <p v-if="isClosedSelected" class="st-alert" role="note">
          Sesi sudah ditutup. Perubahan adalah koreksi pascasesi dan alasan wajib diisi serta
          dicatat pada audit.
        </p>
        <p v-else-if="effectiveRosterStatus(editingRosterEntry)" class="st-table__muted">
          Perubahan status memerlukan alasan dan akan dicatat pada audit.
        </p>
        <p v-else class="st-table__muted">
          Pilih status akhir untuk siswa roster yang belum memiliki catatan presensi.
        </p>
        <UiField label="Status kehadiran" required>
          <UiSelect
            v-model="draftFor(editingRosterEntry.student_id).status"
            :disabled="draftFor(editingRosterEntry.student_id).saving"
            aria-label="Status kehadiran"
          >
            <option value="present">{{ attendanceStatusLabel('present') }}</option>
            <option value="late">{{ attendanceStatusLabel('late') }}</option>
            <option value="absent">{{ attendanceStatusLabel('absent') }}</option>
            <option value="excused">{{ attendanceStatusLabel('excused') }}</option>
          </UiSelect>
        </UiField>
        <UiField :label="attendanceReasonLabel" :required="attendanceReasonRequired">
          <UiInput
            id="attendance-edit-reason"
            :model-value="draftFor(editingRosterEntry.student_id).note"
            type="text"
            maxlength="500"
            :required="attendanceReasonRequired"
            :placeholder="
              isClosedSelected
                ? 'Tuliskan alasan koreksi sesi tertutup'
                : attendanceReasonRequired
                  ? 'Tuliskan alasan perubahan'
                  : 'Opsional untuk sesi aktif'
            "
            :disabled="draftFor(editingRosterEntry.student_id).saving"
            :invalid="draftFor(editingRosterEntry.student_id).noteInvalid"
            :aria-label="attendanceReasonLabel"
            :aria-describedby="
              draftFor(editingRosterEntry.student_id).noteInvalid
                ? 'attendance-edit-reason-error'
                : undefined
            "
            @update:model-value="updateAttendanceNote(editingRosterEntry.student_id, $event)"
          />
        </UiField>
        <p
          v-if="draftFor(editingRosterEntry.student_id).error"
          id="attendance-edit-reason-error"
          class="st-alert st-alert--error"
          role="alert"
        >
          {{ draftFor(editingRosterEntry.student_id).error }}
        </p>
        <p v-if="manualMarkMessage" class="st-alert st-alert--success" role="status">
          {{ manualMarkMessage }}
        </p>
      </form>
      <template #footer>
        <UiButton variant="secondary" type="button" @click="closeAttendanceEditor">
          Batal
        </UiButton>
        <UiButton
          variant="primary"
          type="button"
          :aria-disabled="draftFor(editingRosterEntry.student_id).saving || undefined"
          :aria-busy="draftFor(editingRosterEntry.student_id).saving || undefined"
          :class="{ 'st-btn--disabled': draftFor(editingRosterEntry.student_id).saving }"
          data-testid="submit-attendance-edit"
          @click="submitEditedAttendance"
        >
          {{
            draftFor(editingRosterEntry.student_id).saving
              ? 'Menyimpan…'
              : effectiveRosterStatus(editingRosterEntry)
                ? 'Simpan perubahan'
                : 'Tandai kehadiran'
          }}
        </UiButton>
      </template>
    </UiDrawer>

    <!-- Modal tutup sesi (B03-05) -->
    <UiModal v-if="confirmOpenSchedule" title="Buka sesi presensi?" @close="cancelOpenSession">
      <p class="st-table__muted">
        Periksa kembali detail pertemuan. Daftar peserta disalin dari kelas saat sesi dibuka.
      </p>
      <p v-if="listRefreshError" class="st-alert st-alert--warning" role="status">
        Daftar belum terverifikasi. Batalkan dialog ini, lalu pilih Muat ulang.
      </p>
      <dl class="st-def">
        <div>
          <dt>Mata pelajaran</dt>
          <dd>{{ confirmOpenSchedule.subject }}</dd>
        </div>
        <div>
          <dt>Kelas</dt>
          <dd>{{ confirmOpenSchedule.class_name }}</dd>
        </div>
        <div>
          <dt>Laboratorium</dt>
          <dd>{{ confirmOpenSchedule.laboratory_name }}</dd>
        </div>
        <div>
          <dt>Pengampu</dt>
          <dd>{{ confirmOpenSchedule.teacher_name }}</dd>
        </div>
        <div>
          <dt>Waktu</dt>
          <dd>
            {{ weekdayName(confirmOpenSchedule.weekday) }} ·
            {{ displayTime(confirmOpenSchedule.start_time) }}-{{
              displayTime(confirmOpenSchedule.end_time)
            }}
            {{ sessionTimezoneLabel(confirmOpenSchedule.timezone_name) }} · toleransi
            {{ gracePeriodMinutes }} menit
          </dd>
        </div>
      </dl>
      <template #footer>
        <UiButton variant="secondary" @click="cancelOpenSession">Batal</UiButton>
        <UiButton
          variant="primary"
          data-testid="confirm-open-session"
          :disabled="!canUseSessionList || openingScheduleId !== null"
          @click="confirmOpenSession"
        >
          {{ openingScheduleId ? 'Membuka…' : 'Konfirmasi & Buka Sesi' }}
        </UiButton>
      </template>
    </UiModal>
    <UiModal
      v-if="confirmCloseId && closingSession"
      title="Tutup Sesi Presensi?"
      :subtitle="`Sesi Praktikum ${closingSession.class_name}`"
      @close="dismissCloseDialog"
    >
      <p>
        Penutupan menghentikan pemindaian wajah untuk sesi ini. Sistem tidak akan membuka sesi ini
        kembali secara otomatis.
      </p>
      <p v-if="closeRosterLoading" class="st-table__muted" role="status" aria-live="polite">
        Memuat daftar peserta untuk menghitung rekap akhir…
      </p>
      <div v-else-if="closeRosterError" class="st-alert st-alert--error" role="alert">
        <p>{{ closeRosterError }}</p>
        <UiButton variant="secondary" data-testid="retry-close-roster" @click="retryCloseRoster">
          Muat ulang daftar peserta
        </UiButton>
      </div>
      <template v-else-if="closeRoster">
        <div class="st-alert st-alert--error" role="alert">
          {{ closeUnmarked }} siswa yang belum tercatat akan berstatus Alpha dalam rekap.
        </div>
        <h3 class="st-section">Perkiraan rekap akhir · {{ closeRoster.length }} siswa</h3>
        <div class="st-grid3">
          <UiCard title="Hadir"
            ><p class="st-kpi">{{ closePresent }}<small> Siswa</small></p></UiCard
          >
          <UiCard title="Terlambat"
            ><p class="st-kpi">{{ closeLate }}<small> Siswa</small></p></UiCard
          >
          <UiCard :title="attendanceStatusLabel('absent')"
            ><p class="st-kpi">{{ closeAbsent }}<small> Siswa</small></p></UiCard
          >
          <UiCard title="Izin"
            ><p class="st-kpi">{{ closeExcused }}<small> Siswa</small></p></UiCard
          >
        </div>
      </template>
      <p class="st-table__muted">
        Setelah sesi ditutup, petugas dengan izin Koreksi Sesi Tertutup dapat langsung memperbaiki
        status kehadiran. Alasan wajib diisi dan disimpan dalam riwayat audit. Tidak perlu
        persetujuan admin.
      </p>
      <template #footer>
        <UiButton variant="secondary" @click="dismissCloseDialog">Batal</UiButton>
        <UiButton
          variant="danger"
          data-testid="confirm-close-session"
          :disabled="closingSessionId !== null || closeRosterLoading || !closeRoster"
          @click="closeSession(closingSession)"
        >
          {{ closingSessionId ? 'Menutup…' : 'Tutup Sesi Presensi' }}
        </UiButton>
      </template>
    </UiModal>
  </div>
</template>

<style scoped>
.sessions-view__tabs {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
  padding: 5px;
  border: 1px solid var(--border-color-light, #e1e5ea);
  border-radius: 12px;
  background: var(--bg-surface-secondary, #f6f8fa);
}
.sessions-view__tab {
  display: flex;
  align-items: center;
  justify-content: center;
  min-width: 0;
  min-height: 48px;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--st-text-muted, #536274);
  font: inherit;
  font-size: 0.88rem;
  font-weight: 600;
  cursor: pointer;
}
.sessions-view__tab:hover {
  background: #e9eef3;
}
.sessions-view__tab.is-active {
  background: #fff;
  color: var(--st-primary, #174b75);
  border-color: var(--border-color-light, #e1e5ea);
  box-shadow: 0 1px 3px rgb(15 23 42 / 7%);
}
.sessions-view__tab:focus-visible {
  outline: 2px solid var(--st-primary, #174b75);
  outline-offset: 2px;
}
.sessions-view__tab .st-material-icon {
  font-size: 1.1rem;
}
.sessions-view__tab-count {
  border-radius: 99px;
  min-width: 23px;
  padding: 2px 6px;
  text-align: center;
  font-size: 0.72rem;
  background: #e3e9ef;
}
.sessions-view__tab.is-active .sessions-view__tab-count {
  background: #e5edf8;
  color: #164a78;
}
@media (max-width: 600px) {
  .sessions-view__tab {
    flex-wrap: wrap;
    gap: 4px;
    padding: 8px 4px;
    font-size: 0.75rem;
  }
  .sessions-view__tab .st-material-icon {
    display: none;
  }
}
.sessions-view {
  gap: 24px;
  min-inline-size: 0;
}

.sessions-view__section,
.sessions-view__detail {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
  min-inline-size: 0;
}

.sessions-view__section > *,
.sessions-view__detail > *,
.sessions-view__roster-card > * {
  min-inline-size: 0;
}

.sessions-view__section .st-sectionrow {
  align-items: center;
  gap: 8px 16px;
}

.sessions-view__section .st-sectionrow .st-section,
.sessions-view__section .st-sectionrow p {
  margin: 0;
}

.sessions-view__section .st-sectionrow .st-section {
  font-size: 1rem;
}

.sessions-view__refresh-note {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--st-text-muted);
  font-size: 0.8125rem;
}

.sessions-view__refresh-note .st-material-icon {
  font-size: 1.125rem;
  color: var(--st-primary-container);
}

.sessions-view__active-list {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
}

.sessions-view__openable-list {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 480px), 1fr));
  gap: 16px;
}

.sessions-view .st-schedule__tags {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.sessions-view .st-schedule__main > p {
  margin: 0;
}

.sessions-view .st-session-live {
  grid-template-columns: minmax(0, 1.5fr) minmax(300px, 0.8fr);
  align-items: stretch;
  gap: 24px;
  padding: 24px;
}

.sessions-view .st-session-live__main {
  display: grid;
  align-content: start;
  gap: 16px;
}

.sessions-view .st-session-live__main .st-card__title {
  margin: 0;
  font-size: 1.25rem;
}

.sessions-view .st-session-live__meta {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.sessions-view .st-session-live__meta p {
  display: grid;
  align-content: start;
  gap: 4px;
  min-width: 0;
  margin: 0;
}

.sessions-view .st-session-live__meta small,
.sessions-view .st-session-live__tile small,
.sessions-view .st-session-live__roster-head small {
  color: var(--st-text-muted);
  font-size: 0.75rem;
}

.sessions-view .st-session-live__meta strong {
  overflow-wrap: anywhere;
  font-size: 0.875rem;
}

.sessions-view .st-session-live__tiles {
  gap: 12px;
  margin-top: 0;
}

.sessions-view .st-session-live__tile {
  min-height: 92px;
  align-items: flex-start;
  gap: 12px;
  padding: 16px;
}

.sessions-view .st-session-live__tile > span:last-child {
  align-content: start;
  gap: 4px;
}

.sessions-view .st-session-live__tile strong {
  overflow-wrap: anywhere;
  font-size: 0.9375rem;
}

.sessions-view .st-session-live__roster {
  justify-content: center;
  gap: 16px;
  padding: 20px;
}

.sessions-view .st-session-live__roster-head {
  gap: 12px;
  font-size: 0.8125rem;
  letter-spacing: 0.02em;
  text-transform: none;
}

.sessions-view .st-session-live__roster-head > span {
  display: grid;
  gap: 4px;
}

.sessions-view .st-session-live__roster-head > span strong {
  white-space: normal;
}

.sessions-view .st-session-live__roster-head > strong {
  font-size: 1.125rem;
}

.sessions-view .st-session-live__counts {
  gap: 12px;
}

.sessions-view .st-session-live__counts > span {
  min-height: 76px;
  align-content: center;
  gap: 4px;
  padding: 12px 8px;
}

.sessions-view .st-session-live__counts small {
  text-align: center;
}

.sessions-view__detail-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
}

.sessions-view__live-status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-height: 40px;
  color: var(--st-text-muted);
  font-size: 0.8125rem;
  white-space: nowrap;
}

.sessions-view__live-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--st-warning);
}

.sessions-view__live-status[data-state='live'] .sessions-view__live-dot {
  background: var(--st-success);
}

.sessions-view__live-status[data-state='polling'] .sessions-view__live-dot {
  background: var(--st-info);
}

.sessions-view__summary-grid {
  gap: 16px;
}

.sessions-view__roster-card {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
  padding: 24px;
}

.sessions-view__roster-card .st-card__title {
  margin: 0;
}

.sessions-view__roster-toolbar {
  display: grid;
  gap: 16px;
  margin: 0;
}

.sessions-view__roster-toolbar .st-scope {
  gap: 8px;
  flex-wrap: wrap;
}

.attendance-edit-form {
  display: grid;
  gap: 1rem;
}

.attendance-edit-form__summary {
  margin: 0;
  padding: 0.75rem;
  border: 1px solid var(--st-border);
  color: var(--st-text-main);
}

@media (max-width: 900px) {
  .sessions-view .st-session-live {
    grid-template-columns: minmax(0, 1fr);
    gap: 16px;
    padding: 20px;
  }
}

@media (max-width: 640px) {
  .sessions-view__openable-list .st-schedule {
    grid-template-columns: minmax(0, 1fr);
  }

  .sessions-view__openable-list .st-schedule__time {
    flex-direction: row;
    flex-wrap: wrap;
    align-items: baseline;
    gap: var(--st-space-sm);
  }

  .sessions-view__openable-list .st-schedule__main {
    min-inline-size: 0;
    overflow-wrap: anywhere;
  }

  .sessions-view__openable-list .st-schedule__main :deep(.st-btn) {
    max-inline-size: 100%;
    white-space: normal;
  }

  .sessions-view .st-session-live__meta {
    grid-template-columns: minmax(0, 1fr);
  }

  .sessions-view__detail-actions {
    justify-content: flex-start;
  }

  .sessions-view__roster-card {
    padding: 16px;
  }
}
</style>
