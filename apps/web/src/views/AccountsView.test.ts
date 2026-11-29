import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import AccountsView from './AccountsView.vue'

const api = vi.hoisted(() => ({
  listAccounts: vi.fn(),
  listLaboratories: vi.fn(),
  listClasses: vi.fn(),
  getStaffAccount: vi.fn(),
  listLaborantAssignments: vi.fn(),
  listPermissionGrants: vi.fn(),
  listTeacherAssignments: vi.fn(),
  createStaffAccount: vi.fn(),
  updateStaffAccount: vi.fn(),
  resetStaffPassword: vi.fn(),
  setStaffPassword: vi.fn(),
  addLaborantAssignment: vi.fn(),
  removeLaborantAssignment: vi.fn(),
  addTeacherAssignment: vi.fn(),
  removeTeacherAssignment: vi.fn(),
  grantOptionalPermission: vi.fn(),
  revokeOptionalPermission: vi.fn(),
}))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  ...api,
}))

function account(id: string, roles: string[]) {
  return {
    id,
    full_name: `Nama ${id}`,
    email: `${id}@example.test`,
    roles,
    is_active: true,
    opening_mode: 'manual',
    created_at: '2026-01-01T00:00:00Z',
  }
}

const emptyGrantList: {
  base_permissions: string[]
  extra_permissions: string[]
  grantable: string[]
} = { base_permissions: [], extra_permissions: [], grantable: [] }

async function openDrawer(
  detailRoles: string[],
  openManagement = true,
  grantList = emptyGrantList,
  classOptions: { id: string; code: string; name: string; academic_year: string }[] = [],
  teacherAssignments: {
    class_id: string
    code: string | null
    name: string | null
    starts_on: string | null
    ends_on: string | null
    is_substitute: boolean
  }[] = [],
  permissionLoadFails = false,
) {
  api.listAccounts.mockResolvedValue({
    items: [account('akun-1', detailRoles)],
    pagination: { total: 1, limit: 100, offset: 0 },
  })
  api.listLaboratories.mockResolvedValue({
    items: [],
    pagination: { total: 0, limit: 100, offset: 0 },
  })
  api.listClasses.mockResolvedValue({
    items: classOptions,
    pagination: { total: classOptions.length, limit: 100, offset: 0 },
  })
  api.getStaffAccount.mockResolvedValue(account('akun-1', detailRoles))
  api.listLaborantAssignments.mockResolvedValue({ items: [] })
  if (permissionLoadFails) {
    api.listPermissionGrants.mockRejectedValue(new Error('permission service unavailable'))
  } else {
    api.listPermissionGrants.mockResolvedValue(grantList)
  }
  api.listTeacherAssignments.mockResolvedValue({ items: teacherAssignments })
  const wrapper = mount(AccountsView)
  await flushPromises()
  if (openManagement) {
    await wrapper.find('[data-testid="manage-akun-1"]').trigger('click')
    await flushPromises()
  }
  return wrapper
}

describe('drawer kelola staf per role', () => {
  it('membuka halaman akun berikutnya dari API dan tetap menampilkan tabel', async () => {
    const wrapper = await openDrawer(['TEACHER'], false)
    try {
      api.listAccounts.mockResolvedValueOnce({
        items: [account('akun-21', ['LABORANT'])],
        pagination: { total: 21, limit: 20, offset: 0 },
      })
      await wrapper
        .findAll('button')
        .find((button) => button.text() === 'Muat ulang')!
        .trigger('click')
      await flushPromises()
      expect(wrapper.get('table').text()).toContain('Nama akun-21')

      api.listAccounts.mockResolvedValueOnce({
        items: [account('akun-22', ['LABORANT'])],
        pagination: { total: 21, limit: 20, offset: 20 },
      })
      await wrapper.get('button[aria-label="Halaman 2"]').trigger('click')
      await flushPromises()
      expect(api.listAccounts).toHaveBeenLastCalledWith({ limit: 20, offset: 20 })
      expect(wrapper.get('table').text()).toContain('Nama akun-22')
      expect(wrapper.get('[aria-current="page"]').text()).toBe('2')
    } finally {
      wrapper.unmount()
    }
  })

  it('guru: hanya seksi guru + mode sesi, tanpa seksi laboran', async () => {
    const wrapper = await openDrawer(['TEACHER'], true, {
      base_permissions: ['session_view', 'reports_read'],
      extra_permissions: [],
      grantable: ['attendance_correct_closed'],
    })
    try {
      const drawer = wrapper.find('[data-testid="account-manage"]')
      expect(drawer.exists()).toBe(true)
      expect(wrapper.text()).toContain('Kelola guru')
      expect(wrapper.text()).toContain('Penugasan guru')
      expect(wrapper.text()).toContain('Mode pembukaan sesi (guru)')
      expect(wrapper.text()).not.toContain('Penugasan laboran')
      expect(wrapper.text()).not.toContain('Hak akses tambahan diperbarui')
      expect(wrapper.text()).toContain('Akses bawaan guru')
      expect(wrapper.text()).toContain('Pantau Sesi')
      expect(wrapper.text()).toContain('Lihat Laporan')
      expect(wrapper.text()).toContain('Koreksi Sesi Tertutup')
      expect(wrapper.text()).toContain('Hak akses tambahan aktif: -')
      expect(wrapper.text()).not.toContain('Lihat Jadwal')
      expect(api.listPermissionGrants).toHaveBeenCalled()
      expect(wrapper.text()).not.toContain('Tautkan')
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('laboran: hanya seksi laboran + izin, tanpa seksi guru', async () => {
    const wrapper = await openDrawer(['LABORANT'], true, {
      base_permissions: ['roster_read', 'laboratory_read', 'device_operate', 'enrollment_manage'],
      extra_permissions: [],
      grantable: ['schedule_read', 'schedule_manage'],
    })
    try {
      expect(wrapper.text()).toContain('Kelola laboran')
      expect(wrapper.text()).toContain('Penugasan laboran')
      expect(wrapper.text()).toContain('Akses bawaan laboran')
      expect(wrapper.text()).toContain('Baca Roster')
      expect(wrapper.text()).toContain('Operasikan Perangkat')
      expect(wrapper.text()).toContain('Hak akses tambahan')
      expect(wrapper.text()).not.toContain('Penugasan guru')
      expect(wrapper.text()).not.toContain('Mode pembukaan sesi')
      expect(wrapper.text()).not.toContain('Tautkan')
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('tidak menampilkan izin kosong jika daftar izin gagal dimuat', async () => {
    const wrapper = await openDrawer(['TEACHER'], true, emptyGrantList, [], [], true)
    try {
      expect(wrapper.find('[data-testid="permission-grants-load-error"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="base-permissions"]').exists()).toBe(false)
      expect(wrapper.text()).not.toContain('Tidak ada akses bawaan.')
      expect(wrapper.text()).not.toContain('Koreksi Sesi Tertutup')
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('menyembunyikan kelas yang sudah ditugaskan dari pilihan kelas guru', async () => {
    const wrapper = await openDrawer(
      ['TEACHER'],
      true,
      emptyGrantList,
      [
        { id: 'kelas-1', code: 'TES1', name: 'MIPA TES', academic_year: '2026-2027' },
        { id: 'kelas-2', code: 'TES2', name: 'MIPA TES 2', academic_year: '2026-2027' },
      ],
      [
        {
          class_id: 'kelas-1',
          code: 'TES1',
          name: 'MIPA TES',
          starts_on: null,
          ends_on: null,
          is_substitute: false,
        },
      ],
    )
    try {
      const options = wrapper
        .findAll('select[aria-label="Pilih kelas untuk guru"] option')
        .map((option) => option.attributes('value'))
      expect(options).not.toContain('kelas-1')
      expect(options).toContain('kelas-2')
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('menandai kelompok secara campuran ketika baru sebagian izin diberikan', async () => {
    const wrapper = await openDrawer(['LABORANT'], true, {
      base_permissions: [],
      extra_permissions: ['session_view'],
      grantable: ['session_view', 'session_operate'],
    })
    try {
      const checkbox = wrapper.get<HTMLInputElement>('label.accounts-view__select-all input')
      expect(checkbox.element.checked).toBe(false)
      expect(checkbox.element.indeterminate).toBe(true)
    } finally {
      wrapper.unmount()
    }
  })

  it('memilih semua izin tambahan dengan prasyarat sebelum izin turunannya', async () => {
    const grantable = [
      'attendance_correct_closed',
      'attendance_manual',
      'attendance_read',
      'session_operate',
      'session_view',
    ]
    const active = new Set<string>()
    api.grantOptionalPermission.mockImplementation(async (_accountId, permission) => {
      active.add(String(permission))
    })
    api.listPermissionGrants.mockImplementation(async () => ({
      base_permissions: [],
      extra_permissions: [...active],
      grantable,
    }))
    const wrapper = await openDrawer(['LABORANT'], true, {
      base_permissions: [],
      extra_permissions: [],
      grantable,
    })
    try {
      api.grantOptionalPermission.mockClear()
      const sessionPermissions = wrapper
        .findAll('.accounts-view__permission-group')
        .find((group) => group.find('h4').text() === 'Sesi dan Kehadiran')
      const selectAll = sessionPermissions?.find('label.accounts-view__select-all')
      expect(selectAll).toBeDefined()
      await selectAll!.get('input[type="checkbox"]').setValue(true)
      await flushPromises()
      expect(api.grantOptionalPermission.mock.calls.map(([, permission]) => permission)).toEqual([
        'session_view',
        'attendance_correct_closed',
        'attendance_manual',
        'attendance_read',
        'session_operate',
      ])
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })

  it.each([
    { initial: [], checked: true, operation: 'grantOptionalPermission' as const },
    { initial: ['reports_read'], checked: false, operation: 'revokeOptionalPermission' as const },
  ])(
    'mengembalikan tampilan centang apabila server menolak $operation',
    async ({ initial, checked, operation }) => {
      const wrapper = await openDrawer(['LABORANT'], true, {
        base_permissions: [],
        extra_permissions: initial,
        grantable: ['reports_read'],
      })
      try {
        api[operation].mockRejectedValueOnce(new Error('dependency denied'))
        const box = wrapper
          .get('li.accounts-view__permission-item')
          .get<HTMLInputElement>('input[type="checkbox"]')
        expect(box.element.checked).toBe(!checked)
        await box.setValue(checked)
        await flushPromises()
        expect(api[operation]).toHaveBeenLastCalledWith('akun-1', 'reports_read')
        expect(wrapper.get('[role="alert"]').text()).toMatch(/tidak dapat diproses/)
        expect(box.element.checked).toBe(!checked)
        expect(box.element.disabled).toBe(false)
      } finally {
        wrapper.unmount()
      }
    },
  )

  it('mencegah penonaktifan staf tanpa alasan yang berisi', async () => {
    const wrapper = await openDrawer(['TEACHER'])
    try {
      api.updateStaffAccount.mockClear()
      const settings = wrapper.get('section[aria-labelledby="account-settings-heading"]')
      await settings.get('select').setValue('false')
      const reason = settings.get('input[maxlength="500"]')
      expect(reason.attributes('required')).toBeDefined()
      await reason.setValue('   ')
      await settings.get('form').trigger('submit')
      await flushPromises()
      expect(wrapper.get('[role="alert"]').text()).toContain('Masukkan alasan penonaktifan')
      expect(api.updateStaffAccount).not.toHaveBeenCalled()
      api.updateStaffAccount.mockResolvedValueOnce({
        ...account('akun-1', ['TEACHER']),
        is_active: false,
      })
      await reason.setValue('  Selesai uji  ')
      await settings.get('form').trigger('submit')
      await flushPromises()
      expect(api.updateStaffAccount).toHaveBeenLastCalledWith(
        'akun-1',
        expect.objectContaining({ is_active: false, deactivation_reason: 'Selesai uji' }),
      )
    } finally {
      wrapper.unmount()
    }
  })

  it('menyegarkan penugasan dan akses bawaan setelah perubahan role', async () => {
    const wrapper = await openDrawer(['LABORANT'], true, {
      base_permissions: ['device_operate'],
      extra_permissions: [],
      grantable: [],
    })
    try {
      expect(wrapper.get('[data-testid="base-permissions"]').text()).toContain(
        'Operasikan Perangkat',
      )
      api.updateStaffAccount.mockResolvedValueOnce(account('akun-1', ['TEACHER']))
      api.listPermissionGrants.mockResolvedValueOnce({
        base_permissions: ['session_view'],
        extra_permissions: [],
        grantable: ['attendance_correct_closed'],
      })
      await wrapper.get('[data-testid="edit-role"]').setValue('TEACHER')
      await wrapper
        .get('section[aria-labelledby="account-settings-heading"] form')
        .trigger('submit')
      await flushPromises()
      expect(api.listTeacherAssignments).toHaveBeenLastCalledWith('akun-1')
      expect(wrapper.text()).toContain('Penugasan guru')
      const basePermissions = wrapper.get('[data-testid="base-permissions"]').text()
      expect(basePermissions).toContain('Pantau Sesi')
      expect(basePermissions).not.toContain('Operasikan Perangkat')
    } finally {
      wrapper.unmount()
    }
  })

  it('admin: menampilkan role tetapi menyembunyikan tombol Kelola', async () => {
    const wrapper = await openDrawer(['ADMIN'], false)
    try {
      expect(wrapper.text()).toContain('Admin')
      expect(wrapper.find('[data-testid="account-list"] table').exists()).toBe(true)
      expect(wrapper.find('[data-testid="manage-akun-1"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })
})
