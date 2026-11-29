import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import MasterDataView from './MasterDataView.vue'

const api = vi.hoisted(() => ({
  listStudents: vi.fn(),
  listClasses: vi.fn(),
  listLaboratories: vi.fn(),
  listDevices: vi.fn(),
  listClassTeachers: vi.fn(),
  listLabLaborants: vi.fn(),
  listClassLaboratories: vi.fn(),
  createStudent: vi.fn(),
  updateStudent: vi.fn(),
  deleteStudent: vi.fn(),
  createClass: vi.fn(),
  updateClass: vi.fn(),
  deleteClass: vi.fn(),
  createLaboratory: vi.fn(),
  updateLaboratory: vi.fn(),
  getStudent: vi.fn(),
  getClass: vi.fn(),
  getLaboratory: vi.fn(),
  enrollStudent: vi.fn(),
  moveStudentToClass: vi.fn(),
  removeStudentFromClass: vi.fn(),
  previewStudentImport: vi.fn(),
  commitStudentImport: vi.fn(),
  downloadStudentImportTemplate: vi.fn(),
  addClassLaboratory: vi.fn(),
  removeClassLaboratory: vi.fn(),
}))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  ...api,
}))

const student = {
  id: 'student-1',
  student_number: 'S-001',
  full_name: 'Synthetic Student',
  is_active: true,
  classes: [
    { id: 'class-1', code: 'XI IPA 1', name: 'Kelas XI IPA 1', academic_year: '2026/2027' },
  ],
}

const kelas = {
  id: 'class-1',
  code: 'XI IPA 1',
  name: 'Kelas XI IPA 1',
  grade: 11,
  academic_year: '2026/2027',
  homeroom_teacher_id: null,
  is_active: true,
}

const lab = {
  id: 'lab-1',
  code: 'LAB-KIM-01',
  name: 'Lab Kimia 1',
  location: 'Gedung Laboratorium Lt. 1',
  is_active: true,
}

function testRouter(initialPath = '/app/master-data/students') {
  return createRouter({
    history: createMemoryHistory(initialPath),
    routes: [
      {
        path: '/app/master-data/students',
        name: 'master-data-students',
        component: { template: '<div />' },
      },
      {
        path: '/app/master-data/classes',
        name: 'master-data-classes',
        component: { template: '<div />' },
      },
      {
        path: '/app/master-data/classes/:id',
        name: 'master-data-class-detail',
        component: { template: '<div />' },
      },
      {
        path: '/app/master-data/laboratories',
        name: 'master-data-laboratories',
        component: { template: '<div />' },
      },
      {
        path: '/app/master-data/laboratories/:id',
        name: 'master-data-laboratory-detail',
        component: { template: '<div />' },
      },
    ],
  })
}

function piniaWith(role: 'ADMIN' | 'TEACHER') {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    accessToken: 't',
    expiresAt: Date.now() + 60_000,
    account: {
      id: 'account-1',
      email: 'staff@example.test',
      full_name: 'Test Staff',
      roles: [role],
      must_change_password: false,
    },
  })
  return pinia
}

async function mountAt(path: string, role: 'ADMIN' | 'TEACHER' = 'ADMIN') {
  const router = testRouter(path)
  router.push(path)
  await router.isReady()
  const wrapper = mount(MasterDataView, { global: { plugins: [piniaWith(role), router] } })
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  vi.clearAllMocks()
  api.listStudents.mockResolvedValue({
    items: [student],
    pagination: { total: 1, limit: 10, offset: 0 },
  })
  api.listClasses.mockResolvedValue({
    items: [kelas],
    pagination: { total: 1, limit: 100, offset: 0 },
  })
  api.listLaboratories.mockResolvedValue({
    items: [lab],
    pagination: { total: 1, limit: 10, offset: 0 },
  })
  api.listDevices.mockResolvedValue({ items: [], pagination: { total: 0, limit: 100, offset: 0 } })
  api.listClassTeachers.mockResolvedValue({ items: [] })
  api.listLabLaborants.mockResolvedValue({ items: [] })
  api.listClassLaboratories.mockResolvedValue({ items: [] })
  api.addClassLaboratory.mockResolvedValue({ ok: true })
  api.removeClassLaboratory.mockResolvedValue({ ok: true })
  api.getStudent.mockResolvedValue({ ...student, classes: student.classes })
  api.getClass.mockResolvedValue({ ...kelas, students: [] })
  api.getLaboratory.mockResolvedValue(lab)
  api.createStudent.mockResolvedValue(student)
  api.deleteStudent.mockResolvedValue({ action: 'archived', message: 'Siswa diarsipkan.' })
  api.deleteClass.mockResolvedValue({ action: 'deleted', message: 'Data kelas dihapus permanen.' })
  api.moveStudentToClass.mockResolvedValue({})
  api.previewStudentImport.mockResolvedValue({
    total_rows: 1,
    valid_rows: 0,
    invalid_rows: 1,
    can_commit: false,
    rows: [
      {
        row_number: 2,
        student_number: 'S-900',
        full_name: '',
        class_code: 'UNKNOWN',
        valid: false,
        errors: ['Nama siswa wajib diisi.'],
      },
    ],
  })
})

describe('master data view (Stitch B02)', () => {
  it('menampilkan daftar siswa dengan kelas dan menyembunyikan aksi tulis dari guru', async () => {
    const { wrapper } = await mountAt('/app/master-data/students', 'TEACHER')
    expect(wrapper.text()).toContain('Synthetic Student')
    expect(wrapper.text()).toContain('S-001')
    expect(wrapper.text()).toContain('XI IPA 1')
    expect(api.listStudents).toHaveBeenCalledWith({
      limit: 10,
      offset: 0,
      search: undefined,
      is_active: undefined,
      class_id: undefined,
    })
    expect(wrapper.text()).not.toContain('Tambah Siswa')
    expect(wrapper.text()).not.toContain('Impor Siswa')
    wrapper.unmount()
  })

  it('mengarsipkan siswa setelah konfirmasi dan memuat ulang daftar', async () => {
    const { wrapper } = await mountAt('/app/master-data/students')
    await wrapper.get('[data-testid="delete-student-student-1"]').trigger('click')
    expect(wrapper.text()).toContain('acuan wajah aktif dicabut')
    await wrapper.get('[data-testid="confirm-delete-master-data"]').trigger('click')
    await flushPromises()

    expect(api.deleteStudent).toHaveBeenCalledWith('student-1')
    expect(wrapper.text()).toContain('Siswa diarsipkan.')
    expect(api.listStudents).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('menghapus kelas yang belum dipakai setelah konfirmasi', async () => {
    const { wrapper } = await mountAt('/app/master-data/classes')
    await wrapper.get('[data-testid="delete-class-class-1"]').trigger('click')
    await wrapper.get('[data-testid="confirm-delete-master-data"]').trigger('click')
    await flushPromises()

    expect(api.deleteClass).toHaveBeenCalledWith('class-1')
    expect(wrapper.text()).toContain('Data kelas dihapus permanen.')
    wrapper.unmount()
  })

  it('mengirim filter kelas yang baru dipilih sebelum memuat ulang daftar', async () => {
    const secondClass = {
      ...kelas,
      id: 'class-2',
      code: 'XII IPA 2',
      name: 'Kelas XII IPA 2',
      grade: 12,
    }
    api.listClasses.mockResolvedValue({
      items: [kelas, secondClass],
      pagination: { total: 2, limit: 100, offset: 0 },
    })
    const { wrapper } = await mountAt('/app/master-data/students')
    api.listStudents.mockClear()

    await wrapper.get('select[aria-label="Filter kelas"]').setValue('class-2')
    await flushPromises()

    expect(api.listStudents).toHaveBeenLastCalledWith({
      limit: 10,
      offset: 0,
      search: undefined,
      is_active: undefined,
      class_id: 'class-2',
    })
    wrapper.unmount()
  })

  it.each([
    ['students', 'Cari siswa', api.listStudents],
    ['classes', 'Cari kelas', api.listClasses],
  ] as const)('mereset pencarian tanpa filter lain pada %s', async (tab, label, apiList) => {
    const { wrapper } = await mountAt(`/app/master-data/${tab}`)
    const input = wrapper.get<HTMLInputElement>(`input[aria-label="${label}"]`)
    const findReset = () =>
      wrapper.findAll('button').find((button) => button.text().trim() === 'Reset')
    expect(findReset()).toBeUndefined()

    await input.setValue('  data tidak ditemukan  ')
    await wrapper.get('form[role="search"]').trigger('submit')
    await flushPromises()
    expect(apiList).toHaveBeenLastCalledWith(
      expect.objectContaining({ search: 'data tidak ditemukan', offset: 0 }),
    )

    // Clearing the draft with the native search-field X does not clear the applied query.
    await input.setValue('')
    expect(findReset()).toBeDefined()
    await findReset()!.trigger('click')
    await flushPromises()
    expect(input.element.value).toBe('')
    expect(apiList).toHaveBeenLastCalledWith(
      expect.objectContaining({ search: undefined, offset: 0 }),
    )
    expect(findReset()).toBeUndefined()
    wrapper.unmount()
  })

  it('shows a search-specific empty message when matching classes are absent', async () => {
    const { wrapper } = await mountAt('/app/master-data/classes')
    api.listClasses.mockResolvedValueOnce({
      items: [],
      pagination: { total: 0, limit: 10, offset: 0 },
    })
    await wrapper.get('input[aria-label="Cari kelas"]').setValue('Tidak ditemukan')
    await wrapper.get('form[role="search"]').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('Tidak ada kelas yang cocok')
    expect(wrapper.text()).toContain('Ubah kata kunci atau klik Reset.')
    wrapper.unmount()
  })

  it('menampilkan tingkat tersimpan dan mengirim perubahan tingkat kelas', async () => {
    const { wrapper } = await mountAt('/app/master-data/classes')
    await wrapper
      .findAll('button')
      .find((button) => button.text().trim() === 'Edit')!
      .trigger('click')
    await flushPromises()

    const grade = wrapper.get('select[aria-label="Tingkat kelas"]')
    expect((grade.element as HTMLSelectElement).value).toBe('11')
    await grade.setValue('12')
    await wrapper
      .findAll('button')
      .find((button) => button.text().trim() === 'Simpan')!
      .trigger('click')
    await flushPromises()

    expect(api.updateClass).toHaveBeenCalledWith('class-1', expect.objectContaining({ grade: 12 }))
    wrapper.unmount()
  })

  it('menonaktifkan perubahan siswa saat belum ada kelas serta memberi tautan untuk membuat kelas', async () => {
    api.listClasses.mockResolvedValue({
      items: [],
      pagination: { total: 0, limit: 100, offset: 0 },
    })
    const { wrapper, router } = await mountAt('/app/master-data/students', 'ADMIN')

    expect(wrapper.get('[data-testid="no-active-classes"]').text()).toContain(
      'Tambahkan kelas terlebih dahulu',
    )
    expect(wrapper.get('[data-testid="add-student-button"]').attributes('disabled')).toBeDefined()
    expect(
      wrapper.get('[data-testid="import-students-button"]').attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="edit-student-student-1"]').attributes('disabled'),
    ).toBeDefined()
    expect(wrapper.get('[data-testid="no-active-classes"]').text()).toContain('mengubah')

    await wrapper.get('[data-testid="create-class-link"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/app/master-data/classes')
    wrapper.unmount()
  })

  it('admin menambah siswa lewat drawer formulir master', async () => {
    const { wrapper } = await mountAt('/app/master-data/students', 'ADMIN')
    await wrapper
      .findAll('button')
      .find((b) => b.text().includes('Tambah Siswa'))!
      .trigger('click')
    await flushPromises()
    await wrapper.find('input[name="student_number"]').setValue('S-002')
    await wrapper.find('input[name="full_name"]').setValue('New Synthetic Student')
    await wrapper
      .findAll('button')
      .find((b) => b.text() === 'Simpan')!
      .trigger('click')
    await flushPromises()

    expect(api.createStudent).toHaveBeenCalledWith({
      student_number: 'S-002',
      full_name: 'New Synthetic Student',
    })
    expect(api.enrollStudent).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('menautkan kelas yang dipilih saat membuat siswa', async () => {
    api.createStudent.mockResolvedValue({ ...student, id: 'student-2', classes: [] })
    const { wrapper } = await mountAt('/app/master-data/students', 'ADMIN')
    await wrapper
      .findAll('button')
      .find((b) => b.text().includes('Tambah Siswa'))!
      .trigger('click')
    await flushPromises()
    await wrapper.find('input[name="student_number"]').setValue('S-002')
    await wrapper.find('input[name="full_name"]').setValue('Student With Class')
    await wrapper.get('select[aria-label="Rombongan Belajar (Kelas)"]').setValue('class-1')
    await wrapper
      .findAll('button')
      .find((b) => b.text() === 'Simpan')!
      .trigger('click')
    await flushPromises()

    expect(api.createStudent).toHaveBeenCalledWith({
      student_number: 'S-002',
      full_name: 'Student With Class',
    })
    expect(api.enrollStudent).toHaveBeenCalledWith('class-1', 'student-2')
    wrapper.unmount()
  })

  it('mengisi kelas siswa saat edit dan mengganti hanya keanggotaan terbaru', async () => {
    const classNow = { ...kelas, id: 'class-2', code: 'X MIPA 2', name: 'Kelas X MIPA 2' }
    const priorYear = { ...kelas, id: 'class-0', academic_year: '2025-2026' }
    const row = { ...student, classes: [kelas, priorYear] }
    api.listStudents.mockResolvedValue({
      items: [row],
      pagination: { total: 1, limit: 10, offset: 0 },
    })
    api.listClasses.mockResolvedValue({
      items: [classNow],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.removeStudentFromClass.mockResolvedValue(undefined)
    const { wrapper } = await mountAt('/app/master-data/students', 'ADMIN')

    await wrapper
      .findAll('button')
      .find((b) => b.text() === 'Edit')!
      .trigger('click')
    await flushPromises()
    const classSelect = wrapper.get('select[aria-label="Rombongan Belajar (Kelas)"]')
    expect((classSelect.element as HTMLSelectElement).value).toBe('class-1')
    await classSelect.setValue('class-2')
    await wrapper
      .findAll('button')
      .find((b) => b.text() === 'Simpan')!
      .trigger('click')
    await flushPromises()

    expect(api.moveStudentToClass).toHaveBeenCalledWith('class-2', 'student-1')
    expect(api.enrollStudent).not.toHaveBeenCalled()
    expect(api.removeStudentFromClass).not.toHaveBeenCalledWith('class-1', 'student-1')
    expect(api.removeStudentFromClass).not.toHaveBeenCalledWith('class-0', 'student-1')
    wrapper.unmount()
  })

  it('impor menampilkan baris bermasalah dan menahan konfirmasi', async () => {
    const { wrapper } = await mountAt('/app/master-data/students', 'ADMIN')
    await wrapper
      .findAll('button')
      .find((b) => b.text().includes('Impor Siswa'))!
      .trigger('click')
    await flushPromises()
    const file = new File(['NIS,Nama,Kelas\nS-900,,UNKNOWN'], 'students.csv', { type: 'text/csv' })
    const fileInput = wrapper.find('input[type="file"]')
    Object.defineProperty(fileInput.element, 'files', { value: [file] })
    await fileInput.trigger('change')
    await wrapper
      .findAll('button')
      .find((b) => b.text().includes('Validasi Format'))!
      .trigger('click')
    await flushPromises()

    expect(api.previewStudentImport).toHaveBeenCalledWith(file, {
      student_number_column: 'NIS/NISN',
      full_name_column: 'Nama Lengkap',
      class_code_column: 'Kode Kelas',
    })
    expect(wrapper.text()).toContain('Baris Bermasalah')
    expect(wrapper.text()).toContain('Nama siswa wajib diisi.')
    const commit = wrapper.findAll('button').find((b) => b.text().includes('Konfirmasi Impor'))!
    expect(commit.attributes('disabled')).toBeDefined()
    expect(api.commitStudentImport).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('tombol unduh template mengunduh CSV contoh', async () => {
    const blob = new Blob(['student_number,full_name,class_code\n'], { type: 'text/csv' })
    api.downloadStudentImportTemplate.mockResolvedValue({
      blob,
      filename: 'template-import-siswa.csv',
    })
    const created = document.createElement.bind(document)
    const urls: string[] = []
    const originalCreateObjectURL = URL.createObjectURL
    const originalRevokeObjectURL = URL.revokeObjectURL
    // jsdom stub
    URL.createObjectURL = function stubCreate(input: Blob): string {
      void input
      urls.push('blob:template')
      return 'blob:template'
    } as typeof URL.createObjectURL
    // jsdom stub
    URL.revokeObjectURL = () => undefined
    const clicks: string[] = []
    document.createElement = ((tag: string, ...rest: never[]) => {
      const element = created(tag, ...rest) as HTMLElement
      if (tag === 'a') {
        element.click = () => {
          clicks.push((element as HTMLAnchorElement).download)
        }
      }
      return element
    }) as typeof document.createElement
    try {
      const { wrapper } = await mountAt('/app/master-data/students', 'ADMIN')
      await wrapper
        .findAll('button')
        .find((b) => b.text().includes('Impor Siswa'))!
        .trigger('click')
      await flushPromises()
      await wrapper.find('[data-testid="download-import-template"]').trigger('click')
      await flushPromises()
      expect(api.downloadStudentImportTemplate).toHaveBeenCalled()
      expect(clicks).toContain('template-import-siswa.csv')
      wrapper.unmount()
    } finally {
      document.createElement = created
      URL.createObjectURL = originalCreateObjectURL
      URL.revokeObjectURL = originalRevokeObjectURL
    }
  })

  it('tab kelas memuat daftar dan membuka detail beserta guru penugasan', async () => {
    const { wrapper, router } = await mountAt('/app/master-data/students', 'ADMIN')
    await wrapper
      .findAll('[role="tab"]')
      .find((b) => b.text().includes('Kelas'))!
      .trigger('click')
    await flushPromises()
    await router.isReady()
    expect(router.currentRoute.value.path).toBe('/app/master-data/classes')
    expect(api.listClasses).toHaveBeenCalled()
    wrapper.unmount()

    const detail = await mountAt('/app/master-data/classes/class-1', 'ADMIN')
    expect(api.getClass).toHaveBeenCalledWith('class-1')
    expect(api.listClassTeachers).toHaveBeenCalledWith('class-1')
    expect(detail.wrapper.text()).toContain('XI IPA 1')
    detail.wrapper.unmount()
  })

  it('tab laboratorium memuat daftar dan detail perangkat', async () => {
    const { wrapper } = await mountAt('/app/master-data/laboratories', 'ADMIN')
    expect(api.listLaboratories).toHaveBeenCalled()
    expect(wrapper.text()).toContain('Lab Kimia 1')
    wrapper.unmount()

    const detail = await mountAt('/app/master-data/laboratories/lab-1', 'ADMIN')
    expect(api.getLaboratory).toHaveBeenCalledWith('lab-1')
    expect(api.listDevices).toHaveBeenCalled()
    expect(detail.wrapper.text()).toContain('Detail Lab Kimia 1')
    detail.wrapper.unmount()
  })

  it('admin menautkan dan melepas relasi kelas-lab dari detail laboratorium', async () => {
    api.listClassLaboratories.mockResolvedValue({ items: [] })
    const { wrapper } = await mountAt('/app/master-data/laboratories/lab-1', 'ADMIN')
    expect(wrapper.text()).toContain('Kelas yang Dilayani')
    expect(wrapper.text()).toContain('Belum ada pemetaan kelas.')

    const selects = wrapper.findAll('select')
    const classSelect = selects.find(
      (el) => el.attributes('aria-label') === 'Pilih kelas untuk dilayani lab ini',
    )
    expect(classSelect?.exists()).toBe(true)
    await classSelect!.setValue('class-1')
    const forms = wrapper.findAll('form')
    const mapForm = forms.find((form) => form.text().includes('Tautkan'))
    expect(mapForm?.exists()).toBe(true)
    await mapForm!.trigger('submit.prevent')
    await flushPromises()
    expect(api.addClassLaboratory).toHaveBeenCalledWith('class-1', 'lab-1')
    expect(wrapper.text()).toContain('Relasi kelas-lab diperbarui.')
    wrapper.unmount()
  })

  it.each([
    ['/app/master-data/students', /Tambah Siswa/],
    ['/app/master-data/classes', /Tambah Kelas/],
    ['/app/master-data/laboratories', /Tambah Laboratorium/],
  ])('menjelaskan status aktif pada formulir buat data baru di %s', async (path, name) => {
    const { wrapper } = await mountAt(path)
    await wrapper
      .findAll('button')
      .find((button) => name.test(button.text()))!
      .trigger('click')
    const form = wrapper.get('[role="dialog"]')
    expect(form.find('input[name="is_active"]').exists()).toBe(false)
    expect(form.text()).toContain('Data baru dibuat dengan status Aktif')
    expect(form.text()).toContain('Ubah status melalui menu Edit')
    wrapper.unmount()
  })

  it('menerapkan respons pembaruan laboratorium langsung pada detail yang sedang dibuka', async () => {
    api.updateLaboratory.mockResolvedValueOnce({
      ...lab,
      name: 'Lab Kimia Diperbarui',
      location: 'Gedung B',
      is_active: false,
    })
    const { wrapper } = await mountAt('/app/master-data/laboratories/lab-1')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Edit Identitas Lab')!
      .trigger('click')
    await wrapper.get('[role="dialog"] input[name="name"]').setValue('Lab Kimia Diperbarui')
    await wrapper.get('[role="dialog"] input[name="location"]').setValue('Gedung B')
    await wrapper.get('[role="dialog"] input[name="is_active"][value="false"]').setValue(true)
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Simpan')!
      .trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Detail Lab Kimia Diperbarui')
    expect(wrapper.text()).toContain('Gedung B')
    expect(wrapper.text()).not.toContain('Aktif & Siap Digunakan')
    expect(api.updateLaboratory).toHaveBeenCalledWith('lab-1', {
      code: lab.code,
      name: 'Lab Kimia Diperbarui',
      location: 'Gedung B',
      is_active: false,
    })
    wrapper.unmount()
  })

  it('tidak membawa pencarian siswa ke kelas ketika navigasi berasal dari menu atau browser', async () => {
    const { router, wrapper } = await mountAt('/app/master-data/students')
    await wrapper.get('input[aria-label="Cari siswa"]').setValue('S-001')
    await wrapper.get('form[role="search"]').trigger('submit.prevent')
    await flushPromises()
    expect(api.listStudents).toHaveBeenLastCalledWith(expect.objectContaining({ search: 'S-001' }))

    await router.push('/app/master-data/classes')
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('input[aria-label="Cari kelas"]').element.value).toBe('')
    expect(api.listClasses.mock.calls.find(([request]) => request.limit === 10)?.[0]).toEqual(
      expect.objectContaining({ search: undefined, is_active: undefined }),
    )
    expect(wrapper.get('table').text()).toContain(kelas.name)
    wrapper.unmount()
  })

  it('menormalkan halaman yang hilang saat baris terakhirnya dihapus', async () => {
    const pageTwoStudent = { ...student, id: 'student-last', student_number: 'S-011' }
    api.listStudents
      .mockResolvedValueOnce({ items: [student], pagination: { total: 11, limit: 10, offset: 0 } })
      .mockResolvedValueOnce({
        items: [pageTwoStudent],
        pagination: { total: 11, limit: 10, offset: 10 },
      })
      .mockResolvedValueOnce({ items: [], pagination: { total: 10, limit: 10, offset: 10 } })
      .mockResolvedValueOnce({ items: [student], pagination: { total: 10, limit: 10, offset: 0 } })
    const { wrapper } = await mountAt('/app/master-data/students')
    await wrapper.get('button[aria-label="Halaman 2"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="delete-student-student-last"]').trigger('click')
    await wrapper.get('[data-testid="confirm-delete-master-data"]').trigger('click')
    await flushPromises()
    expect(api.listStudents.mock.calls.map(([query]) => query.offset)).toEqual([0, 10, 10, 0])
    expect(wrapper.get('table').text()).toContain('Synthetic Student')
    expect(wrapper.get('table').text()).not.toContain('S-011')
    wrapper.unmount()
  })

  it('memprioritaskan baris impor yang salah dan menyediakan semua baris melalui paginasi', async () => {
    const imported = Array.from({ length: 9 }, (_, i) => ({
      row_number: i + 2,
      student_number: `PRA-${i}`,
      full_name: 'Siswa Sintetis',
      class_code: 'KELAS-1',
      valid: i !== 8,
      errors: i === 8 ? ['Kelas tidak ditemukan.'] : [],
    }))
    api.previewStudentImport.mockResolvedValueOnce({
      total_rows: 9,
      valid_rows: 8,
      invalid_rows: 1,
      can_commit: false,
      rows: imported,
    })
    const { wrapper } = await mountAt('/app/master-data/students')
    await wrapper.get('[data-testid="import-students-button"]').trigger('click')
    const file = new File(['data sintetis'], 'test.csv', { type: 'text/csv' })
    const input = wrapper.get<HTMLInputElement>('input[type="file"]')
    Object.defineProperty(input.element, 'files', { configurable: true, value: [file] })
    await input.trigger('change')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Validasi Format')!
      .trigger('click')
    await flushPromises()
    const preview = wrapper.get('[aria-label="Pratinjau impor siswa"]')
    expect(preview.get('tbody tr').text()).toContain('PRA-8')
    expect(preview.get('tbody tr').text()).toContain('Kelas tidak ditemukan.')
    expect(preview.findAll('tbody tr')).toHaveLength(8)
    await wrapper
      .get('[aria-label="Navigasi halaman baris pratinjau impor"] button[aria-label="Halaman 2"]')
      .trigger('click')
    expect(preview.get('tbody tr').text()).toContain('PRA-7')
    expect(
      wrapper
        .findAll('button')
        .find((button) => button.text() === 'Konfirmasi Impor')
        ?.attributes('disabled'),
    ).toBeDefined()
    wrapper.unmount()
  })

  it('guru tidak melihat form relasi kelas-lab', async () => {
    const { wrapper } = await mountAt('/app/master-data/laboratories/lab-1', 'TEACHER')
    expect(wrapper.text()).toContain('Kelas yang Dilayani')
    expect(wrapper.find('button.st-link--danger').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('Tautkan')
    wrapper.unmount()
  })
})
