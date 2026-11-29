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
    expect(api.getMyClass).toHaveBeenCalledWith('class-1')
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
