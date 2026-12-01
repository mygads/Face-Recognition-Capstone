import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { useAuthStore } from '../stores/auth'
import ScheduleView from './ScheduleView.vue'

const api = vi.hoisted(() => ({
  listSchedules: vi.fn(),
  listClasses: vi.fn(),
  listLaboratories: vi.fn(),
  listScheduleTeachers: vi.fn(),
  createSchedule: vi.fn(),
  duplicateSchedule: vi.fn(),
  updateSchedule: vi.fn(),
  deleteSchedule: vi.fn(),
}))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    constructor(
      readonly status: number,
      readonly code: string,
      message: string,
      readonly details?: { field: string; message: string }[],
    ) {
      super(message)
    }
  },
  ...api,
}))

const schedule = {
  id: 'sch-1',
  subject: 'Praktikum Web',
  class_id: 'class-1',
  class_name: 'Kelas XII RPL 1',
  laboratory_id: 'lab-1',
  laboratory_name: 'Lab Komputer 1',
  teacher_user_id: 'teacher-1',
  teacher_name: 'Dewi Lestari',
  weekday: 4,
  start_time: '17:00:00',
  end_time: '20:00:00',
  timezone_name: 'Asia/Jakarta',
  effective_from: '2026-07-01',
  effective_through: null,
  is_active: true,
}

function addDays(date: string, days: number): string {
  const result = new Date(`${date}T00:00:00.000Z`)
  result.setUTCDate(result.getUTCDate() + days)
  return result.toISOString().slice(0, 10)
}

function router() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/app/schedules', name: 'schedules', component: { template: '<div />' } }],
  })
}

function piniaTeacher() {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    accessToken: 't',
    expiresAt: Date.now() + 60_000,
    account: {
      id: 'teacher-1',
      email: 'guru@sekolah.test',
      full_name: 'Dewi Lestari',
      roles: ['TEACHER'],
      must_change_password: false,
    },
  })
  return pinia
}

beforeEach(() => {
  vi.clearAllMocks()
  api.listSchedules.mockResolvedValue({
    items: [schedule],
    pagination: { total: 1, limit: 10, offset: 0 },
  })
  api.listClasses.mockResolvedValue({
    items: [
      { id: 'class-1', code: 'XII-RPL-1', name: 'Kelas XII RPL 1', academic_year: '2026/2027' },
    ],
    pagination: { total: 1, offset: 0, limit: 100 },
  })
  api.listLaboratories.mockResolvedValue({
    items: [
      { id: 'lab-1', code: 'LAB-RPL1', name: 'Lab Komputer 1' },
      { id: 'lab-2', code: 'LAB-FIS', name: 'Lab Fisika' },
    ],
    pagination: { total: 2, offset: 0, limit: 100 },
  })
  api.listScheduleTeachers.mockResolvedValue([
    { id: 'teacher-1', full_name: 'Dewi Lestari', opening_mode: 'automatic' },
  ])
  api.createSchedule.mockResolvedValue(schedule)
  api.duplicateSchedule.mockResolvedValue({
    source: schedule,
    duplicates: [
      { ...schedule, id: 'sch-2', subject: 'Pertemuan 2 - Praktikum Web' },
      { ...schedule, id: 'sch-3', subject: 'Pertemuan 3 - Praktikum Web' },
      { ...schedule, id: 'sch-4', subject: 'Pertemuan 4 - Praktikum Web' },
    ],
  })
  api.deleteSchedule.mockResolvedValue({ action: 'deleted', message: 'Jadwal dihapus permanen.' })
})

describe('schedule view (Stitch B02-09/10)', () => {
  it('menampilkan kartu jadwal guru dengan judul Jadwal Saya', async () => {
    const r = router()
    r.push('/app/schedules')
    await r.isReady()
    const wrapper = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    await flushPromises()
    expect(wrapper.text()).toContain('Jadwal Saya')
    expect(wrapper.text()).toContain('Praktikum Web')
    expect(wrapper.text()).toContain('Lab Komputer 1')
    wrapper.unmount()
  })

  it('menerapkan rentang minggu berjalan dan memperbarui filter hari secara langsung', async () => {
    const r = router()
    r.push('/app/schedules')
    await r.isReady()
    const wrapper = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    await flushPromises()

    const initialQuery = api.listSchedules.mock.calls.at(-1)?.[0] as Record<string, unknown>
    expect(initialQuery.starts_on).toEqual(expect.any(String))
    expect(initialQuery.ends_on).toEqual(expect.any(String))
    expect(
      (new Date(`${initialQuery.ends_on}T00:00:00Z`).getTime() -
        new Date(`${initialQuery.starts_on}T00:00:00Z`).getTime()) /
        86_400_000,
    ).toBe(6)

    await wrapper.get('select[aria-label="Filter hari"]').setValue('0')
    await flushPromises()
    const mondayQuery = api.listSchedules.mock.calls.at(-1)?.[0] as Record<string, unknown>
    expect(mondayQuery.weekday).toBe(0)
    expect(mondayQuery.starts_on).toBe(initialQuery.starts_on)
    expect(mondayQuery.ends_on).toBe(initialQuery.ends_on)

    await wrapper
      .findAll('button')
      .find((button) => button.text().trim() === 'Semua Jadwal')!
      .trigger('click')
    await flushPromises()
    const allQuery = api.listSchedules.mock.calls.at(-1)?.[0] as Record<string, unknown>
    expect(allQuery.starts_on).toBeUndefined()
    expect(allQuery.ends_on).toBeUndefined()
    wrapper.unmount()
  })

  it('mengabaikan hasil hari lama setelah filter status baru selesai', async () => {
    const r = router()
    await r.push('/app/schedules')
    const w = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    try {
      await flushPromises()
      type Response = { items: (typeof schedule)[]; pagination: { total: number } }
      let finishSlow!: (value: Response) => void
      api.listSchedules
        .mockReturnValueOnce(new Promise<Response>((resolve) => (finishSlow = resolve)))
        .mockResolvedValueOnce({
          items: [{ ...schedule, id: 'new-sched', subject: 'Jadwal terbaru', is_active: false }],
          pagination: { total: 1 },
        })
      await w.get('select[aria-label="Filter hari"]').setValue('0')
      await w.get('select[aria-label="Filter status"]').setValue('inactive')
      await flushPromises()
      expect(w.text()).toContain('Jadwal terbaru')
      finishSlow({
        items: [{ ...schedule, id: 'old-sched', subject: 'Jadwal hasil hari lama' }],
        pagination: { total: 11 },
      })
      await flushPromises()
      expect(w.text()).toContain('Jadwal terbaru')
      expect(w.text()).not.toContain('Jadwal hasil hari lama')
      expect(w.text()).not.toContain('Halaman 1 dari 2')
      expect((api.listSchedules.mock.calls[1][1] as AbortSignal).aborted).toBe(true)
    } finally {
      w.unmount()
    }
  })

  it('menyembunyikan kartu lama saat pencarian gagal dan mengulang pencarian yang sama', async () => {
    const r = router()
    await r.push('/app/schedules')
    const w = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    try {
      await flushPromises()
      expect(w.text()).toContain('Praktikum Web')
      api.listSchedules.mockRejectedValueOnce(new Error('fixture 503')).mockResolvedValueOnce({
        items: [{ ...schedule, id: 'result-sched', subject: 'Praktikum Kimia' }],
        pagination: { total: 1 },
      })
      await w.get('input[aria-label="Cari jadwal"]').setValue('kimia')
      await w.get('form[role="search"]').trigger('submit.prevent')
      await flushPromises()
      expect(w.get('[role="alert"]').text()).toContain('Jadwal belum dapat dimuat')
      expect(w.text()).not.toContain('Praktikum Web')
      expect(w.find('nav[aria-label="Navigasi halaman jadwal"]').exists()).toBe(false)
      await w.get('[data-testid="retry-schedule-list"]').trigger('click')
      await flushPromises()
      expect(api.listSchedules.mock.calls[2][0]).toEqual(api.listSchedules.mock.calls[1][0])
      expect(api.listSchedules.mock.calls[2][0]).toMatchObject({ search: 'kimia', offset: 0 })
      expect(w.text()).toContain('Praktikum Kimia')
      expect(w.find('[role="alert"]').exists()).toBe(false)
    } finally {
      w.unmount()
    }
  })

  it('menampilkan satu dialog saja saat detail beralih ke ubah atau hapus', async () => {
    const r = router()
    await r.push('/app/schedules')
    const w = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    await flushPromises()
    const detailButton = w.get('.st-schedule__actions button')
    expect(detailButton.get('[aria-hidden="true"]').text()).toBe('visibility')
    for (const action of ['Ubah Jadwal', 'Hapus Jadwal']) {
      await detailButton.trigger('click')
      await w
        .get('[role="dialog"]')
        .findAll('button')
        .find((b) => b.text().includes(action))!
        .trigger('click')
      expect(w.findAll('[role="dialog"]')).toHaveLength(1)
      expect(w.get('[role="dialog"]').text()).toContain(
        action === 'Ubah Jadwal' ? 'Ubah Jadwal Praktikum' : 'Hapus jadwal?',
      )
      await w.get('[role="dialog"] button[aria-label="Tutup"]').trigger('click')
      expect(w.find('[role="dialog"]').exists()).toBe(false)
    }
    w.unmount()
  })

  it('menghapus jadwal dari daftar setelah konfirmasi dan menampilkan hasilnya', async () => {
    const r = router()
    r.push('/app/schedules')
    await r.isReady()
    const wrapper = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    await flushPromises()
    api.listSchedules.mockResolvedValueOnce({
      items: [],
      pagination: { total: 0, limit: 10, offset: 0 },
    })

    await wrapper.get('[data-testid="delete-schedule-sch-1"]').trigger('click')
    expect(wrapper.text()).toContain('riwayat sesi')
    await wrapper.get('[data-testid="confirm-delete-schedule"]').trigger('click')
    await flushPromises()

    expect(api.deleteSchedule).toHaveBeenCalledWith('sch-1')
    expect(wrapper.text()).toContain('Jadwal dihapus permanen.')
    expect(wrapper.find('[data-testid="delete-schedule-sch-1"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('menunggu pilihan guru sebelum membuka form dan menetapkan guru akun yang terkunci', async () => {
    const teachers = [{ id: 'teacher-1', full_name: 'Dewi Lestari', opening_mode: 'automatic' }]
    let complete!: (value: typeof teachers) => void
    api.listScheduleTeachers.mockReturnValueOnce(
      new Promise<typeof teachers>((resolve) => (complete = resolve)),
    )
    const r = router()
    await r.push('/app/schedules')
    const wrapper = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    await flushPromises()
    const add = wrapper.findAll('button').find((button) => button.text().includes('Tambah Jadwal'))!
    expect(add.attributes('disabled')).toBeDefined()
    expect(add.attributes('aria-busy')).toBe('true')
    await add.trigger('click')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)

    complete(teachers)
    await flushPromises()
    expect(add.attributes('disabled')).toBeUndefined()
    await add.trigger('click')
    const dialog = wrapper.get('[role="dialog"]')
    const teacher = dialog.findAll('select').at(3)!
    expect(teacher.attributes('disabled')).toBeDefined()
    expect(teacher.element.value).toBe('teacher-1')
    wrapper.unmount()
  })

  it('makes active class and laboratory options on page 101 selectable', async () => {
    const makePage = (kind: string, offset: number) => {
      const ids = offset === 0 ? Array.from({ length: 100 }, (_, index) => index + 1) : [101]
      return {
        items: ids.map((id) => ({ id: `${kind}-${id}`, name: `${kind} ${id}`, code: `QA-${id}` })),
        pagination: { offset, limit: 100, total: 101 },
      }
    }
    api.listClasses.mockImplementation(async ({ offset }) => makePage('class', offset))
    api.listLaboratories.mockImplementation(async ({ offset }) => makePage('lab', offset))
    const r = router()
    await r.push('/app/schedules')
    const w = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    try {
      await flushPromises()
      await w
        .findAll('button')
        .find((button) => button.text().includes('Tambah Jadwal'))!
        .trigger('click')
      const form = w.get('[role="dialog"]')
      expect(form.find('option[value="class-101"]').exists()).toBe(true)
      expect(form.find('option[value="lab-101"]').exists()).toBe(true)
      const selects = form.findAll('select')
      await selects[0].setValue('class-101')
      await selects[2].setValue('lab-101')
      expect(selects[0].element.value).toBe('class-101')
      expect(selects[2].element.value).toBe('lab-101')
      const expected = [
        { limit: 100, offset: 0, is_active: true },
        { limit: 100, offset: 100, is_active: true },
      ]
      expect(api.listClasses.mock.calls.map(([query]) => query)).toEqual(expected)
      expect(api.listLaboratories.mock.calls.map(([query]) => query)).toEqual(expected)
      expect(api.createSchedule).not.toHaveBeenCalled()
    } finally {
      w.unmount()
    }
  })

  it('does not let users create or edit against a partial catalog and retries its reads', async () => {
    let fail = true
    api.listClasses.mockImplementation(async ({ offset }) => {
      if (offset && fail) throw new Error('Synthetic catalog page failed')
      return {
        items: (offset ? [101] : Array.from({ length: 100 }, (_, index) => index + 1)).map(
          (id) => ({
            id: `class-${id}`,
            code: `Q-${id}`,
            name: `Kelas ${id}`,
          }),
        ),
        pagination: { total: 101, offset, limit: 100 },
      }
    })
    const r = router()
    await r.push('/app/schedules')
    const w = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    try {
      await flushPromises()
      const add = w.findAll('button').find((button) => button.text().includes('Tambah Jadwal'))!
      const edit = w
        .findAll('.st-schedule__actions button')
        .find((button) => button.text().includes('Ubah'))!
      expect(w.get('[role="alert"]').text()).toContain('Pilihan jadwal belum dapat dimuat')
      expect(add.attributes('disabled')).toBeDefined()
      expect(edit.attributes('disabled')).toBeDefined()
      await edit.trigger('click')
      expect(w.find('[role="dialog"]').exists()).toBe(false)
      fail = false
      await w
        .findAll('button')
        .find((button) => button.text() === 'Muat ulang pilihan')!
        .trigger('click')
      await flushPromises()
      expect(w.find('[role="alert"]').exists()).toBe(false)
      expect(edit.attributes('disabled')).toBeUndefined()
      expect(api.listClasses.mock.calls.map(([query]) => query.offset)).toEqual([0, 100, 0, 100])
      await edit.trigger('click')
      expect(w.get('[role="dialog"]').find('option[value="class-101"]').exists()).toBe(true)
      expect(api.updateSchedule).not.toHaveBeenCalled()
    } finally {
      w.unmount()
    }
  })

  it('does not load editor catalogs for a read-only laborant', async () => {
    const pinia = piniaTeacher()
    const auth = useAuthStore(pinia)
    auth.$patch({
      account: { ...auth.account!, roles: ['LABORANT'], permissions: ['schedule_read'] },
    })
    const r = router()
    await r.push('/app/schedules')
    const w = mount(ScheduleView, { global: { plugins: [pinia, r] } })
    try {
      await flushPromises()
      expect(w.text()).toContain('Akses baca saja')
      expect(w.text()).toContain('Praktikum Web')
      expect(api.listClasses).not.toHaveBeenCalled()
      expect(api.listLaboratories).not.toHaveBeenCalled()
      expect(api.listScheduleTeachers).not.toHaveBeenCalled()
    } finally {
      w.unmount()
    }
  })

  it('menawarkan muat ulang jika data pilihan belum tersedia', async () => {
    api.listScheduleTeachers.mockRejectedValueOnce(new Error('Network'))
    const r = router()
    await r.push('/app/schedules')
    const wrapper = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    await flushPromises()
    const add = wrapper.findAll('button').find((button) => button.text().includes('Tambah Jadwal'))!
    expect(add.attributes('disabled')).toBeDefined()
    expect(wrapper.get('[role="alert"]').text()).toContain('Pilihan jadwal belum dapat dimuat')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Muat ulang pilihan')!
      .trigger('click')
    await flushPromises()
    expect(add.attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('menampilkan saran lab alternatif saat jadwal bertabrakan', async () => {
    api.createSchedule.mockRejectedValueOnce(
      new ApiError(
        409,
        'schedule_conflict',
        'Jadwal bertabrakan untuk kelas, laboratorium, atau guru pada waktu yang sama.',
      ),
    )
    const r = router()
    r.push('/app/schedules')
    await r.isReady()
    const wrapper = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((b) => b.text().includes('Tambah Jadwal'))!
      .trigger('click')
    await flushPromises()
    const dialog = wrapper.find('[role="dialog"]')
    const selects = dialog.findAll('select')
    await selects[0].setValue('class-1')
    await selects[2].setValue('lab-1')
    await wrapper.find('input[name="subject"]').setValue('Uji Konflik')
    const start = dialog.get<HTMLInputElement>('input[name="start_time"]')
    const effectiveFrom = dialog.get<HTMLInputElement>('input[name="effective_from"]')
    const [defaultTime, defaultDate] = [start.element.value, effectiveFrom.element.value]
    await start.setValue('')
    await effectiveFrom.setValue('')
    await dialog.get('#schedule-editor-form').trigger('submit')
    expect(wrapper.get('[role="alert"]').text()).toContain('Jam Mulai, Tanggal Mulai Berlaku')
    expect(api.createSchedule).not.toHaveBeenCalled()
    await start.setValue(defaultTime)
    await effectiveFrom.setValue(defaultDate)
    await dialog.get('#schedule-editor-form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('Jadwal bertabrakan')
    expect(wrapper.text()).toContain('Jika hanya laboratorium yang bentrok')
    const alt = wrapper.findAll('button').find((b) => b.text().includes('Pilih Lab Fisika'))
    expect(alt?.text()).toContain('Lab Fisika')
    await alt!.trigger('click')
    expect((wrapper.vm as unknown as { form: { laboratory_id: string } }).form.laboratory_id).toBe(
      'lab-2',
    )
    wrapper.unmount()
  })

  it('membuat beberapa salinan mingguan dan menampilkan hasilnya', async () => {
    const r = router()
    r.push('/app/schedules')
    await r.isReady()
    const wrapper = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    await flushPromises()

    await wrapper.get('[data-testid="duplicate-schedule-sch-1"]').trigger('click')
    const firstDateInput = wrapper.get('[data-testid="duplicate-start-date"]')
    const firstDate = firstDateInput.attributes('min')!
    await firstDateInput.setValue(firstDate)
    await wrapper.get('[data-testid="duplicate-weeks"]').setValue('3')
    expect(wrapper.text()).toContain('3 pertemuan akan dibuat')
    await wrapper.get('[data-testid="submit-schedule-duplicate"]').trigger('click')
    await flushPromises()

    expect(api.duplicateSchedule).toHaveBeenCalledWith('sch-1', {
      start_date: firstDate,
      additional_weeks: 3,
    })
    expect(api.duplicateSchedule).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain(
      '3 jadwal berhasil dibuat: Pertemuan 2 - Praktikum Web sampai Pertemuan 4 - Praktikum Web.',
    )
    expect(api.listSchedules).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('membuat salinan sampai tanggal akhir dan menghitung pertemuan yang masuk rentang', async () => {
    const r = router()
    r.push('/app/schedules')
    await r.isReady()
    const wrapper = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    await flushPromises()

    await wrapper.get('[data-testid="duplicate-schedule-sch-1"]').trigger('click')
    const firstDateInput = wrapper.get('[data-testid="duplicate-start-date"]')
    const firstDate = firstDateInput.attributes('min')!
    await firstDateInput.setValue(firstDate)
    await wrapper.get('input[type="radio"][value="through"]').setValue('through')
    const throughDate = addDays(firstDate, 14)
    await wrapper.get('[data-testid="duplicate-through-date"]').setValue(throughDate)
    expect(wrapper.text()).toContain('3 pertemuan akan dibuat')
    await wrapper.get('[data-testid="submit-schedule-duplicate"]').trigger('click')
    await flushPromises()

    expect(api.duplicateSchedule).toHaveBeenCalledWith('sch-1', {
      start_date: firstDate,
      through_date: throughDate,
    })
    wrapper.unmount()
  })

  const indeterminateResponses = [
    [
      'jaringan putus',
      () =>
        api.duplicateSchedule.mockRejectedValueOnce(
          new ApiError(0, 'network_error', 'Koneksi putus.'),
        ),
    ],
    [
      'waktu habis',
      () =>
        api.duplicateSchedule.mockRejectedValueOnce(
          new ApiError(408, 'request_timeout', 'Waktu habis.'),
        ),
    ],
    [
      'kegagalan server',
      () =>
        api.duplicateSchedule.mockRejectedValueOnce(
          new ApiError(500, 'internal_error', 'Kesalahan server.'),
        ),
    ],
    [
      'JSON rusak',
      () => api.duplicateSchedule.mockRejectedValueOnce(new SyntaxError('invalid JSON')),
    ],
    [
      'respons jumlah tidak lengkap',
      () =>
        api.duplicateSchedule.mockResolvedValueOnce({ source: schedule, duplicates: [schedule] }),
    ],
    [
      'respons isi tidak lengkap',
      () =>
        api.duplicateSchedule.mockResolvedValueOnce({
          source: schedule,
          duplicates: [schedule, { ...schedule, subject: ' ' }, schedule],
        }),
    ],
  ] as const

  it.each(indeterminateResponses)(
    'membekukan draf dan meminta verifikasi bila hasil salinan belum pasti: %s',
    async (_name, setResponse) => {
      const r = router()
      await r.push('/app/schedules')
      const w = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
      try {
        await flushPromises()
        setResponse()
        const submit = () => w.get('[data-testid="submit-schedule-duplicate"]')
        const form = () => w.get('#duplicate-schedule-form')
        const confirm = () => w.get<HTMLInputElement>('[data-testid="confirm-duplicate-not-saved"]')
        const date = () => w.get<HTMLInputElement>('[data-testid="duplicate-start-date"]')
        const weeks = () => w.get<HTMLInputElement>('[data-testid="duplicate-weeks"]')
        await w.get('[data-testid="duplicate-schedule-sch-1"]').trigger('click')
        await weeks().setValue('3')
        const first = date().element.value
        await submit().trigger('click')
        await flushPromises()

        expect(w.get('[role="alert"]').text()).toContain('Server mungkin sudah menyimpan salinan')
        expect(w.get('[role="alert"]').text()).toContain('di tab lain')
        expect(w.text()).not.toContain('jadwal berhasil dibuat')
        expect(w.text()).toContain('3 pertemuan akan dibuat')
        expect(date().element.disabled).toBe(true)
        expect(weeks().element.disabled).toBe(true)
        expect(w.get<HTMLFieldSetElement>('.st-duplicate-mode').element.disabled).toBe(true)
        expect(confirm().element.checked).toBe(false)
        expect(submit().attributes('disabled')).toBeDefined()
        await form().trigger('submit')
        expect(api.duplicateSchedule).toHaveBeenCalledTimes(1)

        await confirm().setValue(true)
        expect(date().element.disabled).toBe(true)
        expect(weeks().element.disabled).toBe(true)
        expect(submit().attributes('disabled')).toBeUndefined()
        expect(api.duplicateSchedule).toHaveBeenCalledTimes(1)

        await form().trigger('submit')
        await flushPromises()
        expect(api.duplicateSchedule.mock.calls).toEqual([
          ['sch-1', { start_date: first, additional_weeks: 3 }],
          ['sch-1', { start_date: first, additional_weeks: 3 }],
        ])
        expect(w.text()).toContain('3 jadwal berhasil dibuat')
        expect(w.find('#duplicate-schedule-form').exists()).toBe(false)
      } finally {
        w.unmount()
      }
    },
  )

  it('mempertahankan tanggal akhir yang dibekukan saat dialog dibuka ulang dan meminta verifikasi baru', async () => {
    const r = router()
    await r.push('/app/schedules')
    const w = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    try {
      await flushPromises()
      api.duplicateSchedule
        .mockRejectedValueOnce(new TypeError('network'))
        .mockRejectedValueOnce(new TypeError('network'))
      const duplicate = () => w.get('[data-testid="duplicate-schedule-sch-1"]')
      const confirm = () => w.get<HTMLInputElement>('[data-testid="confirm-duplicate-not-saved"]')
      const form = () => w.get('#duplicate-schedule-form')
      const through = () => w.get<HTMLInputElement>('[data-testid="duplicate-through-date"]')
      await duplicate().trigger('click')
      const first = w.get<HTMLInputElement>('[data-testid="duplicate-start-date"]').element.value
      const end = addDays(first, 14)
      await w.get('input[type="radio"][value="through"]').setValue('through')
      await through().setValue(end)
      await form().trigger('submit')
      await flushPromises()
      expect(through().element.disabled).toBe(true)
      await confirm().setValue(true)
      await w.get('[role="dialog"] button[aria-label="Tutup"]').trigger('click')
      await duplicate().trigger('click')
      expect(through().element.disabled).toBe(true)
      expect(through().element.value).toBe(end)
      expect(confirm().element.checked).toBe(false)
      await form().trigger('submit')
      expect(api.duplicateSchedule).toHaveBeenCalledTimes(1)

      await confirm().setValue(true)
      await form().trigger('submit')
      await flushPromises()
      expect(api.duplicateSchedule.mock.calls).toEqual([
        ['sch-1', { start_date: first, through_date: end }],
        ['sch-1', { start_date: first, through_date: end }],
      ])
      expect(confirm().element.checked).toBe(false)
      await form().trigger('submit')
      expect(api.duplicateSchedule).toHaveBeenCalledTimes(2)
    } finally {
      w.unmount()
    }
  })

  it('tetap menampilkan konflik resmi 409 dan mengizinkan perubahan draf', async () => {
    const r = router()
    await r.push('/app/schedules')
    const w = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    try {
      await flushPromises()
      api.duplicateSchedule.mockRejectedValueOnce(
        new ApiError(409, 'schedule_conflict', 'Pertemuan bertabrakan. Ganti tanggal.'),
      )
      await w.get('[data-testid="duplicate-schedule-sch-1"]').trigger('click')
      const weeks = w.get<HTMLInputElement>('[data-testid="duplicate-weeks"]')
      const date = w.get<HTMLInputElement>('[data-testid="duplicate-start-date"]')
      await weeks.setValue('3')
      await w.get('#duplicate-schedule-form').trigger('submit')
      await flushPromises()
      expect(w.get('[role="alert"]').text()).toBe('Pertemuan bertabrakan. Ganti tanggal.')
      expect(w.find('[data-testid="confirm-duplicate-not-saved"]').exists()).toBe(false)
      expect(weeks.element.disabled).toBe(false)
      expect(date.element.disabled).toBe(false)
      const newDate = addDays(date.element.value, 7)
      await date.setValue(newDate)
      expect(api.duplicateSchedule).toHaveBeenCalledTimes(1)
      await w.get('#duplicate-schedule-form').trigger('submit')
      await flushPromises()
      expect(api.duplicateSchedule).toHaveBeenLastCalledWith('sch-1', {
        start_date: newDate,
        additional_weeks: 3,
      })
      expect(w.text()).toContain('3 jadwal berhasil dibuat')
    } finally {
      w.unmount()
    }
  })
})

it.each([true, false])(
  'retries scoped teachers in the same draft (original teacher remains=%s)',
  async (stillEligible) => {
    const first = { id: 'teacher-1', full_name: 'Guru Satu' }
    const chosen = { id: 'teacher-2', full_name: 'Guru Dua' }
    api.listScheduleTeachers.mockResolvedValue([first, chosen])
    const pinia = piniaTeacher()
    const auth = useAuthStore(pinia)
    auth.$patch({
      account: {
        ...auth.account!,
        roles: ['LABORANT'],
        permissions: ['schedule_read', 'schedule_manage'],
      },
    })
    const r = router()
    await r.push('/app/schedules')
    const wrapper = mount(ScheduleView, { global: { plugins: [pinia, r] } })
    try {
      await flushPromises()
      await wrapper
        .findAll('button')
        .find((button) => button.text().includes('Tambah Jadwal'))!
        .trigger('click')
      const dialog = wrapper.get('[role="dialog"]')
      const selects = dialog.findAll('select')
      await selects[0].setValue('class-1')
      await selects[2].setValue('lab-1')
      const date = dialog.get<HTMLInputElement>('input[name="effective_from"]')
      await date.setValue('2026-12-01')
      await flushPromises()
      await selects[3].setValue(chosen.id)
      await dialog.get('input[name="subject"]').setValue('Praktikum yang belum disimpan')
      api.listScheduleTeachers.mockRejectedValueOnce(new Error('Network error'))
      await date.setValue('2026-12-02')
      await flushPromises()
      const form = dialog.get('#schedule-editor-form')
      await form.trigger('submit')
      await flushPromises()
      expect(api.createSchedule).not.toHaveBeenCalled()
      expect(api.updateSchedule).not.toHaveBeenCalled()
      api.listScheduleTeachers.mockResolvedValueOnce(stillEligible ? [first, chosen] : [first])
      await dialog.get('[data-testid="retry-scoped-teachers"]').trigger('click')
      await flushPromises()
      expect(api.listScheduleTeachers).toHaveBeenLastCalledWith({
        class_id: 'class-1',
        laboratory_id: 'lab-1',
        effective_on: '2026-12-02',
      })
      expect(selects[3].element.value).toBe(stillEligible ? chosen.id : '')
      expect(date.element.value).toBe('2026-12-02')
      expect(dialog.get<HTMLInputElement>('input[name="subject"]').element.value).toBe(
        'Praktikum yang belum disimpan',
      )
      if (!stillEligible) {
        await form.trigger('submit')
        await flushPromises()
      }
      expect(api.createSchedule).not.toHaveBeenCalled()
      expect(api.updateSchedule).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  },
)

it.each([
  ['2026-11-30T16:30:00Z', '2026-11-30', '0'],
  ['2026-11-30T17:30:00Z', '2026-12-01', '1'],
])(
  'defaults a new draft to the Jakarta calendar day at %s without changing an existing schedule',
  async (instant, day, weekdayIndex) => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(instant))
    const r = router()
    await r.push('/app/schedules')
    const wrapper = mount(ScheduleView, { global: { plugins: [piniaTeacher(), r] } })
    const effectiveFrom = () =>
      wrapper.get<HTMLInputElement>('input[name="effective_from"]').element.value
    const weekday = () =>
      wrapper
        .get('[role="dialog"]')
        .findAll<HTMLSelectElement>('select')
        .find((select) => select.text().includes('Senin'))?.element.value
    try {
      await flushPromises()
      await wrapper
        .findAll('button')
        .find((button) => button.text().includes('Tambah Jadwal'))!
        .trigger('click')
      expect(effectiveFrom()).toBe(day)
      expect(weekday()).toBe(weekdayIndex)
      await wrapper.get('[role="dialog"] button[aria-label="Tutup"]').trigger('click')
      await wrapper.get('.st-schedule__actions button').trigger('click')
      await wrapper
        .get('[role="dialog"]')
        .findAll('button')
        .find((button) => button.text() === 'Ubah Jadwal')!
        .trigger('click')
      expect(effectiveFrom()).toBe(schedule.effective_from)
      expect(weekday()).toBe(String(schedule.weekday))
      expect(api.createSchedule).not.toHaveBeenCalled()
      expect(api.updateSchedule).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  },
)
