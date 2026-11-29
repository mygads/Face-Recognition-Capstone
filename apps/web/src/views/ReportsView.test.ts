import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import ReportsView from './ReportsView.vue'

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return { ...actual, useRoute: () => ({ query: {} }) }
})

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

  it('checks columns actually visible and keeps the last visible column enabled in the table', async () => {
    const wrapper = mount(ReportsView, { global: { plugins: [staffPinia()] } })
    await flushPromises()
    const boxes = wrapper.findAll<HTMLInputElement>('.st-coltoggle input[type="checkbox"]')
    expect(boxes).toHaveLength(10)
    expect(boxes.every((box) => box.element.checked)).toBe(true)
    for (const box of boxes.slice(0, -1)) await box.setValue(false)
    expect(wrapper.findAll('thead th').map((header) => header.text())).toEqual(['Waktu tercatat'])
    expect(boxes[9].element.disabled).toBe(true)
    await boxes[0].setValue(true)
    expect(wrapper.findAll('thead th').map((header) => header.text())).toEqual([
      'Waktu sesi',
      'Waktu tercatat',
    ])
    expect(boxes[9].element.disabled).toBe(false)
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
