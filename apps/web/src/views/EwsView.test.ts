import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import EwsView from './EwsView.vue'

const api = vi.hoisted(() => ({
  createEwsFollowUp: vi.fn(),
  listAtRiskStudents: vi.fn(),
  listAttendanceReportRows: vi.fn(),
  listEwsFollowUps: vi.fn(),
  updateEwsFollowUp: vi.fn(),
}))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  ...api,
}))

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((yes, no) => {
    resolve = yes
    reject = no
  })
  return { promise, resolve, reject }
}

const student = (id: string, fullName: string) => ({
  student_id: id,
  student_number: 'NIS-' + id,
  full_name: fullName,
  class_name: 'Kelas Uji',
  absence_pct: 20,
  late_count: 3,
  absent_count: 2,
  total_sessions: 10,
})

const note = (id: string, text: string) => ({
  id,
  note: text,
  status: 'open',
  author_name: 'Petugas sintetis',
  created_at: '2026-11-01T12:45:00Z',
})

const trigger = (
  subject: string,
  status: 'late' | 'absent' = 'late',
  openedAt = '2026-11-01T12:45:00Z',
) => ({
  status,
  session_id: subject,
  subject,
  session_opened_at: openedAt,
  laboratory_name: 'Lab Uji',
  source: 'manual',
})

function mountFor(permissions: string[]) {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    account: {
      id: 'laboran-1',
      email: 'laboran@example.test',
      full_name: 'Laboran Uji',
      roles: ['LABORANT'],
      must_change_password: false,
      permissions,
    },
  })
  return mount(EwsView, { global: { plugins: [pinia], stubs: { RouterLink: true } } })
}

async function openRow(wrapper: VueWrapper, index: number) {
  await wrapper.findAll('[data-testid="ews-row"]')[index].get('button').trigger('click')
}

beforeEach(() => {
  vi.resetAllMocks()
  api.listAtRiskStudents.mockResolvedValue({
    items: [student('a', 'Siswa Alfa'), student('b', 'Siswa Beta')],
    pagination: { total: 2, limit: 20, offset: 0 },
    effective_window_days: 30,
    effective_absence_pct_threshold: 20,
    effective_late_count_threshold: 3,
  })
  api.listEwsFollowUps.mockResolvedValue([])
  api.listAttendanceReportRows.mockResolvedValue({ items: [] })
})

describe('EWS detail isolation', () => {
  it('does not fetch restricted session details for EWS-only accounts', async () => {
    api.listEwsFollowUps.mockResolvedValueOnce([note('a1', 'Catatan Alfa')])
    const wrapper = mountFor(['ews_read'])
    await flushPromises()
    await openRow(wrapper, 0)
    await flushPromises()

    const detail = wrapper.get('[data-testid="ews-detail"]')
    expect(api.listAttendanceReportRows).not.toHaveBeenCalled()
    expect(detail.text()).toContain('Rincian sesi membutuhkan izin Lihat Laporan.')
    expect(detail.text()).toContain('Catatan Alfa')
    expect(detail.text()).not.toContain('Tidak ada catatan absen atau terlambat')
    wrapper.unmount()
  })

  it('uses Indonesian labels for stored follow-up status codes', async () => {
    api.listEwsFollowUps.mockResolvedValueOnce([
      note('a1', 'Catatan terbuka'),
      { ...note('a2', 'Catatan lama'), status: 'done' },
    ])
    const wrapper = mountFor(['ews_read'])
    await flushPromises()
    await openRow(wrapper, 0)
    await flushPromises()
    const notes = wrapper.findAll('[data-testid="ews-note"]')
    expect(notes[0].text()).toContain('Terbuka')
    expect(notes[1].text()).toContain('Selesai')
    expect(notes[1].text()).not.toContain('done')
    wrapper.unmount()
  })

  it('clears old notes immediately and distinguishes failure from an empty result', async () => {
    api.listEwsFollowUps.mockResolvedValueOnce([note('a1', 'Catatan Alfa')])
    const betaNotes = deferred<unknown>()
    const betaSessions = deferred<unknown>()
    api.listEwsFollowUps.mockReturnValueOnce(betaNotes.promise)
    api.listAttendanceReportRows.mockImplementation(({ student_id, status }) => {
      if (student_id === 'b') return betaSessions.promise
      return Promise.resolve({ items: status === 'late' ? [trigger('Sesi Alfa')] : [] })
    })
    const wrapper = mountFor(['ews_read', 'reports_read'])
    await flushPromises()
    await openRow(wrapper, 0)
    await flushPromises()
    expect(wrapper.text()).toContain('Catatan Alfa')
    expect(wrapper.text()).toContain('Sesi Alfa')

    await openRow(wrapper, 1)
    const detail = wrapper.get('[data-testid="ews-detail"]')
    expect(detail.text()).toContain('Siswa Beta')
    expect(detail.text()).not.toContain('Catatan Alfa')
    expect(detail.text()).not.toContain('Sesi Alfa')
    expect(detail.text()).toContain('Memuat tindak lanjut')
    betaNotes.reject(new Error('Catatan gagal'))
    betaSessions.resolve({ items: [] })
    await flushPromises()
    expect(detail.text()).toContain('Riwayat tindak lanjut belum dapat dimuat.')
    expect(detail.text()).toContain('Tidak ada catatan absen atau terlambat')
    expect(detail.text()).not.toContain('Belum ada catatan tindak lanjut.')
    wrapper.unmount()
  })

  it('discards late results and their errors when the selection changes', async () => {
    const alphaNotes = deferred<unknown>()
    const alphaSessions = deferred<unknown>()
    api.listEwsFollowUps
      .mockReturnValueOnce(alphaNotes.promise)
      .mockResolvedValueOnce([note('b1', 'Catatan Beta')])
    api.listAttendanceReportRows.mockImplementation(({ student_id }) =>
      student_id === 'a' ? alphaSessions.promise : Promise.reject(new Error('Rincian Beta gagal')),
    )
    const wrapper = mountFor(['ews_read', 'reports_read'])
    await flushPromises()
    await openRow(wrapper, 0)
    await openRow(wrapper, 1)
    await flushPromises()
    const detail = wrapper.get('[data-testid="ews-detail"]')
    expect(detail.text()).toContain('Catatan Beta')
    expect(detail.text()).toContain('Rincian sesi belum dapat dimuat.')
    alphaNotes.resolve([note('a1', 'Catatan Alfa terlambat')])
    alphaSessions.resolve({ items: [trigger('Sesi Alfa terlambat')] })
    await flushPromises()
    expect(detail.text()).toContain('Catatan Beta')
    expect(detail.text()).toContain('Rincian sesi belum dapat dimuat.')
    expect(detail.text()).not.toContain('Alfa terlambat')
    wrapper.unmount()
  })

  it('does not refresh or modify the newly selected student after an earlier save', async () => {
    const save = deferred<unknown>()
    api.createEwsFollowUp.mockReturnValueOnce(save.promise)
    const wrapper = mountFor(['ews_read', 'ews_follow_up'])
    await flushPromises()
    await openRow(wrapper, 0)
    await flushPromises()
    await wrapper.get('[data-testid="ews-note-input"]').setValue('Draft untuk Alfa')
    await wrapper.get('form').trigger('submit.prevent')
    expect(api.createEwsFollowUp).toHaveBeenCalledWith('a', 'Draft untuk Alfa')

    await openRow(wrapper, 1)
    await flushPromises()
    const betaInput = wrapper.get<HTMLTextAreaElement>('[data-testid="ews-note-input"]')
    await betaInput.setValue('Draft untuk Beta')
    save.resolve(undefined)
    await flushPromises()
    expect(betaInput.element.value).toBe('Draft untuk Beta')
    expect(api.listEwsFollowUps.mock.calls.map(([id]) => id)).toEqual(['a', 'b'])
    expect(wrapper.get('[data-testid="ews-detail"]').text()).not.toContain('tersimpan')
    wrapper.unmount()
  })

  it('filters before pagination, merges the five newest triggers, and uses Jakarta dates', async () => {
    vi.setSystemTime(new Date('2026-11-15T18:00:00Z'))
    try {
      api.listAttendanceReportRows.mockImplementation(({ status }) =>
        Promise.resolve({
          items: (status === 'absent' ? [12, 10, 8, 6, 4] : [13, 11, 9, 7, 5]).map((day) =>
            trigger(`Sesi ${day}`, status, `2026-11-${String(day).padStart(2, '0')}T00:00:00Z`),
          ),
        }),
      )
      const wrapper = mountFor(['ews_read', 'reports_read'])
      await flushPromises()
      await openRow(wrapper, 0)
      await flushPromises()
      const query = {
        student_id: 'a',
        starts_on: '2026-10-17',
        ends_on: '2026-11-16',
        timezone_name: 'Asia/Jakarta',
        limit: 5,
      }
      expect(api.listAttendanceReportRows.mock.calls).toEqual([
        [{ ...query, status: 'absent' }],
        [{ ...query, status: 'late' }],
      ])
      expect(
        wrapper.findAll('.st-ewslist__item .st-listrow__title').map((row) => row.text()),
      ).toEqual(['Sesi 13', 'Sesi 12', 'Sesi 11', 'Sesi 10', 'Sesi 9'])
      expect(wrapper.text()).toContain('≥ 3 sesi')
      expect(wrapper.text()).toContain('≥ 20%')
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })
})
