import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import { formatDateTime } from '../utils/dateFormat'
import ReportsView from './ReportsView.vue'

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return { ...actual, useRoute: () => ({ query: {} }) }
})

const saveFile = vi.hoisted(() => vi.fn())
vi.mock('../utils/download', () => ({ triggerDownload: saveFile }))

const api = vi.hoisted(() => ({
  downloadAttendanceReport: vi.fn(),
  getAttendanceReportSummary: vi.fn(),
  listAttendanceReportRows: vi.fn(),
  listAttendanceSessions: vi.fn(),
  listSchedules: vi.fn(),
}))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    code?: string
    details?: { field: string; message: string }[]
  },
  ...api,
}))

const summary = {
  starts_on: '2026-09-01',
  ends_on: '2026-09-30',
  total_rows: 2,
  present_count: 1,
  late_count: 0,
  absent_count: 0,
  excused_count: 1,
  not_recorded_count: 0,
  generated_at: '2026-09-30T10:00:00Z',
}

function reportRow(note: string | null) {
  return {
    attendance_record_id: 'aaaaaaaa-0000-4000-8000-000000000001',
    session_id: 'bbbbbbbb-0000-4000-8000-000000000002',
    student_id: 'cccccccc-0000-4000-8000-000000000003',
    student_number: 'S-001',
    student_name: 'Siswa Satu',
    class_id: 'dddddddd-0000-4000-8000-000000000004',
    class_code: 'X-A',
    class_name: 'Kelas X A',
    laboratory_id: 'eeeeeeee-0000-4000-8000-000000000005',
    laboratory_code: 'LAB-A',
    laboratory_name: 'Lab A',
    subject: 'Praktikum Sintetis',
    teacher_name: 'Guru Uji',
    status: 'excused',
    source: 'manual',
    session_opened_at: '2026-09-15T02:00:00Z',
    recorded_at: '2026-09-15T02:10:00Z',
    note,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  api.listSchedules.mockResolvedValue({
    items: [],
    pagination: { total: 0, limit: 100, offset: 0 },
  })
  api.listAttendanceSessions.mockResolvedValue({
    items: [],
    pagination: { total: 0, limit: 100, offset: 0 },
  })
  api.getAttendanceReportSummary.mockResolvedValue(summary)
  api.listAttendanceReportRows.mockResolvedValue({
    items: [reportRow('Surat dokter dari TU'), reportRow(null)],
    pagination: { total: 2, limit: 20, offset: 0 },
  })
})

function staffPinia(roles = ['ADMIN'], permissions: string[] = []) {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    accessToken: 'unit-test-token',
    expiresAt: Date.now() + 60_000,
    account: {
      id: 'admin-1',
      email: 'admin@example.test',
      full_name: 'Admin Uji',
      roles,
      must_change_password: false,
      permissions,
    },
  })
  return pinia
}

describe('reports view teacher notes', () => {
  it('uses the Jakarta calendar date for API defaults even around UTC midnight', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-11-29T17:05:00Z'))
    const wrapper = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    try {
      await flushPromises()
      expect(api.getAttendanceReportSummary).toHaveBeenCalledWith(
        expect.objectContaining({
          starts_on: '2026-11-24',
          ends_on: '2026-11-30',
          timezone_name: 'Asia/Jakarta',
        }),
      )
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('shows the manual-mark note in the recap table', async () => {
    const wrapper = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    await flushPromises()
    const table = wrapper.find('table.reports__table')
    expect(table.exists()).toBe(true)
    const headers = table.findAll('thead th').map((th) => th.text())
    expect(headers).toContain('Catatan')
    expect(table.text()).toContain('Surat dokter dari TU')
    expect(table.text()).toContain('-')
  })

  it('shows verified arrival separately from write time, without guessing missing arrival', async () => {
    api.listAttendanceReportRows.mockResolvedValueOnce({
      items: [
        { ...reportRow(null), occurred_at: '2026-09-15T02:05:00Z' },
        { ...reportRow(null), student_id: 'other-student', occurred_at: null },
      ],
      pagination: { total: 2, limit: 20, offset: 0 },
    })
    const wrapper = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    await flushPromises()
    const known = wrapper.findAll('tbody tr')[0]
    const unknown = wrapper.findAll('tbody tr')[1]
    const arrivedAt = formatDateTime('2026-09-15T02:05:00Z', 'Asia/Jakarta')
    const recordedAt = formatDateTime('2026-09-15T02:10:00Z', 'Asia/Jakarta')
    expect(known.get('[data-label="Waktu datang"]').text()).toBe(arrivedAt)
    expect(known.get('[data-label="Waktu tercatat"]').text()).toBe(recordedAt)
    expect(unknown.get('[data-label="Waktu datang"]').text()).toBe('-')
    expect(unknown.get('[data-label="Waktu tercatat"]').text()).toBe(recordedAt)
    wrapper.unmount()
  })

  it('renders the server lateness duration without independently rounding', async () => {
    api.listAttendanceReportRows.mockResolvedValueOnce({
      items: [
        {
          ...reportRow(null),
          status: 'late',
          occurred_at: '2026-09-15T02:17:59Z',
          minutes_late: 17,
        },
        {
          ...reportRow(null),
          student_id: 'late-arrival-unknown',
          status: 'late',
          occurred_at: null,
          minutes_late: null,
        },
      ],
      pagination: { total: 2, limit: 20, offset: 0 },
    })
    const wrapper = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    await flushPromises()
    const [known, unknown] = wrapper.findAll('tbody tr')
    expect(known.get('[data-label="Terlambat"]').text()).toBe('telat 17 mnt')
    expect(unknown.get('[data-label="Terlambat"]').text()).toBe('-')
    wrapper.unmount()
  })

  it('checks columns actually visible and keeps the last visible column enabled in the table', async () => {
    const wrapper = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    await flushPromises()
    const boxes = wrapper.findAll<HTMLInputElement>('.st-coltoggle input[type="checkbox"]')
    expect(boxes).toHaveLength(11)
    expect(boxes.every((box) => box.element.checked)).toBe(true)
    for (const box of boxes.slice(0, -1)) await box.setValue(false)
    expect(wrapper.findAll('thead th').map((header) => header.text())).toEqual(['Waktu tercatat'])
    expect(boxes.at(-1)!.element.disabled).toBe(true)
    await boxes[0].setValue(true)
    expect(wrapper.findAll('thead th').map((header) => header.text())).toEqual([
      'Waktu sesi',
      'Waktu tercatat',
    ])
    expect(boxes.at(-1)!.element.disabled).toBe(false)
  })
})

describe('report export scope', () => {
  it('keeps the ready report header clear of redundant scope and export copy', async () => {
    const wrapper = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    try {
      await flushPromises()
      for (const format of ['csv', 'xlsx']) {
        expect(
          wrapper.get(`[data-testid="export-${format}"]`).attributes('aria-describedby'),
        ).toBeUndefined()
        expect(
          wrapper.get(`[data-testid="export-${format}"]`).attributes('disabled'),
        ).toBeUndefined()
      }
      expect(wrapper.text()).not.toContain('Cakupan:')
      expect(wrapper.text()).not.toContain('Tanggal filter dan waktu')
      expect(wrapper.text()).not.toContain('Ekspor memakai filter laporan')
      expect(wrapper.get('#reports-export-scope').isVisible()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('requires applying changed draft filters before exporting', async () => {
    const w = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    try {
      await flushPromises()
      const csv = w.get('[data-testid="export-csv"]')
      expect(csv.attributes('disabled')).toBeUndefined()
      await w.get('input[placeholder="Contoh: 2401"]').setValue('S-002')
      expect(csv.attributes('disabled')).toBeDefined()
      expect(w.get('#reports-export-scope').text()).toContain('Terapkan perubahan filter')
      await csv.trigger('click')
      await flushPromises()
      expect(api.downloadAttendanceReport).not.toHaveBeenCalled()
      expect(saveFile).not.toHaveBeenCalled()
    } finally {
      w.unmount()
    }
  })

  it('keeps verified filters after an export timeout and retries without a partial download', async () => {
    const w = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    try {
      await flushPromises()
      await w.get('input[placeholder="Contoh: 2401"]').setValue('S-RETRY')
      await w.get('form[aria-label="Filter laporan"]').trigger('submit')
      await flushPromises()
      const failed = new Error('transfer interrupted')
      const full = new Blob(['synthetic complete report'])
      api.downloadAttendanceReport
        .mockRejectedValueOnce(failed)
        .mockResolvedValueOnce({ blob: full, filename: 'retry-fixture.csv' })
      await w.get('[data-testid="export-csv"]').trigger('click')
      await flushPromises()
      expect(w.get('[role="alert"]').text()).toContain('Ekspor belum dapat disiapkan')
      expect(w.get('[data-testid="export-csv"]').attributes('disabled')).toBeUndefined()
      expect(saveFile).not.toHaveBeenCalled()
      expect(api.getAttendanceReportSummary).toHaveBeenCalledTimes(2)
      await w.get('[data-testid="export-csv"]').trigger('click')
      await flushPromises()
      expect(api.downloadAttendanceReport.mock.calls[0]).toEqual(
        api.downloadAttendanceReport.mock.calls[1],
      )
      expect(api.downloadAttendanceReport.mock.calls[1][0]).toMatchObject({
        student_number: 'S-RETRY',
      })
      expect(saveFile).toHaveBeenCalledExactlyOnceWith(full, 'retry-fixture.csv')
    } finally {
      w.unmount()
    }
  })

  it.each([
    { format: 'csv', fails: false },
    { format: 'xlsx', fails: true },
  ] as const)(
    'keeps the original $format scope across filter changes (failure: $fails)',
    async ({ format, fails }) => {
      const w = mount(ReportsView, { global: { plugins: [staffPinia()] } })
      try {
        await flushPromises()
        const studentNumber = w.get('input[placeholder="Contoh: 2401"]')
        const form = w.get('form[aria-label="Filter laporan"]')
        const [startDate, endDate] = w.findAll('input[type="date"]')
        const attendanceStatus = w
          .findAll('select')
          .find((select) => select.find('option[value="late"]').exists())!
        await startDate.setValue('2026-09-01')
        await endDate.setValue('2026-09-30')
        await studentNumber.setValue('S-EXPORT-A')
        await attendanceStatus.setValue('late')
        await form.trigger('submit')
        await flushPromises()

        const blob = new Blob(['synthetic complete report'])
        const filename = `fixture.${format}`
        let complete!: () => void
        api.downloadAttendanceReport.mockReturnValueOnce(
          new Promise((resolve, reject) => {
            complete = () =>
              fails ? reject(new Error('transfer interrupted')) : resolve({ blob, filename })
          }),
        )
        await w.get(`[data-testid="export-${format}"]`).trigger('click')
        const feedback = w.get('[data-testid="report-export-status"]')
        const originalScope = `${format.toUpperCase()} (2026-09-01 s.d. 2026-09-30 (WIB) · NIS/NISN: S-EXPORT-A · Status: Terlambat)`
        expect(feedback.text()).toContain(`Sedang menyiapkan ${originalScope}`)

        await studentNumber.setValue('S-EXPORT-B')
        await attendanceStatus.setValue('present')
        await form.trigger('submit')
        await flushPromises()
        expect(api.listAttendanceReportRows).toHaveBeenLastCalledWith(
          expect.objectContaining({ student_number: 'S-EXPORT-B', status: 'present' }),
        )
        expect(feedback.text()).toContain(originalScope)
        expect(feedback.text()).not.toContain('S-EXPORT-B')
        expect(saveFile).not.toHaveBeenCalled()

        complete()
        await flushPromises()
        if (fails) {
          const error = w.get('[role="alert"]').text()
          expect(error).toContain(originalScope)
          expect(error).not.toContain('S-EXPORT-B')
          expect(feedback.text()).toBe('')
          expect(saveFile).not.toHaveBeenCalled()
        } else {
          expect(feedback.text()).toContain(`Unduhan ${originalScope} dikirim ke browser.`)
          expect(feedback.text()).not.toContain('S-EXPORT-B')
          expect(saveFile).toHaveBeenCalledExactlyOnceWith(blob, filename)
        }
        expect(api.downloadAttendanceReport).toHaveBeenCalledExactlyOnceWith(
          expect.objectContaining({
            starts_on: '2026-09-01',
            ends_on: '2026-09-30',
            timezone_name: 'Asia/Jakarta',
            student_number: 'S-EXPORT-A',
            status: 'late',
          }),
          format,
        )
        expect(w.get('[data-testid="export-csv"]').attributes('disabled')).toBeUndefined()
      } finally {
        w.unmount()
      }
    },
  )

  it('blocks both downloads while newly applied filter rows are pending and after a failed read', async () => {
    const w = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    try {
      await flushPromises()
      type Rows = { items: ReturnType<typeof reportRow>[]; pagination: { total: number } }
      let failRows!: (reason: Error) => void
      api.listAttendanceReportRows.mockReturnValueOnce(
        new Promise<Rows>((_, reject) => (failRows = reject)),
      )
      await w.get('input[placeholder="Contoh: 2401"]').setValue('S-003')
      await w.get('form[aria-label="Filter laporan"]').trigger('submit')
      await flushPromises()
      for (const format of ['csv', 'xlsx']) {
        expect(w.get(`[data-testid="export-${format}"]`).attributes('disabled')).toBeDefined()
      }
      expect(w.get('#reports-export-scope').text()).toContain('Tunggu hasil filter')
      failRows(new Error('report query failed'))
      await flushPromises()
      expect(w.get('[data-testid="export-csv"]').attributes('disabled')).toBeDefined()
      expect(api.downloadAttendanceReport).not.toHaveBeenCalled()
      const blob = new Blob(['synthetic report'])
      api.downloadAttendanceReport.mockResolvedValueOnce({ blob, filename: 'fixture.csv' })
      await w.get('form[aria-label="Filter laporan"]').trigger('submit')
      await flushPromises()
      await w.get('[data-testid="export-csv"]').trigger('click')
      await flushPromises()
      expect(api.downloadAttendanceReport).toHaveBeenCalledExactlyOnceWith(
        expect.objectContaining({ student_number: 'S-003', offset: 0 }),
        'csv',
      )
      expect(saveFile).toHaveBeenCalledExactlyOnceWith(blob, 'fixture.csv')
    } finally {
      w.unmount()
    }
  })
})

describe('report filter permissions', () => {
  it.each([
    [['reports_read'], false],
    [['reports_read', 'session_view'], false],
    [['reports_read', 'session_view', 'attendance_manual'], true],
    [['reports_read', 'session_view', 'attendance_correct_closed'], true],
  ])(
    'offers the update link only with applicable attendance permissions (%j)',
    async (grants, show) => {
      api.getAttendanceReportSummary.mockResolvedValueOnce({ ...summary, absent_count: 1 })
      const wrapper = mount(ReportsView, {
        global: {
          plugins: [staffPinia(['LABORANT'], grants)],
          stubs: { RouterLink: RouterLinkStub },
        },
      })
      await flushPromises()
      expect(wrapper.text().includes('Perbarui di Sesi Presensi')).toBe(show)
      expect(wrapper.get('[role="note"]').text()).toContain('1 catatan berstatus absen')
      expect(wrapper.get('[role="note"]').text()).not.toContain('guru/aslab')
      wrapper.unmount()
    },
  )

  it('loads the report without querying other endpoints for reports-only laboran', async () => {
    const wrapper = mount(ReportsView, {
      global: { plugins: [staffPinia(['LABORANT'], ['reports_read'])] },
    })
    await flushPromises()
    expect(api.listSchedules).not.toHaveBeenCalled()
    expect(api.listAttendanceSessions).not.toHaveBeenCalled()
    expect(api.listAttendanceReportRows).toHaveBeenCalled()
    expect(wrapper.get('table').text()).toContain('Siswa Satu')
    expect(wrapper.get('[aria-label="Filter laporan"]').text()).not.toContain('Sesi Praktikum')
    expect(wrapper.text()).toContain('Pilihan filter mengikuti izin jadwal dan sesi')
    expect(wrapper.find('[data-testid="ews-panel"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it.each([
    { roles: ['ADMIN'], permissions: [] },
    { roles: ['LABORANT'], permissions: ['reports_read', 'ews_read'] },
  ])('shows the EWS link when permitted: $roles', async ({ roles, permissions }) => {
    const wrapper = mount(ReportsView, {
      global: {
        plugins: [staffPinia(roles, permissions)],
        stubs: { RouterLink: RouterLinkStub },
      },
    })
    await flushPromises()
    const panel = wrapper.get('[data-testid="ews-panel"]')
    expect(panel.getComponent(RouterLinkStub).props('to')).toBe('/app/ews')
    expect(panel.text()).toContain('Buka Peringatan Dini')
    wrapper.unmount()
  })

  it('keeps dates, rows and successful schedule options when session options fail', async () => {
    api.listSchedules.mockResolvedValueOnce({
      items: [
        {
          class_id: 'class-1',
          class_name: 'Kelas yang tersedia',
          laboratory_id: 'lab-1',
          laboratory_name: 'Lab yang tersedia',
        },
      ],
    })
    api.listAttendanceSessions.mockRejectedValueOnce(new Error('Sesi tidak tersedia'))
    const wrapper = mount(ReportsView, {
      global: {
        plugins: [staffPinia(['LABORANT'], ['reports_read', 'schedule_read', 'session_view'])],
      },
    })
    await flushPromises()
    expect(wrapper.get('table').text()).toContain('Siswa Satu')
    expect(wrapper.get('[aria-label="Filter laporan"]').text()).toContain('Kelas yang tersedia')
    expect(wrapper.text()).toContain('Pilihan sesi belum dapat dimuat')
    expect(wrapper.text()).not.toContain('Permintaan tidak dapat diproses')
    wrapper.unmount()
  })

  it('loads session options without requesting schedules when only session access is granted', async () => {
    const wrapper = mount(ReportsView, {
      global: { plugins: [staffPinia(['LABORANT'], ['reports_read', 'session_view'])] },
    })
    await flushPromises()
    expect(api.listAttendanceSessions).toHaveBeenCalled()
    expect(api.listSchedules).not.toHaveBeenCalled()
    expect(wrapper.get('[aria-label="Filter laporan"]').text()).toContain('Sesi Praktikum')
    expect(wrapper.get('[aria-label="Filter laporan"]').text()).not.toContain('Semua kelas')
    wrapper.unmount()
  })

  it('distinguishes report data failures from an actual empty result', async () => {
    api.listAttendanceReportRows.mockRejectedValueOnce(new Error('Gagal memuat data'))
    const wrapper = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    await flushPromises()
    expect(wrapper.get('table').text()).toContain('Laporan belum dapat dimuat')
    expect(wrapper.get('table').text()).not.toContain('Tidak ada data untuk filter ini')
    wrapper.unmount()
  })
})

it.each([0, 1])('rechecks the first report page when the results shrink to %s', async (total) => {
  api.getAttendanceReportSummary
    .mockReset()
    .mockResolvedValueOnce({ ...summary, total_rows: 21 })
    .mockResolvedValueOnce({ ...summary, total_rows: total })
  api.listAttendanceReportRows
    .mockReset()
    .mockResolvedValueOnce({ items: [reportRow(null)], pagination: { total: 21 } })
    .mockResolvedValueOnce({ items: [], pagination: { total } })
    .mockResolvedValueOnce({
      items: total ? [{ ...reportRow(null), student_name: 'Siswa Tersisa' }] : [],
      pagination: { total },
    })
  const wrapper = mount(ReportsView, { global: { plugins: [staffPinia()] } })
  try {
    await flushPromises()
    await wrapper.get('button[aria-label="Halaman 2"]').trigger('click')
    await flushPromises()
    const [applied, pageTwo, recovered] = api.listAttendanceReportRows.mock.calls.map(
      ([query]) => query,
    )
    expect(pageTwo).toEqual({ ...applied, offset: 20 })
    expect(wrapper.text().includes('Tidak ada data untuk filter ini')).toBe(total === 0)
    expect(recovered).toEqual(applied)
    expect(api.getAttendanceReportSummary).toHaveBeenCalledTimes(2)
    expect(api.getAttendanceReportSummary).toHaveBeenLastCalledWith(applied)
    expect(wrapper.text().includes('Siswa Tersisa')).toBe(total === 1)
  } finally {
    api.getAttendanceReportSummary.mockReset()
    api.listAttendanceReportRows.mockReset()
    wrapper.unmount()
  }
})

it('recovers report option catalogues independently without touching a report draft', async () => {
  api.listSchedules.mockRejectedValueOnce(new Error('Schedules offline'))
  api.listAttendanceSessions.mockRejectedValueOnce(new Error('Sessions offline'))
  const wrapper = mount(ReportsView, { global: { plugins: [staffPinia()] } })
  try {
    await flushPromises()
    const draft = wrapper.get<HTMLInputElement>('input[placeholder="Contoh: 2401"]')
    await draft.setValue('DRAFT-101')
    const selectWith = (label: string) =>
      wrapper.findAll('select').find((select) => select.text().includes(label))!
    expect(selectWith('Semua kelas').attributes('disabled')).toBeDefined()
    expect(selectWith('Semua sesi').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="retry-report-schedule-options"]').trigger('click')
    await flushPromises()
    expect(api.listSchedules).toHaveBeenCalledTimes(2)
    expect(api.listAttendanceSessions).toHaveBeenCalledTimes(1)
    expect(selectWith('Semua kelas').attributes('disabled')).toBeUndefined()
    expect(selectWith('Semua sesi').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="retry-report-session-options"]').trigger('click')
    await flushPromises()
    expect(api.listSchedules).toHaveBeenCalledTimes(2)
    expect(api.listAttendanceSessions).toHaveBeenCalledTimes(2)
    expect(selectWith('Semua sesi').attributes('disabled')).toBeUndefined()
    expect(draft.element.value).toBe('DRAFT-101')
    expect(api.getAttendanceReportSummary).toHaveBeenCalledTimes(1)
    expect(api.listAttendanceReportRows).toHaveBeenCalledTimes(1)
    expect(wrapper.get('[data-testid="export-csv"]').attributes('disabled')).toBeDefined()
    expect(api.downloadAttendanceReport).not.toHaveBeenCalled()
  } finally {
    wrapper.unmount()
  }
})
