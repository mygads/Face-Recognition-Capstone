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
  configure?: () => void,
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
  configure?.()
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

  it.each([
    ['TEACHER', 'listTeacherAssignments', 'Pilih kelas untuk guru', 'Belum ada penugasan kelas.'],
    [
      'LABORANT',
      'listLaborantAssignments',
      'Pilih lab untuk laboran',
      'Belum ada penugasan laboratorium.',
    ],
  ] as const)(
    'separates a failed %s assignment GET from no assignments and from grants',
    async (role, endpoint, selectLabel, emptyText) => {
      const assignmentRead = api[endpoint]
      const w = await openDrawer(
        [role],
        true,
        { ...emptyGrantList, base_permissions: ['roster_read'] },
        [],
        [],
        false,
        () => {
          assignmentRead
            .mockClear()
            .mockRejectedValueOnce(new Error('fixture assignment GET unavailable'))
          api.listPermissionGrants.mockClear()
          api.addTeacherAssignment.mockClear()
          api.addLaborantAssignment.mockClear()
        },
      )
      try {
        expect(w.get('[data-testid="staff-assignment-read-error"]').text()).toContain(
          'Daftar penugasan belum dapat dimuat',
        )
        expect(w.text()).not.toContain(emptyText)
        expect(w.get('[data-testid="base-permissions"]').text()).not.toContain(
          'Tidak ada akses bawaan',
        )
        expect(w.get(`select[aria-label="${selectLabel}"]`).attributes('disabled')).toBeDefined()
        await w.get('[data-testid="retry-staff-assignment-read"]').trigger('click')
        await flushPromises()
        expect(w.text()).toContain(emptyText)
        expect(assignmentRead.mock.calls).toEqual([['akun-1'], ['akun-1']])
        expect(api.listPermissionGrants).toHaveBeenCalledExactlyOnceWith('akun-1')
        expect(api.addTeacherAssignment).not.toHaveBeenCalled()
        expect(api.addLaborantAssignment).not.toHaveBeenCalled()
      } finally {
        w.unmount()
      }
    },
  )

  it('retries only the assignment read after a successful write and failed refresh', async () => {
    const option = { id: 'new-class', code: 'X-QA', name: 'Kelas uji', academic_year: '2026-2027' }
    const w = await openDrawer(['TEACHER'], true, emptyGrantList, [option], [], false, () => {
      api.addTeacherAssignment.mockClear().mockResolvedValue(undefined)
      api.listTeacherAssignments.mockClear()
    })
    try {
      api.listTeacherAssignments
        .mockRejectedValueOnce(new Error('fixture read failed after saved assignment'))
        .mockResolvedValueOnce({
          items: [
            {
              class_id: option.id,
              code: option.code,
              name: option.name,
              starts_on: null,
              ends_on: null,
              is_substitute: false,
            },
          ],
        })
      const select = w.get('select[aria-label="Pilih kelas untuk guru"]')
      await select.setValue(option.id)
      const form = w
        .findAll('form')
        .find((candidate) =>
          candidate.find('select[aria-label="Pilih kelas untuk guru"]').exists(),
        )!
      await form.trigger('submit')
      await flushPromises()
      expect(w.text()).toContain('Perubahan sudah disimpan')
      expect(w.text()).not.toContain('Belum ada penugasan kelas.')
      await w.get('[data-testid="retry-staff-assignment-read"]').trigger('click')
      await flushPromises()
      expect(w.text()).toContain('Perubahan disimpan dan penugasan terbaru sudah dimuat.')
      expect(w.text()).not.toContain('Muat ulang daftar untuk melihat')
      expect(w.get('.accounts-view__assignments').text()).toContain(option.name)
      expect(api.addTeacherAssignment).toHaveBeenCalledTimes(1)
      expect(api.listTeacherAssignments.mock.calls).toEqual([['akun-1'], ['akun-1'], ['akun-1']])
    } finally {
      w.unmount()
    }
  })

  it.each(['write', 'follow-up GET'] as const)(
    'does not publish account A assignment after opening account B during the %s',
    async (timing) => {
      const accounts = [account('akun-1', ['TEACHER']), account('akun-2', ['TEACHER'])]
      const option = {
        id: 'class-option',
        code: 'OPTION',
        name: 'Kelas Opsi',
        academic_year: '2026-2027',
      }
      const studentClass = (name: string) => ({
        class_id: `class-${name}`,
        code: 'QA',
        name,
        starts_on: null,
        ends_on: null,
        is_substitute: false,
      })
      let resolveWrite!: () => void
      let resolveRead!: (value: { items: ReturnType<typeof studentClass>[] }) => void
      const heldWrite = new Promise<void>((resolve) => {
        resolveWrite = resolve
      })
      const heldRead = new Promise<{ items: ReturnType<typeof studentClass>[] }>((resolve) => {
        resolveRead = resolve
      })
      let accountAReads = 0
      const w = await openDrawer(['TEACHER'], true, emptyGrantList, [option], [], false, () => {
        api.listAccounts.mockResolvedValue({ items: accounts, pagination: { total: 2 } })
        api.getStaffAccount.mockImplementation(async (id) =>
          accounts.find((item) => item.id === id),
        )
        api.addTeacherAssignment
          .mockClear()
          .mockImplementation(() => (timing === 'write' ? heldWrite : Promise.resolve()))
        api.listTeacherAssignments.mockClear().mockImplementation(async (id) => {
          if (id === 'akun-2') return { items: [studentClass('Kelas untuk B')] }
          accountAReads += 1
          return timing === 'follow-up GET' && accountAReads > 1 ? heldRead : { items: [] }
        })
      })
      try {
        await w.get('select[aria-label="Pilih kelas untuk guru"]').setValue(option.id)
        await w
          .get('select[aria-label="Pilih kelas untuk guru"]')
          .element.closest('form')
          ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
        await flushPromises()
        expect(api.addTeacherAssignment).toHaveBeenCalledExactlyOnceWith('akun-1', {
          class_id: option.id,
          is_substitute: false,
        })
        await w.get('[data-testid="account-manage"] button[aria-label="Tutup"]').trigger('click')
        await w.get('[data-testid="manage-akun-2"]').trigger('click')
        await flushPromises()
        expect(w.get('[data-testid="account-manage"]').text()).toContain('Kelas untuk B')
        resolveWrite()
        resolveRead({ items: [studentClass('Kelas lama A')] })
        await flushPromises()
        const drawer = w.get('[data-testid="account-manage"]')
        expect(drawer.text()).toContain('Kelas untuk B')
        expect(drawer.text()).not.toContain('Kelas lama A')
        expect(drawer.text()).not.toContain('Penugasan guru diperbarui')
        expect(api.listTeacherAssignments.mock.calls.map(([id]) => id)).toEqual(
          timing === 'write' ? ['akun-1', 'akun-2'] : ['akun-1', 'akun-1', 'akun-2'],
        )
        expect(api.addTeacherAssignment).toHaveBeenCalledTimes(1)
      } finally {
        resolveWrite()
        resolveRead({ items: [] })
        w.unmount()
      }
    },
  )

  it.each([
    ['TEACHER', 'listClasses', 'Pilih kelas untuk guru', 'kelas'],
    ['LABORANT', 'listLaboratories', 'Pilih lab untuk laboran', 'laboratorium'],
  ] as const)(
    'memuat ulang semua pilihan penugasan %s setelah halaman kedua gagal',
    async (role, endpoint, selectLabel, entity) => {
      const option = (index: number) => ({
        id: `id-${index}`,
        code: `CODE-${index}`,
        name: `Nama ${index}`,
      })
      const listOptions = api[endpoint]
      let rejectSecondPage = true
      const wrapper = await openDrawer([role], true, emptyGrantList, [], [], false, () => {
        listOptions.mockClear()
        api.addTeacherAssignment.mockClear().mockResolvedValue(undefined)
        api.addLaborantAssignment.mockClear().mockResolvedValue(undefined)
        listOptions.mockImplementation(async ({ offset }: { offset: number }) => {
          if (offset === 100 && rejectSecondPage) throw new Error('halaman kedua gagal')
          return {
            items: offset === 0 ? Array.from({ length: 100 }, (_, i) => option(i)) : [option(100)],
            pagination: { total: 101, limit: 100, offset },
          }
        })
      })
      try {
        const locator = `select[aria-label="${selectLabel}"]`
        const select = wrapper.get(locator)
        expect(select.attributes('disabled')).toBeDefined()
        expect(select.find('option[value="id-0"]').exists()).toBe(false)
        expect(wrapper.get('[role="alert"]').text()).toContain(
          `Pilihan ${entity} belum dapat dimuat`,
        )
        expect(listOptions.mock.calls.map(([args]) => args.offset)).toEqual([0, 100])
        rejectSecondPage = false
        await wrapper.get(`button[data-testid="retry-${entity}-options"]`).trigger('click')
        await flushPromises()
        expect(listOptions.mock.calls.map(([args]) => args.offset)).toEqual([0, 100, 0, 100])
        expect(select.attributes('disabled')).toBeUndefined()
        expect(select.find('option[value="id-100"]').text()).toContain('CODE-100')
        expect(api.addTeacherAssignment).not.toHaveBeenCalled()
        expect(api.addLaborantAssignment).not.toHaveBeenCalled()
        await select.setValue('id-100')
        if (role === 'TEACHER') {
          const assignmentForm = wrapper.findAll('form').find((form) => form.find(locator).exists())
          expect(assignmentForm).toBeDefined()
          await assignmentForm!.trigger('submit')
          await flushPromises()
          expect(api.addTeacherAssignment).toHaveBeenCalledWith('akun-1', {
            class_id: 'id-100',
            is_substitute: false,
          })
        } else {
          await flushPromises()
          expect(api.addLaborantAssignment).toHaveBeenCalledWith('akun-1', 'id-100')
        }
      } finally {
        wrapper.unmount()
      }
    },
  )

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

it('shows teacher assignment date bounds without offering an existing class again', async () => {
  const schoolClasses = ['past', 'start', 'end', 'always', 'new'].map((id) => ({
    id,
    code: id,
    name: 'Kelas ' + id,
    academic_year: '2026-2027',
  }))
  const bounds = [
    ['2025-01-01', '2025-12-31'],
    ['2027-02-04', null],
    [null, '2026-11-30'],
    [null, null],
  ]
  const wrapper = await openDrawer(
    ['TEACHER'],
    true,
    emptyGrantList,
    schoolClasses,
    bounds.map(([starts_on, ends_on], index) => ({
      class_id: schoolClasses[index].id,
      code: schoolClasses[index].code,
      name: schoolClasses[index].name,
      starts_on,
      ends_on,
      is_substitute: index === 0,
    })),
  )
  try {
    const dates = wrapper
      .findAll('[data-testid="teacher-assignment-period"]')
      .map((node) => node.text())
    expect(dates).toEqual([
      'Masa penugasan: 1 Januari 2025 s.d. 31 Desember 2025',
      'Masa penugasan: mulai 4 Februari 2027',
      'Masa penugasan: s.d. 30 November 2026',
      'Masa penugasan: tanpa batas tanggal',
    ])
    expect(wrapper.text()).toContain(
      'Kelas dengan penugasan yang sudah tercatat tidak muncul di pilihan',
    )
    expect(
      wrapper
        .findAll('select[aria-label="Pilih kelas untuk guru"] option')
        .map((node) => node.attributes('value')),
    ).toEqual(['', 'new'])
    expect(api.addTeacherAssignment).not.toHaveBeenCalled()
    expect(api.removeTeacherAssignment).not.toHaveBeenCalled()
  } finally {
    wrapper.unmount()
    vi.unstubAllGlobals()
  }
})

it.each(['success', 'error'])(
  'isolates a previous same-account save %s from a reopened drawer',
  async (outcome) => {
    const wrapper = await openDrawer(['LABORANT'])
    let complete!: () => void
    api.updateStaffAccount.mockClear().mockImplementationOnce(
      () =>
        new Promise((resolve, reject) => {
          complete = () =>
            outcome === 'success'
              ? resolve(account('akun-1', ['TEACHER']))
              : reject(new Error('Previous drawer error'))
        }),
    )
    try {
      await wrapper.get('[data-testid="edit-role"]').setValue('TEACHER')
      await wrapper
        .get('section[aria-labelledby="account-settings-heading"] form')
        .trigger('submit')
      expect(api.updateStaffAccount).toHaveBeenCalledTimes(1)
      await wrapper.get('[aria-label="Tutup"]').trigger('click')
      await wrapper.get('[data-testid="manage-akun-1"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('section[aria-labelledby="teacher-assignments-heading"]').exists()).toBe(
        false,
      )
      expect(wrapper.get('[data-testid="edit-role"]').element).toHaveProperty('value', 'LABORANT')
      const readsBeforeAck = api.listAccounts.mock.calls.length
      complete()
      await flushPromises()
      expect(wrapper.find('section[aria-labelledby="teacher-assignments-heading"]').exists()).toBe(
        false,
      )
      expect(wrapper.get('[data-testid="edit-role"]').element).toHaveProperty('value', 'LABORANT')
      expect(wrapper.find('[role="alert"]').exists()).toBe(false)
      expect(wrapper.text()).not.toContain('Pengaturan akun disimpan.')
      expect(api.updateStaffAccount).toHaveBeenCalledTimes(1)
      expect(api.listAccounts.mock.calls.length).toBe(
        readsBeforeAck + (outcome === 'success' ? 1 : 0),
      )
    } finally {
      wrapper.unmount()
    }
  },
)
