import { flushPromises, mount, RouterLinkStub, type VueWrapper } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { ApiError } from '../api/client'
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
  return mount(EwsView, { global: { plugins: [pinia], stubs: { RouterLink: RouterLinkStub } } })
}

async function openRow(wrapper: VueWrapper, index: number) {
  await wrapper.findAll('[data-testid="ews-row"]')[index].get('button').trigger('click')
}

beforeEach(() => {
  vi.resetAllMocks()
  api.listAtRiskStudents.mockResolvedValue({
    items: [student('a', 'Siswa Alfa'), student('b', 'Siswa Beta')],
    pagination: { total: 2, limit: 20, offset: 0 },
    generated_at: '2026-11-15T18:00:00Z',
    effective_window_days: 30,
    effective_absence_pct_threshold: 20,
    effective_late_count_threshold: 3,
  })
  api.listEwsFollowUps.mockResolvedValue([])
  api.listAttendanceReportRows.mockResolvedValue({ items: [] })
})

describe('EWS detail isolation', () => {
  it('recovers an initially failed watchlist without reloading the browser', async () => {
    api.listAtRiskStudents.mockRejectedValueOnce(new Error('Temporary read failure'))
    const wrapper = mountFor(['ews_read'])
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('Peringatan dini belum dapat dimuat')
      expect(wrapper.text()).not.toContain('Belum ada siswa yang perlu perhatian')
      await wrapper.get('[data-testid="reload-ews-watchlist"]').trigger('click')
      await flushPromises()
      expect(api.listAtRiskStudents.mock.calls).toEqual([
        [{ limit: 20, offset: 0 }],
        [{ limit: 20, offset: 0 }],
      ])
      expect(wrapper.findAll('[data-testid="ews-row"]')).toHaveLength(2)
      expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('retries the failed page, keeping last successful rows and disabling detail during the read', async () => {
    const original = await api.listAtRiskStudents()
    api.listAtRiskStudents.mockReset()
    const retry = deferred<unknown>()
    api.listAtRiskStudents
      .mockResolvedValueOnce({ ...original, pagination: { total: 21, limit: 20, offset: 0 } })
      .mockRejectedValueOnce(new Error('Page two failed'))
      .mockReturnValueOnce(retry.promise)
    const wrapper = mountFor(['ews_read'])
    try {
      await flushPromises()
      await wrapper.get('[aria-label="Halaman 2"]').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('Halaman 2 belum dapat dimuat')
      expect(wrapper.get('[aria-current="page"]').text()).toBe('1')
      await wrapper.get('[data-testid="reload-ews-watchlist"]').trigger('click')
      expect(
        wrapper.findAll('[data-testid="ews-row"]')[0].get('button').attributes('disabled'),
      ).toBeDefined()
      retry.resolve({
        ...original,
        items: [student('c', 'Siswa Gamma')],
        pagination: { total: 21, limit: 20, offset: 20 },
      })
      await flushPromises()
      expect(api.listAtRiskStudents.mock.calls.map(([query]) => query.offset)).toEqual([0, 20, 20])
      expect(wrapper.get('[aria-current="page"]').text()).toBe('2')
      expect(wrapper.text()).toContain('Siswa Gamma')
    } finally {
      wrapper.unmount()
    }
  })

  it('retries only the failed drawer reads and discards their completion after close', async () => {
    const lateNotes = deferred<unknown>()
    api.listEwsFollowUps
      .mockRejectedValueOnce(new Error('Temporary note read failure'))
      .mockReturnValueOnce(lateNotes.promise)
      .mockResolvedValueOnce([note('b1', 'Catatan untuk Beta')])
    api.listAttendanceReportRows
      .mockRejectedValueOnce(new Error('Temporary report read failure'))
      .mockResolvedValue({ items: [trigger('Sesi ditemukan')] })
    const wrapper = mountFor(['ews_read', 'reports_read', 'ews_follow_up'])
    try {
      await flushPromises()
      await openRow(wrapper, 0)
      await flushPromises()
      await wrapper.get('[data-testid="ews-note-input"]').setValue('Belum kirim')
      expect(wrapper.get('[data-testid="ews-note-save"]').attributes('disabled')).toBeDefined()
      await wrapper.get('form').trigger('submit.prevent')
      expect(api.createEwsFollowUp).not.toHaveBeenCalled()
      await wrapper.get('[data-testid="retry-ews-triggers"]').trigger('click')
      await flushPromises()
      expect(wrapper.get('[data-testid="ews-detail"]').text()).toContain('Sesi ditemukan')
      expect(api.listEwsFollowUps.mock.calls.map(([id]) => id)).toEqual(['a'])
      await wrapper.get('[data-testid="retry-ews-notes"]').trigger('click')
      expect(api.listEwsFollowUps.mock.calls.map(([id]) => id)).toEqual(['a', 'a'])
      expect(api.listAttendanceReportRows).toHaveBeenCalledTimes(4)
      await wrapper.get('.st-drawer__close').trigger('click')
      await openRow(wrapper, 1)
      lateNotes.resolve([note('a1', 'Catatan Alpha terlambat')])
      await flushPromises()
      expect(wrapper.get('[data-testid="ews-detail"]').text()).toContain('Catatan untuk Beta')
      expect(wrapper.text()).not.toContain('Catatan Alpha terlambat')
      expect(api.createEwsFollowUp).not.toHaveBeenCalled()
      expect(api.updateEwsFollowUp).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('a failed post-save read can be retried without submitting the note again', async () => {
    api.createEwsFollowUp.mockResolvedValueOnce({})
    api.listEwsFollowUps
      .mockResolvedValueOnce([])
      .mockRejectedValueOnce(new Error('Read after save failed'))
      .mockResolvedValueOnce([note('a1', 'Catatan tersimpan')])
    const wrapper = mountFor(['ews_read', 'ews_follow_up'])
    try {
      await flushPromises()
      await openRow(wrapper, 0)
      await flushPromises()
      await wrapper.get('[data-testid="ews-note-input"]').setValue('Catatan tersimpan')
      await wrapper.get('form').trigger('submit.prevent')
      await flushPromises()
      expect(wrapper.text()).toContain('Catatan tindak lanjut tersimpan.')
      await wrapper.get('[data-testid="retry-ews-notes"]').trigger('click')
      await flushPromises()
      expect(wrapper.findAll('[data-testid="ews-note"]')).toHaveLength(1)
      expect(api.createEwsFollowUp).toHaveBeenCalledExactlyOnceWith('a', 'Catatan tersimpan')
      expect(api.listEwsFollowUps.mock.calls.map(([id]) => id)).toEqual(['a', 'a', 'a'])
    } finally {
      wrapper.unmount()
    }
  })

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

  it('shows an unavailable trigger period instead of querying an unrelated day', async () => {
    const snapshot = await api.listAtRiskStudents()
    api.listAtRiskStudents.mockResolvedValueOnce({ ...snapshot, generated_at: 'invalid' })
    const wrapper = mountFor(['ews_read', 'reports_read'])
    try {
      await flushPromises()
      await openRow(wrapper, 0)
      await flushPromises()
      expect(wrapper.get('[data-testid="ews-detail"]').text()).toContain(
        'Waktu daftar pantauan belum tersedia',
      )
      expect(api.listAttendanceReportRows).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('filters before pagination and uses the server watchlist day in Jakarta, not the device clock', async () => {
    vi.setSystemTime(new Date('2026-12-02T03:00:00Z'))
    try {
      api.listAttendanceReportRows.mockImplementation(({ status }) =>
        Promise.resolve({
          items: (status === 'absent' ? [12, 10, 8, 6, 4] : [13, 11, 9, 7, 5]).map((day) =>
            trigger(`Sesi ${day}`, status, `2026-11-${String(day).padStart(2, '0')}T17:05:00Z`),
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
        opened_through: '2026-11-15T18:00:00.000Z',
        timezone_name: 'Asia/Jakarta',
        limit: 5,
      }
      expect(api.listAttendanceReportRows.mock.calls).toEqual([
        [{ ...query, status: 'absent', closed_through: '2026-11-15T18:00:00.000Z' }],
        [{ ...query, status: 'late' }],
      ])
      expect(
        wrapper.findAll('.st-ewslist__item .st-listrow__title').map((row) => row.text()),
      ).toEqual(['Sesi 13', 'Sesi 12', 'Sesi 11', 'Sesi 10', 'Sesi 9'])
      expect(wrapper.text()).toContain('00.05')
      expect(wrapper.text()).toContain('Sesi terkait pemicu EWS (WIB)')
      expect(wrapper.text()).toContain('≥ 3 sesi')
      expect(wrapper.text()).toContain('≥ 20%')
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })
})

it.each([false, true])(
  'keeps a literal student number in the reports link (follow-up=%s)',
  async (followUp) => {
    const original = await api.listAtRiskStudents()
    api.listAtRiskStudents.mockResolvedValueOnce({
      ...original,
      items: [{ ...student('a', 'Siswa Sintetis'), student_number: 'LAB+01' }],
    })
    const wrapper = mountFor(['ews_read', 'reports_read', ...(followUp ? ['ews_follow_up'] : [])])
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/app/reports', component: { template: '<div />' } }],
    })
    try {
      await flushPromises()
      await openRow(wrapper, 0)
      await flushPromises()
      const link = wrapper.get('[data-testid="ews-detail"]').getComponent(RouterLinkStub)
      expect(link.text()).toBe('Lihat Laporan Siswa')
      const resolved = router.resolve(link.props('to'))
      expect(router.resolve(resolved.fullPath).query).toEqual({ student_number: 'LAB+01' })
    } finally {
      wrapper.unmount()
    }
  },
)

it('requires a history read and explicit user choice after an uncertain note creation', async () => {
  api.createEwsFollowUp.mockRejectedValueOnce(new TypeError('Connection closed after commit'))
  const wrapper = mountFor(['ews_read', 'ews_follow_up'])
  try {
    await flushPromises()
    await openRow(wrapper, 0)
    await flushPromises()
    const input = wrapper.get<HTMLTextAreaElement>('[data-testid="ews-note-input"]')
    const form = wrapper.get('form:has([data-testid="ews-note-input"])')
    await input.setValue('Catatan sintetis disimpan')
    await form.trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('Catatan mungkin sudah tersimpan')
    expect(input.element.value).toBe('Catatan sintetis disimpan')
    expect(wrapper.get('[data-testid="ews-note-save"]').attributes('disabled')).toBeDefined()
    await form.trigger('submit')
    expect(api.createEwsFollowUp).toHaveBeenCalledTimes(1)
    api.listEwsFollowUps.mockRejectedValueOnce(new Error('History not available'))
    await wrapper.get('[data-testid="check-ews-note-after-unknown"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="allow-ews-note-resend"]').exists()).toBe(false)
    api.listEwsFollowUps.mockResolvedValueOnce([
      note('unknown-confirmed', 'Catatan sintetis disimpan'),
    ])
    await wrapper.get('[data-testid="retry-ews-notes"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="ews-note"]').text()).toContain('Catatan sintetis disimpan')
    expect(api.listEwsFollowUps).toHaveBeenCalledTimes(3)
    expect(api.createEwsFollowUp).toHaveBeenCalledTimes(1)
    await wrapper.get('[data-testid="allow-ews-note-resend"]').trigger('click')
    expect(api.createEwsFollowUp).toHaveBeenCalledTimes(1)
    api.createEwsFollowUp.mockResolvedValueOnce({})
    await form.trigger('submit')
    await flushPromises()
    expect(api.createEwsFollowUp).toHaveBeenCalledTimes(2)
  } finally {
    wrapper.unmount()
  }
})

it('allows ordinary correction of a definitively rejected note', async () => {
  api.createEwsFollowUp.mockRejectedValueOnce(
    Object.assign(new ApiError(422, 'empty_note', 'Catatan ditolak.'), { status: 422 }),
  )
  const wrapper = mountFor(['ews_read', 'ews_follow_up'])
  try {
    await flushPromises()
    await openRow(wrapper, 0)
    await flushPromises()
    const input = wrapper.get<HTMLInputElement>('[data-testid="ews-note-input"]')
    await input.setValue('Catatan sintetis ditolak')
    await wrapper.get('form:has([data-testid="ews-note-input"])').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).not.toContain('Catatan mungkin sudah tersimpan')
    expect(wrapper.get('[data-testid="ews-note-save"]').attributes('disabled')).toBeUndefined()
    expect(input.element.value).toBe('Catatan sintetis ditolak')
    expect(api.listEwsFollowUps).toHaveBeenCalledTimes(1)
  } finally {
    wrapper.unmount()
  }
})

it('keeps unfinished EWS creation and its uncertainty scoped to the selected student', async () => {
  const first = deferred<unknown>()
  api.createEwsFollowUp.mockReturnValueOnce(first.promise).mockResolvedValueOnce({})
  const wrapper = mountFor(['ews_read', 'ews_follow_up'])
  const input = () => wrapper.get<HTMLTextAreaElement>('[data-testid="ews-note-input"]')
  const submit = () => wrapper.get('form:has([data-testid="ews-note-input"])').trigger('submit')
  const close = () => wrapper.get('.st-drawer__close').trigger('click')
  try {
    await flushPromises()
    await openRow(wrapper, 0)
    await flushPromises()
    await input().setValue('Catatan untuk Alfa')
    await submit()
    expect(api.createEwsFollowUp).toHaveBeenCalledTimes(1)

    await close()
    await openRow(wrapper, 0)
    await flushPromises()
    expect(input().element.value).toBe('Catatan untuk Alfa')
    expect(wrapper.get('[data-testid="ews-note-save"]').attributes('disabled')).toBeDefined()
    await submit()
    expect(api.createEwsFollowUp).toHaveBeenCalledTimes(1)

    await close()
    await openRow(wrapper, 1)
    await flushPromises()
    expect(input().element.value).toBe('')
    await input().setValue('Catatan untuk Beta')
    await submit()
    await flushPromises()
    expect(api.createEwsFollowUp.mock.calls).toEqual([
      ['a', 'Catatan untuk Alfa'],
      ['b', 'Catatan untuk Beta'],
    ])
    first.reject(new TypeError('simulated transport after commit'))
    await flushPromises()
    expect(wrapper.text()).not.toContain('Catatan mungkin sudah tersimpan')

    await close()
    await openRow(wrapper, 0)
    await flushPromises()
    expect(input().element.value).toBe('Catatan untuk Alfa')
    expect(wrapper.text()).toContain('Catatan mungkin sudah tersimpan')
    expect(wrapper.find('[data-testid="allow-ews-note-resend"]').exists()).toBe(false)
    const reads = api.listEwsFollowUps.mock.calls.length
    await submit()
    await wrapper.get('[data-testid="check-ews-note-after-unknown"]').trigger('click')
    await flushPromises()
    expect(api.listEwsFollowUps.mock.calls.length).toBe(reads + 1)
    expect(api.listEwsFollowUps).toHaveBeenLastCalledWith('a')
    expect(api.createEwsFollowUp).toHaveBeenCalledTimes(2)
    expect(wrapper.find('[data-testid="allow-ews-note-resend"]').exists()).toBe(true)
  } finally {
    wrapper.unmount()
  }
})

it('supersedes a stale history read when an acknowledged save returns to the reopened drawer', async () => {
  const save = deferred<unknown>()
  const stale = deferred<unknown>()
  api.createEwsFollowUp.mockReturnValueOnce(save.promise)
  api.listEwsFollowUps
    .mockResolvedValueOnce([])
    .mockReturnValueOnce(stale.promise)
    .mockResolvedValueOnce([note('saved', 'Catatan sintetis')])
  const wrapper = mountFor(['ews_read', 'ews_follow_up'])
  try {
    await flushPromises()
    await openRow(wrapper, 0)
    await flushPromises()
    await wrapper.get('[data-testid="ews-note-input"]').setValue('Catatan sintetis')
    await wrapper.get('form:has([data-testid="ews-note-input"])').trigger('submit')
    await wrapper.get('.st-drawer__close').trigger('click')
    await openRow(wrapper, 0)
    save.resolve({})
    await flushPromises()
    expect(wrapper.text()).toContain('Catatan tindak lanjut tersimpan.')
    expect(wrapper.get('[data-testid="ews-note"]').text()).toContain('Catatan sintetis')
    stale.resolve([])
    await flushPromises()
    expect(wrapper.get('[data-testid="ews-note"]').text()).toContain('Catatan sintetis')
    expect(api.listEwsFollowUps.mock.calls.map(([student]) => student)).toEqual(['a', 'a', 'a'])
    expect(api.createEwsFollowUp).toHaveBeenCalledTimes(1)
  } finally {
    wrapper.unmount()
  }
})

it('restores the draft and ordinary rejection after reopening the same student', async () => {
  const save = deferred<unknown>()
  api.createEwsFollowUp.mockReturnValueOnce(save.promise)
  const wrapper = mountFor(['ews_read', 'ews_follow_up'])
  try {
    await flushPromises()
    await openRow(wrapper, 0)
    await flushPromises()
    await wrapper.get('[data-testid="ews-note-input"]').setValue('Perbaiki draf sintetis')
    await wrapper.get('form:has([data-testid="ews-note-input"])').trigger('submit')
    await wrapper.get('.st-drawer__close').trigger('click')
    save.reject(Object.assign(new ApiError(422, 'empty_note', 'Catatan ditolak.'), { status: 422 }))
    await flushPromises()
    await openRow(wrapper, 0)
    await flushPromises()
    expect(wrapper.get<HTMLTextAreaElement>('[data-testid="ews-note-input"]').element.value).toBe(
      'Perbaiki draf sintetis',
    )
    expect(wrapper.text()).not.toContain('Catatan mungkin sudah tersimpan')
    expect(wrapper.get('[data-testid="ews-note-save"]').attributes('disabled')).toBeUndefined()
    expect(api.createEwsFollowUp).toHaveBeenCalledTimes(1)
  } finally {
    wrapper.unmount()
  }
})
