import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { useAuthStore } from '../stores/auth'
import SessionsView from './SessionsView.vue'

const api = vi.hoisted(() => ({
  listOpenableSchedules: vi.fn(),
  listAttendanceSessions: vi.fn(),
  getSessionOpeningPolicy: vi.fn(async (signal?: AbortSignal) => {
    void signal
    return { default_grace_period_minutes: 20 }
  }),
  getOpeningPreference: vi.fn(),
  saveOpeningPreference: vi.fn(),
  openAttendanceSession: vi.fn(),
  closeAttendanceSession: vi.fn(),
  getAttendanceSessionStatus: vi.fn(),
  getSessionDashboardSnapshot: vi.fn(),
  sessionDashboardWebSocketUrl: vi.fn(),
  getSessionRoster: vi.fn(),
  markManualAttendance: vi.fn(),
}))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    code?: string
    details?: { field: string; message: string }[]
    constructor(_status?: number, code?: string, message?: string) {
      super(message)
      if (code !== undefined) this.code = code
    }
  },
  ...api,
}))

const schedule = {
  id: 'schedule-1',
  subject: 'Praktikum Sintetis',
  class_name: 'Kelas X A',
  laboratory_name: 'Lab Biologi',
  teacher_name: 'Test Teacher',
  weekday: 0,
  start_time: '09:00:00',
  end_time: '11:00:00',
  timezone_name: 'Asia/Jakarta',
}

const overrideSession = {
  id: 'session-1',
  practicum_schedule_id: 'schedule-1',
  status: 'manual_override',
  opened_automatically: false,
  opened_at: '2026-10-05T02:05:00Z',
  closed_at: null,
  grace_period_minutes: 15,
  student_count: 2,
  subject: 'Praktikum Sintetis',
  class_name: 'Kelas X A',
  laboratory_name: 'Lab Biologi',
  teacher_name: 'Test Teacher',
  weekday: 0,
  start_time: '09:00:00',
  end_time: '11:00:00',
  timezone_name: 'Asia/Jakarta',
  scheduled_end_at: '2026-10-05T04:00:00Z',
}

const dashboardSnapshot = {
  session_id: 'session-1',
  session_status: 'manual_override' as const,
  generated_at: '2026-10-05T02:10:00Z',
  summary: {
    total_roster: 2,
    present: 0,
    late: 0,
    excused: 0,
    absent: 0,
    not_present: 2,
  },
  devices: [],
  recent_activity: [],
}

function laboranPinia(permissions: string[] = []) {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    accessToken: 'unit-test-token',
    expiresAt: Date.now() + 60_000,
    account: {
      id: 'laboran-1',
      email: 'laboran@example.test',
      full_name: 'Test Laboran',
      roles: ['LABORANT'],
      must_change_password: false,
      permissions,
    },
  })
  return pinia
}

function teacherPinia(extraPermissions: string[] = []) {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    accessToken: 'unit-test-token',
    expiresAt: Date.now() + 60_000,
    account: {
      id: 'teacher-1',
      email: 'teacher@example.test',
      full_name: 'Test Teacher',
      roles: ['TEACHER'],
      must_change_password: false,
      permissions: ['schedule_read', 'session_view', 'attendance_manual', ...extraPermissions],
    },
  })
  return pinia
}

describe('sessions view', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.listOpenableSchedules.mockResolvedValue([schedule])
    api.listAttendanceSessions.mockResolvedValue({
      items: [overrideSession],
      pagination: { total: 1, limit: 50, offset: 0 },
    })
    api.getSessionDashboardSnapshot.mockResolvedValue(dashboardSnapshot)
    api.sessionDashboardWebSocketUrl.mockImplementation(
      (sessionId: string) => `ws://localhost/api/${sessionId}`,
    )
    api.getOpeningPreference.mockResolvedValue({
      opening_mode: 'manual',
      updated_at: null,
    })
  })

  it('memakai toleransi dari Kebijakan Presensi tanpa input duplikat di halaman sesi', async () => {
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    await flushPromises()
    expect(wrapper.find('[data-testid="open-grace-input"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('Batas tepat waktu mengikuti Kebijakan Presensi')
    api.openAttendanceSession.mockResolvedValueOnce({
      ...overrideSession,
      status: 'active',
      grace_period_minutes: 20,
    })
    await wrapper.get('[data-testid="open-session-schedule-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="confirm-open-session"]').trigger('click')
    await flushPromises()
    expect(api.openAttendanceSession).toHaveBeenCalledWith('schedule-1', 20)
  })

  it('memuat toleransi terbaru saat membuka dialog, tanpa memakai fallback lama jika gagal', async () => {
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    await flushPromises()
    api.getSessionOpeningPolicy.mockRejectedValueOnce(new Error('Network'))
    await wrapper.get('[data-testid="open-session-schedule-1"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('Kebijakan Presensi belum dapat dimuat')
    expect(wrapper.find('[data-testid="confirm-open-session"]').exists()).toBe(false)
    expect(api.openAttendanceSession).not.toHaveBeenCalled()

    api.getSessionOpeningPolicy.mockResolvedValueOnce({ default_grace_period_minutes: 7 })
    api.openAttendanceSession.mockResolvedValueOnce({ ...overrideSession, status: 'active' })
    await wrapper.get('[data-testid="open-session-schedule-1"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="dialog"]').text()).toContain('toleransi 7 menit')
    await wrapper.get('[data-testid="confirm-open-session"]').trigger('click')
    await flushPromises()
    expect(api.openAttendanceSession).toHaveBeenCalledWith('schedule-1', 7)
    wrapper.unmount()
  })

  it.each(['success', 'error'] as const)(
    'ignores a late opening policy %s after leaving the session list',
    async (outcome) => {
      let deliver!: (value: { default_grace_period_minutes: number }) => void
      let reject!: (error: Error) => void
      api.getSessionOpeningPolicy.mockReturnValueOnce(
        new Promise((resolve, fail) => {
          deliver = resolve
          reject = fail
        }),
      )
      api.getAttendanceSessionStatus.mockResolvedValue({ ...overrideSession, status: 'closed' })
      api.getSessionRoster.mockResolvedValue([])
      const router = createRouter({
        history: createMemoryHistory(),
        routes: [
          { path: '/app/sessions', name: 'sessions', component: SessionsView },
          { path: '/app/sessions/:sessionId', name: 'session-detail', component: SessionsView },
        ],
      })
      await router.push('/app/sessions')
      const w = mount(SessionsView, {
        global: { plugins: [teacherPinia(), router], stubs: ['RouterLink'] },
      })
      try {
        await flushPromises()
        await w.get('[data-testid="open-session-schedule-1"]').trigger('click')
        await router.push('/app/sessions/session-1')
        await flushPromises()
        if (outcome === 'success') deliver({ default_grace_period_minutes: 23 })
        else reject(new Error('late policy fixture failure'))
        await flushPromises()
        expect(w.find('[data-testid="confirm-open-session"]').exists()).toBe(false)
        expect(w.text()).not.toContain('Kebijakan Presensi belum dapat dimuat')
        expect(api.getSessionOpeningPolicy.mock.calls[0][0]?.aborted).toBe(true)
        expect(api.openAttendanceSession).not.toHaveBeenCalled()
        await router.push('/app/sessions')
        await flushPromises()
        api.getSessionOpeningPolicy.mockResolvedValueOnce({ default_grace_period_minutes: 7 })
        await w.get('[data-testid="open-session-schedule-1"]').trigger('click')
        await flushPromises()
        expect(w.get('[role="dialog"]').text()).toContain('toleransi 7 menit')
        expect(api.openAttendanceSession).not.toHaveBeenCalled()
      } finally {
        w.unmount()
      }
    },
  )

  it('does not offer a stale schedule when a list refresh removed it during the policy read', async () => {
    let deliver!: (policy: { default_grace_period_minutes: number }) => void
    api.getSessionOpeningPolicy.mockReturnValueOnce(new Promise((resolve) => (deliver = resolve)))
    const w = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    try {
      await flushPromises()
      await w.get('[data-testid="open-session-schedule-1"]').trigger('click')
      api.listOpenableSchedules.mockResolvedValueOnce([])
      await w
        .findAll('button')
        .find((button) => button.text() === 'Muat ulang')!
        .trigger('click')
      await flushPromises()
      deliver({ default_grace_period_minutes: 20 })
      await flushPromises()
      expect(w.find('[data-testid="confirm-open-session"]').exists()).toBe(false)
      expect(w.get('[role="alert"]').text()).toContain(
        'Jadwal ini tidak lagi tersedia untuk dibuka',
      )
      expect(api.openAttendanceSession).not.toHaveBeenCalled()
    } finally {
      w.unmount()
    }
  })

  it('keeps retained sessions stale and blocks a late policy result until fresh reload', async () => {
    let deliver!: (policy: { default_grace_period_minutes: number }) => void
    api.getSessionOpeningPolicy.mockReturnValueOnce(new Promise((resolve) => (deliver = resolve)))
    const w = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    try {
      await flushPromises()
      const reload = () =>
        w
          .findAll('button')
          .find((b) => b.text() === 'Muat ulang')!
          .trigger('click')
      const opener = w.get<HTMLButtonElement>('[data-testid="open-session-schedule-1"]')
      await opener.trigger('click')
      api.listOpenableSchedules.mockRejectedValueOnce(new Error('temporary failure'))
      await reload()
      await flushPromises()
      expect(w.get('[data-testid="sessions-list-stale"]').text()).toContain('Data sebelumnya')
      expect(opener.element.disabled).toBe(true)
      deliver({ default_grace_period_minutes: 23 })
      await flushPromises()
      expect(w.find('[data-testid="confirm-open-session"]').exists()).toBe(false)
      expect(api.openAttendanceSession).not.toHaveBeenCalled()

      await reload()
      await flushPromises()
      expect(w.find('[data-testid="sessions-list-stale"]').exists()).toBe(false)
      expect(opener.element.disabled).toBe(false)
      expect(api.getSessionOpeningPolicy).toHaveBeenCalledTimes(1)
      expect(api.openAttendanceSession).not.toHaveBeenCalled()

      api.getSessionOpeningPolicy.mockResolvedValueOnce({ default_grace_period_minutes: 7 })
      await opener.trigger('click')
      await flushPromises()
      expect(w.get('[role="dialog"]').text()).toContain('toleransi 7 menit')

      api.listAttendanceSessions.mockRejectedValueOnce(new Error('temporary failure'))
      await reload()
      await flushPromises()
      const confirm = w.get<HTMLButtonElement>('[data-testid="confirm-open-session"]')
      expect(confirm.element.disabled).toBe(true)
      await confirm.trigger('click')
      expect(api.openAttendanceSession).not.toHaveBeenCalled()
    } finally {
      w.unmount()
    }
  })

  it.each(['Escape', 'Batal'])(
    'restores the opener when %s dismisses the delayed open dialog',
    async (method) => {
      let finishPolicy!: (value: { default_grace_period_minutes: number }) => void
      api.getSessionOpeningPolicy.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishPolicy = resolve
          }),
      )
      const wrapper = mount(SessionsView, {
        attachTo: document.body,
        global: { plugins: [teacherPinia()] },
      })
      try {
        await flushPromises()
        const opener = wrapper.get<HTMLButtonElement>('[data-testid="open-session-schedule-1"]')
        opener.element.focus()
        await opener.trigger('click')
        expect(opener.element.disabled).toBe(true)
        // Chromium blurs a focused button when it becomes disabled.
        opener.element.blur()
        finishPolicy({ default_grace_period_minutes: 20 })
        await flushPromises()
        const dialog = wrapper.get('[role="dialog"]')
        if (method === 'Escape') {
          window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', cancelable: true }))
        } else {
          const cancel = dialog.findAll('button').find((button) => button.text() === 'Batal')
          await cancel?.trigger('click')
        }
        await flushPromises()
        expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
        expect(document.activeElement).toBe(opener.element)
        expect(api.openAttendanceSession).not.toHaveBeenCalled()
      } finally {
        wrapper.unmount()
      }
    },
  )

  it('keeps manual open visible and marks override sessions with a badge', async () => {
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    await flushPromises()

    expect(wrapper.find('[data-testid="open-session-schedule-1"]').exists()).toBe(true)
    const badge = wrapper.get('[data-testid="session-status-override"]')
    expect(badge.text()).toBe('Manual di luar batas otomatis')
    expect(badge.classes()).toContain('status-badge--warning')
    expect(wrapper.find('[data-testid="teacher-opening-preference"]').exists()).toBe(true)
  })

  it('links the teacher opening preference to the profile page', async () => {
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    await flushPromises()

    expect(wrapper.find('select[data-testid="opening-mode"]').exists()).toBe(false)
    const panel = wrapper.get('[data-testid="teacher-opening-preference"]')
    expect(panel.text()).toContain('Profil')
    expect(api.getOpeningPreference).not.toHaveBeenCalled()
  })

  it('distinguishes an empty session roster from students hidden by a search', async () => {
    api.getAttendanceSessionStatus.mockResolvedValue(overrideSession)
    api.getSessionRoster.mockResolvedValueOnce([]).mockResolvedValue([
      {
        student_id: 'student-1',
        student_number: 'S-001',
        full_name: 'Siswa Satu',
        record_status: null,
      },
    ])
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    try {
      await flushPromises()
      await wrapper.get('[data-testid^="show-status-"]').trigger('click')
      await flushPromises()
      const empty = 'Belum ada siswa di roster sesi ini.'
      const noMatch = 'Tidak ada siswa yang cocok dengan pencarian atau filter.'
      expect(wrapper.text()).toContain(empty)
      expect(wrapper.text()).not.toContain(noMatch)
      expect(wrapper.find('[data-testid^="edit-attendance-"]').exists()).toBe(false)

      await wrapper.get('[data-testid^="show-status-"]').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('Siswa Satu')
      await wrapper.get('[data-testid="roster-search"]').setValue('not-a-student')
      expect(wrapper.text()).toContain(noMatch)
      expect(wrapper.text()).not.toContain(empty)
      expect(api.markManualAttendance).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('retries only the roster read after an acknowledged manual mark', async () => {
    const rosterEntry = {
      student_id: 'student-1',
      student_number: 'S-001',
      full_name: 'Siswa Satu',
      record_status: null,
    }
    api.getAttendanceSessionStatus.mockResolvedValue(overrideSession)
    api.getSessionRoster.mockResolvedValue([rosterEntry])
    api.markManualAttendance.mockResolvedValue({ record: {} })
    const wrapper = mount(SessionsView, {
      attachTo: document.body,
      global: { plugins: [teacherPinia(['attendance_correct_closed'])] },
    })
    await flushPromises()

    await wrapper.get('[data-testid^="show-status-"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Siswa Satu')

    await wrapper.get('[data-testid="roster-search"]').setValue('S-001')
    await wrapper.get('[data-testid="roster-filter-unmarked"]').trigger('click')
    api.getSessionRoster.mockRejectedValueOnce(new Error('Jaringan putus'))
    await wrapper.get('[data-testid="edit-attendance-student-1"]').trigger('click')
    expect(wrapper.get('[data-testid="attendance-edit-drawer"]').text()).toContain(
      'Tandai kehadiran manual',
    )
    await wrapper.get('[data-testid="submit-attendance-edit"]').trigger('click')
    await flushPromises()
    expect(api.markManualAttendance).toHaveBeenCalledWith('session-1', {
      student_id: 'student-1',
      status: 'present',
    })
    expect(wrapper.text()).toContain('ditandai manual')

    expect(wrapper.find('[data-testid="attendance-edit-drawer"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="edit-attendance-student-1"]').exists()).toBe(false)
    const reads = api.getSessionRoster.mock.calls.length
    api.getSessionRoster.mockResolvedValueOnce([{ ...rosterEntry, record_status: 'present' }])
    const retry = wrapper.get<HTMLButtonElement>('[data-testid="retry-roster"]')
    retry.element.focus()
    await retry.trigger('click')
    await flushPromises()
    expect(api.getSessionRoster.mock.calls.length).toBe(reads + 1)
    expect(document.activeElement).toBe(wrapper.get('[data-testid="roster-search"]').element)
    expect(api.markManualAttendance).toHaveBeenCalledTimes(1)
    expect(wrapper.get<HTMLInputElement>('[data-testid="roster-search"]').element.value).toBe(
      'S-001',
    )
    expect(wrapper.get('[data-testid="roster-filter-unmarked"]').attributes('aria-pressed')).toBe(
      'true',
    )
    expect(wrapper.find('[data-testid="edit-attendance-student-1"]').exists()).toBe(false)
    await wrapper.get('[data-testid="roster-filter-present"]').trigger('click')
    expect(wrapper.find('[data-testid="edit-attendance-student-1"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('marks unmarked roster students manually and maps duplicate errors', async () => {
    const rosterEntry = {
      student_id: 'student-1',
      student_number: 'S-001',
      full_name: 'Siswa Satu',
      record_status: null,
    }
    api.getAttendanceSessionStatus.mockResolvedValue(overrideSession)
    api.getSessionRoster.mockResolvedValue([rosterEntry])
    api.markManualAttendance.mockResolvedValue({ record: {} })
    const wrapper = mount(SessionsView, {
      global: { plugins: [teacherPinia(['attendance_correct_closed'])] },
    })
    await flushPromises()

    await wrapper.get('[data-testid^="show-status-"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Siswa Satu')

    await wrapper.get('[data-testid="edit-attendance-student-1"]').trigger('click')
    expect(wrapper.get('[data-testid="attendance-edit-drawer"]').text()).toContain(
      'Tandai kehadiran manual',
    )
    await wrapper.get('[data-testid="submit-attendance-edit"]').trigger('click')
    await flushPromises()
    expect(api.markManualAttendance).toHaveBeenCalledWith('session-1', {
      student_id: 'student-1',
      status: 'present',
    })
    expect(wrapper.text()).toContain('ditandai manual')

    const duplicate = new ApiError(409, 'attendance_already_recorded', 'duplikat')
    api.markManualAttendance.mockRejectedValueOnce(duplicate)
    await wrapper.get('[data-testid="edit-attendance-student-1"]').trigger('click')
    await wrapper.get('[data-testid="submit-attendance-edit"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('sudah tercatat')
  })

  it('meminta alasan wajib saat sesi sudah ditutup (koreksi pascasesi)', async () => {
    const rosterEntry = {
      student_id: 'student-9',
      student_number: 'S-009',
      full_name: 'Siswa Sela',
      record_status: null,
    }
    api.getAttendanceSessionStatus.mockResolvedValue({ ...overrideSession, status: 'closed' })
    api.getSessionRoster.mockResolvedValue([rosterEntry])
    api.markManualAttendance.mockResolvedValue({ record: {} })
    const wrapper = mount(SessionsView, {
      global: { plugins: [teacherPinia(['attendance_correct_closed'])] },
    })
    await flushPromises()

    await wrapper.get('[data-testid^="show-status-"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="edit-attendance-student-9"]').trigger('click')
    expect(wrapper.get('[data-testid="attendance-edit-drawer"]').text()).toContain(
      'koreksi pascasesi',
    )
    await wrapper.get('[data-testid="submit-attendance-edit"]').trigger('click')
    await flushPromises()
    expect(api.markManualAttendance).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('alasan wajib diisi')

    await wrapper.get('[aria-label="Alasan koreksi"]').setValue('ralat TU')
    await wrapper.get('[data-testid="submit-attendance-edit"]').trigger('click')
    await flushPromises()
    expect(api.markManualAttendance).toHaveBeenCalledWith('session-1', {
      student_id: 'student-9',
      status: 'absent',
      note: 'ralat TU',
    })
  })

  it('identifies and focuses the required correction reason after whitespace-only input', async () => {
    api.getAttendanceSessionStatus.mockResolvedValue({ ...overrideSession, status: 'closed' })
    api.getSessionRoster.mockResolvedValue([
      {
        student_id: 'student-reason',
        student_number: 'QA-01',
        full_name: 'Siswa Sintetis',
        record_status: null,
      },
    ])
    const w = mount(SessionsView, {
      attachTo: document.body,
      global: { plugins: [teacherPinia(['attendance_correct_closed'])], stubs: ['RouterLink'] },
    })
    try {
      await flushPromises()
      await w.get('[data-testid^="show-status-"]').trigger('click')
      await flushPromises()
      await w.get('[data-testid="edit-attendance-student-reason"]').trigger('click')
      const note = w.get<HTMLInputElement>('#attendance-edit-form input[type="text"]')
      const submit = w.get<HTMLButtonElement>('[data-testid="submit-attendance-edit"]')
      expect(note.element.required).toBe(true)
      expect(note.attributes('placeholder')).toBe('Tuliskan alasan koreksi sesi tertutup')
      await note.setValue('   ')
      submit.element.focus()
      await submit.trigger('click')
      await flushPromises()
      expect(api.markManualAttendance).not.toHaveBeenCalled()
      expect(document.activeElement).toBe(note.element)
      expect(note.attributes('aria-invalid')).toBe('true')
      const describedBy = note.attributes('aria-describedby')
      expect(w.get(`#${describedBy}[role="alert"]`).text()).toContain('alasan wajib diisi')
      await note.setValue('Koreksi catatan sintetis')
      expect(note.attributes('aria-invalid')).toBeUndefined()
    } finally {
      w.unmount()
    }
  })

  it('membuka koreksi catatan roster dari tombol Edit di drawer kanan', async () => {
    const rosterEntry = {
      student_id: 'student-8',
      student_number: 'S-008',
      full_name: 'Siswa Delapan',
      record_status: 'late' as const,
    }
    api.getAttendanceSessionStatus.mockResolvedValue(overrideSession)
    api.getSessionRoster.mockResolvedValue([rosterEntry])
    api.markManualAttendance.mockResolvedValue({ record: {} })
    const wrapper = mount(SessionsView, {
      global: { plugins: [teacherPinia()] },
    })
    await flushPromises()
    await wrapper.get('[data-testid^="show-status-"]').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="edit-attendance-student-8"]').trigger('click')
    const drawer = wrapper.get('[data-testid="attendance-edit-drawer"]')
    expect(drawer.text()).toContain('Status saat ini: Terlambat')
    expect(
      (wrapper.get('[aria-label="Status kehadiran"]').element as HTMLSelectElement).value,
    ).toBe('late')

    await wrapper.get('[data-testid="submit-attendance-edit"]').trigger('click')
    await flushPromises()
    expect(drawer.text()).toContain('Alasan perubahan wajib diisi')
    await wrapper.get('#attendance-edit-form input[type="text"]').setValue('ralat input guru')
    await wrapper.get('[data-testid="submit-attendance-edit"]').trigger('click')
    await flushPromises()
    expect(api.markManualAttendance).toHaveBeenCalledWith('session-1', {
      student_id: 'student-8',
      status: 'late',
      note: 'ralat input guru',
    })
  })

  it('menyembunyikan form koreksi sesi tertutup tanpa izin koreksi', async () => {
    const rosterEntry = {
      student_id: 'student-9',
      student_number: 'S-009',
      full_name: 'Siswa Sela',
      record_status: null,
    }
    api.getAttendanceSessionStatus.mockResolvedValue({ ...overrideSession, status: 'closed' })
    api.getSessionRoster.mockResolvedValue([rosterEntry])
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    await flushPromises()

    await wrapper.get('[data-testid^="show-status-"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Koreksi Sesi Tertutup')
    expect(wrapper.find('[data-testid="edit-attendance-student-9"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="direct-update-panel"]').exists()).toBe(false)
  })

  it('menampilkan pemberitahuan sesi dibatalkan tanpa form koreksi', async () => {
    const rosterEntry = {
      student_id: 'student-9',
      student_number: 'S-009',
      full_name: 'Siswa Sela',
      record_status: null,
    }
    api.getAttendanceSessionStatus.mockResolvedValue({
      ...overrideSession,
      status: 'cancelled',
    })
    api.getSessionRoster.mockResolvedValue([rosterEntry])
    const wrapper = mount(SessionsView, {
      global: { plugins: [teacherPinia(['attendance_correct_closed'])] },
    })
    await flushPromises()

    await wrapper.get('[data-testid^="show-status-"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('dibatalkan')
    expect(wrapper.find('[data-testid="edit-attendance-student-9"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="direct-update-panel"]').exists()).toBe(false)
  })

  it('reloads lists when opening races with another opener', async () => {
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    await flushPromises()

    const opened = { ...overrideSession, id: 'session-race' }
    api.openAttendanceSession.mockRejectedValueOnce(
      new ApiError(409, 'session_already_active', 'Sesi untuk jadwal ini masih terbuka.'),
    )
    api.listOpenableSchedules.mockResolvedValue([])
    api.listAttendanceSessions.mockResolvedValue({
      items: [opened],
      pagination: { total: 1, limit: 50, offset: 0 },
    })
    const reloadCalls = api.listOpenableSchedules.mock.calls.length
    await wrapper.get('[data-testid="open-session-schedule-1"]').trigger('click')
    await flushPromises()

    // Konfirmasi B03-02 menampilkan ringkasan sebelum membuka sesi.
    const confirmTitle = wrapper.get('[data-testid="confirm-open-session"]')
    expect(confirmTitle.text()).toContain('Buka Sesi')
    expect(wrapper.text()).toContain('Daftar peserta disalin dari kelas saat sesi dibuka')
    await confirmTitle.trigger('click')
    await flushPromises()

    expect(api.listOpenableSchedules.mock.calls.length).toBeGreaterThan(reloadCalls)
    expect(wrapper.text()).toContain('sudah dibuka. Daftar dimuat ulang.')
  })
})

describe('session roster overview', () => {
  const rosterEntries = [
    {
      student_id: 'student-1',
      student_number: 'S-001',
      full_name: 'Siswa Satu',
      record_status: 'present',
      occurred_at: '2026-10-05T02:12:00Z',
      recorded_at: '2026-10-05T02:50:00Z',
    },
    {
      student_id: 'student-2',
      student_number: 'S-002',
      full_name: 'Siswa Dua',
      record_status: null,
    },
    {
      student_id: 'student-3',
      student_number: 'S-003',
      full_name: 'Siswi Tiga',
      record_status: 'late',
      occurred_at: null,
      recorded_at: '2026-10-05T03:10:00Z',
    },
  ]

  async function openDetail() {
    api.listAttendanceSessions.mockResolvedValue({
      items: [overrideSession],
      pagination: { total: 1, limit: 50, offset: 0 },
    })
    api.getAttendanceSessionStatus.mockResolvedValue(overrideSession)
    api.getSessionRoster.mockResolvedValue(rosterEntries)
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    await flushPromises()
    await wrapper.get('[data-testid^="show-status-"]').trigger('click')
    await flushPromises()
    return wrapper
  }

  it('lists every roster entry with its attendance status', async () => {
    const wrapper = await openDetail()
    const rows = wrapper.findAll('[data-testid="roster-row"]')
    expect(rows).toHaveLength(3)
    expect(wrapper.text()).toContain('Semua (3)')
    expect(wrapper.text()).toContain('Belum tercatat (1)')
    expect(wrapper.text()).toContain('Hadir')
    expect(wrapper.text()).toContain('Terlambat')
  })

  it('distinguishes verified arrival from record time and leaves unknown arrival blank', async () => {
    const wrapper = await openDetail()
    const [arrived, unmarked, noArrival] = wrapper.findAll('[data-testid="roster-row"]')
    expect(arrived.get('[data-testid="roster-arrival"]').text()).toContain('09.12')
    expect(arrived.get('[data-testid="roster-recorded"]').text()).toContain('09.50')
    expect(unmarked.find('[data-testid="roster-recorded"]').exists()).toBe(false)
    expect(noArrival.get('[data-testid="roster-arrival"]').text()).toContain('-')
    expect(noArrival.get('[data-testid="roster-recorded"]').text()).toContain('10.10')
    wrapper.unmount()
  })

  it('shows unrecorded roster members as absent after a session closes', async () => {
    const closedSession = {
      ...overrideSession,
      status: 'closed',
      closed_at: '2026-10-05T04:00:00Z',
    }
    api.listAttendanceSessions.mockResolvedValue({
      items: [closedSession],
      pagination: { total: 1, limit: 50, offset: 0 },
    })
    api.getAttendanceSessionStatus.mockResolvedValue(closedSession)
    const wrapper = mount(SessionsView, {
      global: { plugins: [teacherPinia(['attendance_correct_closed'])] },
    })
    await flushPromises()
    await wrapper.get('[data-testid^="show-status-"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Alpha (1)')
    expect(wrapper.text()).toContain('Belum tercatat (0)')
    expect(wrapper.text()).toContain('Alpha')
  })

  it.each([
    [[], 'Akses pantau saja', 'diperlukan izin yang sesuai'],
    [['attendance_manual'], 'Akses pantau dan catat', 'Anda juga dapat mencatat'],
  ])(
    'describes actual laboran controls without session_operate (%j)',
    async (permissions, label, hint) => {
      api.getAttendanceSessionStatus.mockResolvedValue(overrideSession)
      api.getSessionRoster.mockResolvedValue([])
      const wrapper = mount(SessionsView, { global: { plugins: [laboranPinia(permissions)] } })
      await flushPromises()
      await wrapper.get('[data-testid^="show-status-"]').trigger('click')
      await flushPromises()
      const banner = wrapper.get('[data-testid="session-monitor-banner"]')
      expect(banner.text()).toContain('Mode Pantau Sesi Aktif')
      expect(banner.text()).toContain('tidak dapat membuka atau menutup sesi')
      expect(banner.text()).toContain(label)
      expect(banner.text()).toContain(hint)
      wrapper.unmount()
    },
  )

  it.each([
    ['closed', false, 'Riwayat Sesi Tertutup', 'Izin Koreksi Sesi Tertutup diperlukan'],
    ['closed', true, 'Riwayat Sesi Tertutup', 'Anda dapat mengoreksi kehadiran'],
    ['cancelled', true, 'Riwayat Sesi Dibatalkan', 'tidak dapat diubah'],
  ] as const)(
    'describes a %s session as history and preserves laboran correction controls (grant: %s)',
    async (status, correctionGranted, title, description) => {
      const finishedSession = {
        ...overrideSession,
        status,
        closed_at: '2026-10-05T04:00:00Z',
      }
      api.listAttendanceSessions.mockResolvedValue({
        items: [finishedSession],
        pagination: { total: 1, limit: 50, offset: 0 },
      })
      api.getAttendanceSessionStatus.mockResolvedValue(finishedSession)
      api.getSessionRoster.mockResolvedValue([
        {
          student_id: 'student-1',
          student_number: 'S-001',
          full_name: 'Siswa Satu',
          record_status: 'present',
          record_note: 'Catatan sintetis',
        },
      ])
      const permissions = correctionGranted
        ? ['session_view', 'attendance_correct_closed']
        : ['session_view']
      const wrapper = mount(SessionsView, { global: { plugins: [laboranPinia(permissions)] } })
      await flushPromises()
      await wrapper.get('[data-testid^="show-status-"]').trigger('click')
      await flushPromises()

      const banner = wrapper.get('[data-testid="session-monitor-banner"]')
      expect(banner.text()).toContain(title)
      expect(banner.text()).toContain(description)
      expect(banner.text()).not.toContain('Sesi Aktif')
      expect(banner.text()).not.toContain('waktu nyata')
      const historyStatus = wrapper.get('[data-testid="session-live-status"]')
      expect(historyStatus.attributes('data-state')).toBe('idle')
      expect(historyStatus.text()).toBe('Pembaruan riwayat tidak aktif')
      const canCorrect = status === 'closed' && correctionGranted
      expect(banner.text()).toContain(canCorrect ? 'Akses koreksi terbatas' : 'Akses baca riwayat')
      const roster = wrapper.get('[data-testid="roster-table"]')
      const columns = roster.findAll('th').map((header) => header.text())
      const noteColumn = columns.indexOf('Catatan')
      expect(noteColumn).toBeGreaterThanOrEqual(0)
      expect(columns).not.toContain('Verifikasi')
      expect(roster.get('[data-testid="roster-row"]').findAll('td')[noteColumn].text()).toBe(
        'Catatan sintetis',
      )
      const hint = wrapper.get('.st-datatable__mobile-hint').text()
      expect(hint).toContain('Geser tabel ke samping')
      expect(hint.includes('aksi')).toBe(canCorrect)
      expect(columns.includes('Aksi')).toBe(canCorrect)
      expect(wrapper.find('[data-testid="edit-attendance-student-1"]').exists()).toBe(canCorrect)
      wrapper.unmount()
    },
  )

  it('shows the teacher note in the roster when a manual mark has one', async () => {
    api.getAttendanceSessionStatus.mockResolvedValue(overrideSession)
    api.getSessionRoster.mockResolvedValue([
      {
        student_id: 'student-1',
        student_number: 'S-001',
        full_name: 'Siswa Satu',
        record_status: 'excused',
        record_note: 'Surat dokter dari TU',
      },
      {
        student_id: 'student-2',
        student_number: 'S-002',
        full_name: 'Siswa Dua',
        record_status: 'present',
        record_note: null,
      },
    ])
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
    await flushPromises()
    await wrapper.get('[data-testid^="show-status-"]').trigger('click')
    await flushPromises()
    const rows = wrapper.findAll('[data-testid="roster-row"]')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('Surat dokter dari TU')
    expect(rows[1].text()).toContain('-')
  })

  it('filters the roster by search text and status chips', async () => {
    const wrapper = await openDetail()
    await wrapper.get('[data-testid="roster-search"]').setValue('dua')
    expect(wrapper.findAll('[data-testid="roster-row"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('Siswa Dua')

    await wrapper.get('[data-testid="roster-search"]').setValue('')
    await wrapper.get('[data-testid="roster-filter-unmarked"]').trigger('click')
    const rows = wrapper.findAll('[data-testid="roster-row"]')
    expect(rows).toHaveLength(1)
    expect(rows[0].text()).toContain('Siswa Dua')

    await wrapper.get('[data-testid="roster-filter-present"]').trigger('click')
    expect(wrapper.findAll('[data-testid="roster-row"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('Siswa Satu')
  })
})

describe('session detail live updates', () => {
  class FakeWebSocket {
    static instances: FakeWebSocket[] = []
    readonly send = vi.fn()
    onopen: ((event: Event) => void) | null = null
    onmessage: ((event: MessageEvent) => void) | null = null
    onclose: ((event: CloseEvent) => void) | null = null
    onerror: ((event: Event) => void) | null = null

    constructor(readonly url: string) {
      FakeWebSocket.instances.push(this)
    }

    open(): void {
      this.onopen?.(new Event('open'))
    }

    message(payload: unknown): void {
      this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent)
    }

    close(): void {
      this.onclose?.(new CloseEvent('close'))
    }
  }

  it.each(['status', 'roster', 'roster-error'] as const)(
    'ignores a late %s response from the previous session route',
    async (delay) => {
      vi.stubGlobal('WebSocket', FakeWebSocket)
      const first = { ...overrideSession, subject: 'LAB First' }
      const second = { ...overrideSession, id: 'session-2', subject: 'LAB Second' }
      const firstRoster = [
        {
          student_id: 'first',
          student_number: 'S-001',
          full_name: 'Siswa First',
          record_status: null,
        },
      ]
      const secondRoster = [
        {
          student_id: 'second',
          student_number: 'S-002',
          full_name: 'Siswa Second',
          record_status: null,
        },
      ]
      let releaseStatus!: (value: typeof first) => void
      let releaseRoster!: (value: typeof firstRoster) => void
      let failRoster!: (error: Error) => void
      api.getAttendanceSessionStatus.mockImplementation((id: string) => {
        if (id !== first.id) return Promise.resolve(second)
        if (delay !== 'status') return Promise.resolve(first)
        return new Promise((resolve) => (releaseStatus = resolve))
      })
      api.getSessionRoster.mockImplementation((id: string) => {
        if (id !== first.id) return Promise.resolve(secondRoster)
        return new Promise((resolve, reject) => {
          releaseRoster = resolve
          failRoster = reject
        })
      })
      api.getSessionDashboardSnapshot.mockRejectedValue(new Error('No live snapshot'))
      const router = createRouter({
        history: createMemoryHistory(),
        routes: [{ path: '/app/sessions/:sessionId', component: SessionsView }],
      })
      await router.push('/app/sessions/session-1')
      const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia(), router] } })
      try {
        await flushPromises()
        await router.push('/app/sessions/session-2')
        await flushPromises()
        expect(wrapper.text()).toContain('LAB Second')
        expect(wrapper.get('[data-testid="roster-row"]').text()).toContain('Siswa Second')
        if (delay === 'status') releaseStatus(first)
        else if (delay === 'roster') releaseRoster(firstRoster)
        else failRoster(new Error('Old roster failed'))
        await flushPromises()
        expect(wrapper.text()).toContain('LAB Second')
        expect(wrapper.text()).not.toContain('LAB First')
        expect(wrapper.get('[data-testid="roster-row"]').text()).toContain('Siswa Second')
        expect(wrapper.text()).not.toContain('Siswa First')
        expect(wrapper.find('[role="alert"]').exists()).toBe(false)
      } finally {
        wrapper.unmount()
        vi.unstubAllGlobals()
        api.getAttendanceSessionStatus.mockReset()
        api.getSessionRoster.mockReset()
        api.getSessionDashboardSnapshot.mockReset()
      }
    },
  )

  it('does not overwrite a recovered WebSocket snapshot with an older poll', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    FakeWebSocket.instances = []
    let finishPoll!: (value: typeof dashboardSnapshot) => void
    api.getSessionDashboardSnapshot.mockImplementationOnce(
      () => new Promise((resolve) => (finishPoll = resolve)),
    )
    api.getAttendanceSessionStatus.mockResolvedValue(overrideSession)
    api.getSessionRoster.mockResolvedValue([])
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/app/sessions/:sessionId', component: SessionsView }],
    })
    await router.push('/app/sessions/session-1')
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia(), router] } })
    try {
      await flushPromises()
      FakeWebSocket.instances[0].message({
        type: 'snapshot',
        data: { ...dashboardSnapshot, session_status: 'closed' },
      })
      await flushPromises()
      expect(wrapper.text()).toContain('Sesi sudah ditutup: koreksi pascasesi membutuhkan')
      finishPoll(dashboardSnapshot)
      await flushPromises()
      expect(wrapper.text()).toContain('Sesi sudah ditutup: koreksi pascasesi membutuhkan')
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('a late manual save does not change the next session or close its editor', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    let finishSave!: (value: object) => void
    const first = { ...overrideSession, subject: 'LAB First' }
    const second = { ...overrideSession, id: 'session-2', subject: 'LAB Second' }
    api.getAttendanceSessionStatus.mockImplementation((id: string) =>
      Promise.resolve(id === first.id ? first : second),
    )
    api.getSessionRoster.mockImplementation((id: string) =>
      Promise.resolve([
        {
          student_id: 'same-student',
          student_number: 'S-001',
          full_name: id === first.id ? 'Nama pada A' : 'Nama pada B',
          record_status: null,
        },
      ]),
    )
    api.getSessionDashboardSnapshot.mockRejectedValue(new Error('No live snapshot'))
    api.markManualAttendance.mockReset()
    api.markManualAttendance.mockImplementationOnce(
      () => new Promise((resolve) => (finishSave = resolve)),
    )
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/app/sessions/:sessionId', component: SessionsView }],
    })
    await router.push('/app/sessions/session-1')
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia(), router] } })
    try {
      await flushPromises()
      await wrapper.get('[data-testid="edit-attendance-same-student"]').trigger('click')
      await wrapper.get('[data-testid="submit-attendance-edit"]').trigger('click')
      await router.push('/app/sessions/session-2')
      await flushPromises()
      await wrapper.get('[data-testid="edit-attendance-same-student"]').trigger('click')
      const rosterReads = api.getSessionRoster.mock.calls.length
      expect(
        wrapper.get('[data-testid="submit-attendance-edit"]').attributes('disabled'),
      ).toBeUndefined()
      finishSave({ record: {} })
      await flushPromises()
      expect(api.markManualAttendance).toHaveBeenCalledExactlyOnceWith('session-1', {
        student_id: 'same-student',
        status: 'present',
      })
      expect(api.getSessionRoster).toHaveBeenCalledTimes(rosterReads)
      expect(wrapper.get('[data-testid="attendance-edit-drawer"]').text()).toContain('Nama pada B')
      expect(wrapper.text()).not.toContain('Nama pada A')
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('mengirim token sesi dan memperbarui roster saat WebSocket menerima snapshot baru', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket)
    FakeWebSocket.instances = []
    api.getAttendanceSessionStatus.mockResolvedValue(overrideSession)
    api.getSessionDashboardSnapshot.mockResolvedValue(dashboardSnapshot)
    const unmarkedRoster = [
      {
        student_id: 'student-1',
        student_number: 'S-001',
        full_name: 'Siswa Satu',
        record_status: null,
      },
    ]
    const presentRoster = [
      {
        ...unmarkedRoster[0],
        record_status: 'present' as const,
      },
    ]
    api.getSessionRoster
      .mockResolvedValueOnce(unmarkedRoster)
      .mockResolvedValueOnce(unmarkedRoster)
      .mockResolvedValueOnce(presentRoster)
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/app/sessions/:sessionId', component: SessionsView }],
    })
    await router.push('/app/sessions/session-1')
    await router.isReady()
    const wrapper = mount(SessionsView, {
      global: { plugins: [teacherPinia(), router] },
    })
    try {
      await flushPromises()
      const socket = FakeWebSocket.instances[0]
      expect(socket.url).toBe('ws://localhost/api/session-1')
      socket.open()
      expect(socket.send).toHaveBeenCalledWith(
        JSON.stringify({ type: 'authenticate', access_token: 'unit-test-token' }),
      )
      await flushPromises()
      socket.message({
        type: 'snapshot',
        data: {
          ...dashboardSnapshot,
          summary: { ...dashboardSnapshot.summary, present: 1, not_present: 1 },
          recent_activity: [
            {
              id: 'event-1',
              occurred_at: '2026-10-05T02:11:00Z',
              kind: 'recognition',
              student_name: 'Siswa Satu',
              recognition_outcome: 'matched',
              attendance_status: 'present',
              decision_reason: null,
            },
          ],
        },
      })
      await flushPromises()
      expect(wrapper.get('[data-testid="session-live-status"]').text()).toContain(
        'Pembaruan langsung aktif',
      )
      expect(wrapper.get('[data-testid="roster-row"]').text()).toContain('Hadir')
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })
})

describe('session close confirmation', () => {
  it('asks for confirmation showing unmarked count before closing', async () => {
    const { mount: mountView } = await import('@vue/test-utils')
    const { createPinia: makePinia } = await import('pinia')
    const pinia = makePinia()
    const { useAuthStore: useAuth } = await import('../stores/auth')
    const { default: View } = await import('./SessionsView.vue')
    useAuth(pinia).$patch({
      accessToken: 'unit-test-token',
      expiresAt: Date.now() + 60_000,
      account: {
        id: 'teacher-1',
        email: 'teacher@example.test',
        full_name: 'Test Teacher',
        roles: ['TEACHER'],
        must_change_password: false,
        permissions: ['schedule_read', 'session_view', 'attendance_manual'],
      },
    })
    api.listOpenableSchedules.mockResolvedValue([])
    api.listAttendanceSessions.mockResolvedValue({
      items: [overrideSession],
      pagination: { total: 1, limit: 50, offset: 0 },
    })
    api.getSessionRoster.mockResolvedValue([
      { student_id: 's1', student_number: 'S-1', full_name: 'Satu', record_status: null },
      {
        student_id: 's2',
        student_number: 'S-2',
        full_name: 'Dua',
        record_status: 'present',
      },
    ])
    api.getAttendanceSessionStatus.mockResolvedValue(overrideSession)
    api.closeAttendanceSession.mockResolvedValue({ ...overrideSession, status: 'closed' })
    const wrapper = mountView(View, { global: { plugins: [pinia] } })
    await flushPromises()

    const closeButton = wrapper.get('[data-testid="close-session-session-1"]')
    expect(closeButton.text()).toBe('Tutup sesi')
    await closeButton.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('1 siswa yang belum tercatat akan berstatus Alpha dalam rekap')
    const closeDialog = wrapper.get('[role="dialog"]').text().replace(/\s+/g, ' ')
    expect(closeDialog).toContain('Koreksi Sesi Tertutup')
    expect(closeDialog).toContain('Alasan wajib diisi')
    expect(closeDialog).toContain('Tidak perlu persetujuan admin')
    expect(closeDialog).not.toContain('Pengajuan Koreksi Kehadiran')
    const projection = wrapper
      .get('[role="dialog"]')
      .findAll('.st-kpi')
      .map((item) => item.text().replace(/\s+/g, ' ').trim())
    expect(projection).toEqual(['1 Siswa', '0 Siswa', '1 Siswa', '0 Siswa'])
    expect(
      wrapper.get('[data-testid="confirm-close-session"]').attributes('disabled'),
    ).toBeUndefined()
    expect(api.closeAttendanceSession).not.toHaveBeenCalled()

    await wrapper.get('[data-testid="confirm-close-session"]').trigger('click')
    await flushPromises()
    expect(api.closeAttendanceSession).toHaveBeenCalledWith('session-1')
  })

  it('blocks closing until the roster loads and offers a retry', async () => {
    const { mount: mountView } = await import('@vue/test-utils')
    const { createPinia: makePinia } = await import('pinia')
    const pinia = makePinia()
    const { useAuthStore: useAuth } = await import('../stores/auth')
    const { default: View } = await import('./SessionsView.vue')
    useAuth(pinia).$patch({
      accessToken: 'unit-test-token',
      expiresAt: Date.now() + 60_000,
      account: {
        id: 'teacher-1',
        email: 'teacher@example.test',
        full_name: 'Test Teacher',
        roles: ['TEACHER'],
        must_change_password: false,
        permissions: ['schedule_read', 'session_view', 'attendance_manual'],
      },
    })
    api.listOpenableSchedules.mockResolvedValue([])
    api.listAttendanceSessions.mockResolvedValue({
      items: [overrideSession],
      pagination: { total: 1, limit: 50, offset: 0 },
    })
    api.getSessionRoster.mockRejectedValueOnce(new Error('Roster unavailable'))
    api.closeAttendanceSession.mockResolvedValue({ ...overrideSession, status: 'closed' })
    const wrapper = mountView(View, { global: { plugins: [pinia] } })
    await flushPromises()

    await wrapper.get('[data-testid="close-session-session-1"]').trigger('click')
    await flushPromises()
    expect(
      wrapper.get('[data-testid="confirm-close-session"]').attributes('disabled'),
    ).toBeDefined()
    expect(wrapper.find('[data-testid="retry-close-roster"]').exists()).toBe(true)
    expect(api.closeAttendanceSession).not.toHaveBeenCalled()

    api.getSessionRoster.mockResolvedValueOnce([
      { student_id: 's1', student_number: 'S-1', full_name: 'Satu', record_status: 'present' },
    ])
    await wrapper.get('[data-testid="retry-close-roster"]').trigger('click')
    await flushPromises()
    expect(
      wrapper.get('[data-testid="confirm-close-session"]').attributes('disabled'),
    ).toBeUndefined()
    expect(wrapper.text()).toContain('Perkiraan rekap akhir · 1 siswa')
    expect(
      wrapper
        .get('[role="dialog"]')
        .findAll('.st-kpi')
        .map((item) => item.text().replace(/\s+/g, ' ').trim()),
    ).toEqual(['1 Siswa', '0 Siswa', '0 Siswa', '0 Siswa'])
  })
})

it.each(['success', 'error'])(
  'ignores a stale close preview %s for the previous session',
  async (outcome) => {
    const second = { ...overrideSession, id: 'session-2', class_name: 'Kelas Kedua' }
    api.listAttendanceSessions.mockResolvedValue({
      items: [overrideSession, second],
      pagination: { total: 2, limit: 50, offset: 0 },
    })
    const firstRoster = [{ student_id: 's1', record_status: 'present' }]
    const secondRoster = [
      { student_id: 's2', record_status: null },
      { student_id: 's3', record_status: 'present' },
    ]
    let finishFirst!: () => void
    let finishSecond!: () => void
    api.getSessionRoster
      .mockImplementationOnce(
        () =>
          new Promise((resolve, reject) => {
            finishFirst = () =>
              outcome === 'error' ? reject(new Error('Stale roster failure')) : resolve(firstRoster)
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishSecond = () => resolve(secondRoster)
          }),
      )
    const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia([])] } })
    try {
      await flushPromises()
      await wrapper.get('[data-testid="close-session-session-1"]').trigger('click')
      await wrapper
        .get('[role="dialog"]')
        .findAll('button')
        .find((button) => button.text() === 'Batal')!
        .trigger('click')
      await wrapper.get('[data-testid="close-session-session-2"]').trigger('click')
      if (outcome === 'success') {
        finishFirst()
        await flushPromises()
        expect(wrapper.get('[role="dialog"]').text()).toContain('Memuat daftar peserta')
        expect(
          wrapper.get('[data-testid="confirm-close-session"]').attributes('disabled'),
        ).toBeDefined()
        finishSecond()
      } else {
        finishSecond()
        await flushPromises()
        finishFirst()
      }
      await flushPromises()
      expect(wrapper.get('[role="dialog"]').text()).toContain('Perkiraan rekap akhir · 2 siswa')
      expect(wrapper.find('[data-testid="retry-close-roster"]').exists()).toBe(false)
      expect(api.closeAttendanceSession).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  },
)

it.each([
  ['Asia/Jakarta', 'WIB'],
  ['Asia/Makassar', 'WITA'],
  ['Asia/Jayapura', 'WIT'],
  ['Pacific/Honolulu', 'Pacific/Honolulu'],
])('labels openable cards, active badges and confirmation with %s', async (zone, label) => {
  api.listOpenableSchedules.mockResolvedValue([{ ...schedule, timezone_name: zone }])
  api.listAttendanceSessions.mockResolvedValue({
    items: [{ ...overrideSession, timezone_name: zone }],
    pagination: { total: 1, limit: 50, offset: 0 },
  })
  const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
  try {
    await flushPromises()
    expect(wrapper.get('.st-schedule__time strong:last-child').text()).toBe('11:00 ' + label)
    const badge = wrapper
      .findAll('.st-session-live .st-badge')
      .find((item) => item.text().startsWith('Mulai '))
    expect(badge?.text().split(' ').at(-1)).toBe(label)
    await wrapper.get('[data-testid="open-session-schedule-1"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="dialog"]').text()).toContain(label + ' · toleransi')
  } finally {
    wrapper.unmount()
  }
})

it('hides the previous summary for one session if its current refresh fails', async () => {
  const second = { ...overrideSession, id: 'session-2' }
  api.listOpenableSchedules.mockResolvedValue([])
  api.listAttendanceSessions.mockResolvedValue({
    items: [overrideSession, second],
    pagination: { total: 2, limit: 50, offset: 0 },
  })
  let phase = 'initial'
  api.getSessionDashboardSnapshot.mockImplementation(async (id: string) => {
    if (id === overrideSession.id && phase === 'failed') throw new Error('Snapshot unavailable')
    const present = id === second.id ? 2 : phase === 'recovered' ? 3 : 1
    return {
      ...dashboardSnapshot,
      session_id: id,
      summary: { ...dashboardSnapshot.summary, present, total_roster: 4 },
    }
  })
  const wrapper = mount(SessionsView, { global: { plugins: [teacherPinia()] } })
  const firstCard = () => wrapper.findAll('.st-session-live')[0]
  const secondCard = () => wrapper.findAll('.st-session-live')[1]
  const reload = () =>
    wrapper
      .findAll('button')
      .find((button) => button.text() === 'Muat ulang')!
      .trigger('click')
  try {
    await flushPromises()
    expect(firstCard().get('[aria-label="Roster langsung"]').text()).toContain('1 / 4')
    phase = 'failed'
    await reload()
    await flushPromises()
    expect(firstCard().find('[aria-label="Roster langsung"]').exists()).toBe(false)
    expect(firstCard().text()).toContain('Ringkasan kehadiran belum tersedia')
    expect(secondCard().get('[aria-label="Roster langsung"]').text()).toContain('2 / 4')
    phase = 'recovered'
    await reload()
    await flushPromises()
    expect(firstCard().get('[aria-label="Roster langsung"]').text()).toContain('3 / 4')
    expect(firstCard().text()).not.toContain('Ringkasan kehadiran belum tersedia')
    expect(api.closeAttendanceSession).not.toHaveBeenCalled()
    expect(api.markManualAttendance).not.toHaveBeenCalled()
  } finally {
    api.getSessionDashboardSnapshot.mockReset()
    wrapper.unmount()
  }
})
