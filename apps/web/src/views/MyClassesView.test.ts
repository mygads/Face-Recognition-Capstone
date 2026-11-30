import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import MyClassesView from './MyClassesView.vue'

const api = vi.hoisted(() => ({
  listMyClasses: vi.fn(),
  getMyClass: vi.fn(),
  listTeacherAssignments: vi.fn(),
  listClassLaboratories: vi.fn(),
  listLaboratories: vi.fn(),
  listSchedules: vi.fn(),
}))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  ...api,
}))

const kelas = {
  id: 'class-1',
  code: 'XI IPA 1',
  name: 'Kelas XI IPA 1',
  grade: 11,
  academic_year: '2026/2027',
  is_active: true,
}
const detail = {
  ...kelas,
  students: [
    { id: 's-1', student_number: '2401', full_name: 'Raka Pratama', is_active: true },
    { id: 's-2', student_number: '2402', full_name: 'Sinta Aulia', is_active: false },
  ],
}

function testRouter() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/app/my-classes', name: 'my-classes', component: { template: '<div />' } },
      { path: '/app/sessions', component: { template: '<div />' } },
      { path: '/app/reports', component: { template: '<div />' } },
      {
        path: '/app/my-classes/:classId',
        name: 'my-class-detail',
        component: { template: '<div />' },
      },
    ],
  })
  return router
}

async function readyRouter(path: string) {
  const router = testRouter()
  router.push(path)
  await router.isReady()
  return router
}

function piniaTeacher() {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    accessToken: 't',
    expiresAt: Date.now() + 60_000,
    account: {
      id: 'teacher-1',
      email: 'guru@sekolah.test',
      full_name: 'Bu Rani',
      roles: ['TEACHER'],
      must_change_password: false,
    },
  })
  return pinia
}

beforeEach(() => {
  vi.clearAllMocks()
  api.listMyClasses.mockResolvedValue({
    items: [kelas, { ...kelas, id: 'class-2', code: 'XI IPA 2' }],
    pagination: { total: 2 },
  })
  api.getMyClass.mockResolvedValue(detail)
  api.listSchedules.mockResolvedValue({
    items: [
      {
        class_id: 'class-1',
        laboratory_name: 'Lab IPA Contoh',
        subject: 'Praktikum IPA',
        weekday: 2,
        start_time: '09:00:00',
        end_time: '11:00:00',
      },
    ],
  })
  api.listTeacherAssignments.mockResolvedValue({
    items: [
      { class_id: 'class-1', starts_on: '2026-07-01', ends_on: '2027-06-30', is_substitute: false },
    ],
  })
})

describe('my classes view (Stitch B02-07/08)', () => {
  it('menampilkan kartu penugasan dengan jumlah siswa dan masa penugasan', async () => {
    const wrapper = mount(MyClassesView, {
      global: { plugins: [piniaTeacher(), await readyRouter('/app/my-classes')] },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('Kelas Saya')
    expect(wrapper.text()).toContain('Buka Daftar Siswa')
    expect(wrapper.text()).toContain('Aktif sampai 2027-06-30')
    expect(api.listMyClasses).toHaveBeenCalled()
    expect(api.listClassLaboratories).not.toHaveBeenCalled()
    expect(api.listLaboratories).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('Lab IPA Contoh')
    wrapper.unmount()
  })

  it('membuka roster baca dengan tabel siswa', async () => {
    const wrapper = mount(MyClassesView, {
      global: { plugins: [piniaTeacher(), await readyRouter('/app/my-classes/class-1')] },
    })
    await flushPromises()
    expect(api.getMyClass).toHaveBeenCalledWith('class-1', expect.any(AbortSignal))
    expect(wrapper.text()).toContain('Daftar Siswa')
    expect(wrapper.text()).toContain('Raka Pratama')
    expect(wrapper.text()).toContain('Terdaftar Aktif')
    expect(wrapper.text()).toContain('Mode Baca')
    const links = wrapper.findAll('a')
    expect(links.find((link) => link.text() === 'Buka Sesi Presensi')?.attributes('href')).toBe(
      '/app/sessions',
    )
    expect(links.find((link) => link.text() === 'Rekap Kehadiran Kelas')?.attributes('href')).toBe(
      '/app/reports?class_id=class-1',
    )
    const status = wrapper.get<HTMLSelectElement>('select[aria-label="Filter status"]')
    expect(status.element.selectedOptions[0]?.textContent).toBe('Semua Status')
    expect(wrapper.text()).toContain('Sinta Aulia')
    await status.setValue('active')
    expect(wrapper.text()).not.toContain('Sinta Aulia')
    wrapper.unmount()
  })
  it('loads a deep-linked roster without waiting for the assignment card list', async () => {
    api.listMyClasses.mockReturnValueOnce(new Promise(() => {}))
    const wrapper = mount(MyClassesView, {
      global: { plugins: [piniaTeacher(), await readyRouter('/app/my-classes/class-1')] },
    })
    try {
      await flushPromises()
      expect(wrapper.text()).toContain('Raka Pratama')
      expect(api.getMyClass).toHaveBeenCalledExactlyOnceWith('class-1', expect.any(AbortSignal))
    } finally {
      wrapper.unmount()
    }
  })

  it('does not let a late roster or prior roster filters overwrite the newly opened class', async () => {
    api.listMyClasses.mockResolvedValueOnce({ items: [], pagination: { total: 0 } })
    const router = await readyRouter('/app/my-classes')
    const wrapper = mount(MyClassesView, { global: { plugins: [piniaTeacher(), router] } })
    try {
      await flushPromises()
      const classTwo = {
        ...detail,
        id: 'class-2',
        code: 'XI IPA 2',
        students: [{ id: 'new', student_number: '501', full_name: 'Student New', is_active: true }],
      }
      api.getMyClass.mockResolvedValueOnce(detail)
      await router.push('/app/my-classes/class-1')
      await flushPromises()
      await wrapper.get('input[type="search"]').setValue('Raka')
      await wrapper.get('select[aria-label="Filter status"]').setValue('inactive')
      let deliverOld!: (value: typeof detail) => void
      api.getMyClass
        .mockReturnValueOnce(new Promise((resolve) => (deliverOld = resolve)))
        .mockResolvedValueOnce(classTwo)
      // Browser history can leave detail and reopen A, followed by a shortcut to B.
      await router.push('/app/my-classes')
      await router.push('/app/my-classes/class-1')
      await flushPromises()
      expect(wrapper.text()).not.toContain('Raka Pratama')
      await router.push('/app/my-classes/class-2')
      await flushPromises()
      expect(wrapper.text()).toContain('Student New')
      expect(wrapper.get<HTMLInputElement>('input[type="search"]').element.value).toBe('')
      expect(
        wrapper.get<HTMLSelectElement>('select[aria-label="Filter status"]').element.value,
      ).toBe('')
      deliverOld(detail)
      await flushPromises()
      expect(wrapper.text()).toContain('Daftar Siswa · XI IPA 2')
      expect(wrapper.text()).not.toContain('Raka Pratama')
      expect(
        (
          api.getMyClass.mock.calls.find(
            ([id], index) => id === 'class-1' && index === 1,
          )?.[1] as AbortSignal
        ).aborted,
      ).toBe(true)
    } finally {
      wrapper.unmount()
    }
  })

  it('retries only the current roster read after a temporary direct-link failure', async () => {
    api.listMyClasses.mockRejectedValueOnce(new Error('assignment metadata unavailable'))
    api.getMyClass
      .mockRejectedValueOnce(new Error('synthetic roster unavailable'))
      .mockResolvedValueOnce(detail)
    const w = mount(MyClassesView, {
      global: { plugins: [piniaTeacher(), await readyRouter('/app/my-classes/class-1')] },
    })
    try {
      await flushPromises()
      expect(w.get('[role="alert"]').text()).toContain('Daftar siswa belum dapat dimuat')
      expect(w.text()).not.toContain('Belum ada siswa terdaftar')
      await w.get('[data-testid="retry-my-class-roster"]').trigger('click')
      await flushPromises()
      expect(api.getMyClass.mock.calls.map(([id]) => id)).toEqual(['class-1', 'class-1'])
      expect(api.listMyClasses).toHaveBeenCalledTimes(1)
      expect(w.text()).toContain('Raka Pratama')
      expect(w.find('[role="alert"]').exists()).toBe(false)
    } finally {
      w.unmount()
    }
  })

  it('distinguishes an empty class from a search with no matches', async () => {
    api.getMyClass.mockResolvedValue({ ...detail, students: [] })
    const empty = mount(MyClassesView, {
      global: { plugins: [piniaTeacher(), await readyRouter('/app/my-classes/class-1')] },
    })
    await flushPromises()
    expect(empty.text()).toContain('Belum ada siswa terdaftar')
    expect(empty.text()).not.toContain('Ubah kata kunci atau filter status.')
    empty.unmount()

    api.getMyClass.mockResolvedValue(detail)
    const populated = mount(MyClassesView, {
      global: { plugins: [piniaTeacher(), await readyRouter('/app/my-classes/class-1')] },
    })
    await flushPromises()
    await populated.get('input[type="search"]').setValue('Tidak ditemukan')
    expect(populated.text()).toContain('Tidak ada siswa yang cocok')
    expect(populated.text()).toContain('Ubah kata kunci atau filter status.')
    populated.unmount()
  })
})

it('recovers the next assignments page without showing the previous page as current', async () => {
  const extra = { ...kelas, id: 'class-51', code: 'XI IPA 51', name: 'Kelas Lanjutan' }
  const first = Array.from({ length: 50 }, (_, index) => ({
    ...kelas,
    id: `class-${index + 1}`,
    code: `XI IPA ${index + 1}`,
  }))
  api.listMyClasses
    .mockResolvedValueOnce({ items: first, pagination: { total: 51 } })
    .mockRejectedValueOnce(new Error('Jaringan putus'))
    .mockResolvedValueOnce({ items: [extra], pagination: { total: 51 } })
  api.getMyClass.mockImplementation(async (id: string) => ({ ...detail, id }))
  const router = await readyRouter('/app/my-classes')
  const wrapper = mount(MyClassesView, { global: { plugins: [piniaTeacher(), router] } })
  try {
    await flushPromises()
    const next = () => wrapper.get('nav[aria-label="Navigasi halaman kelas"] button:last-child')
    await next().trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('Data kelas belum dapat dimuat')
    expect(wrapper.text()).not.toContain(kelas.code)
    expect(wrapper.text()).not.toContain('Belum ada kelas yang ditugaskan')
    await wrapper.get('[data-testid="retry-my-classes"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(extra.code)
    expect(wrapper.text()).toContain('51–51 dari 51 kelas')
    expect(next().attributes('disabled')).toBeDefined()
    expect(api.listMyClasses.mock.calls).toEqual([
      [{ limit: 50, offset: 0 }],
      [{ limit: 50, offset: 50 }],
      [{ limit: 50, offset: 50 }],
    ])
    expect(api.getMyClass.mock.calls.map(([id]) => id)).toEqual([
      ...first.map(({ id }) => id),
      extra.id,
    ])
  } finally {
    wrapper.unmount()
  }
})
