import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import KiosksView from './KiosksView.vue'

const api = vi.hoisted(() => ({
  createKiosk: vi.fn(),
  getPublicDisplayProfile: vi.fn(),
  listDevices: vi.fn(),
  listKiosks: vi.fn(),
  listLaboratories: vi.fn(),
  resetKioskPin: vi.fn(),
  revokeLaboratoryDisplayPin: vi.fn(),
  revokeKiosk: vi.fn(),
  setLaboratoryDisplayPin: vi.fn(),
  updateKiosk: vi.fn(),
}))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  ...api,
}))

function staffPinia(role: 'ADMIN' | 'LABORANT') {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    accessToken: 'unit-test-token',
    expiresAt: Date.now() + 60_000,
    account: {
      id: 'admin-1',
      email: 'admin@example.test',
      full_name: 'Test Admin',
      roles: [role],
      must_change_password: false,
      permissions: [],
    },
  })
  return pinia
}

const adminPinia = () => staffPinia('ADMIN')

const kiosk = {
  id: 'kiosk-1',
  device_id: 'device-1',
  laboratory_id: 'lab-1',
  display_name: 'Kiosk Uji',
  camera_label: null,
  token_ttl_hours: null,
  has_pin: true,
  is_active: true,
  last_seen_at: null,
  created_at: '2026-11-06T00:00:00Z',
  updated_at: '2026-11-06T00:00:00Z',
}

const device = {
  device_id: 'device-1',
  laboratory_id: 'lab-1',
  name: 'PClab Uji',
  laboratory_name: 'Lab Kimia 1',
}

describe('kiosks view ttl', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.getPublicDisplayProfile.mockResolvedValue({ deployment_profile: 'AI_EDGE' })
    api.listKiosks.mockResolvedValue({ items: [kiosk], pagination: { total: 1 } })
    api.listDevices.mockResolvedValue({ items: [device], pagination: { total: 1 } })
    api.listLaboratories.mockResolvedValue({ items: [], pagination: { total: 0 } })
    api.setLaboratoryDisplayPin.mockResolvedValue(undefined)
    api.revokeLaboratoryDisplayPin.mockResolvedValue(undefined)
  })

  it.each(['success', 'failure'])(
    'owns a pending kiosk edit across dismissal and a reopened draft (%s)',
    async (outcome) => {
      const other = { ...kiosk, id: 'kiosk-2', display_name: 'Kiosk Kedua' }
      api.listKiosks.mockResolvedValue({ items: [kiosk, other], pagination: { total: 2 } })
      let settle!: () => void
      api.updateKiosk
        .mockReturnValueOnce(
          new Promise((resolve, reject) => {
            settle = () => {
              if (outcome === 'success') resolve({ ...kiosk, display_name: 'Nama Pertama' })
              else reject(new Error('Gagal menyimpan layar pertama.'))
            }
          }),
        )
        .mockResolvedValue(other)
      const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
      try {
        await flushPromises()
        await wrapper.get('[data-testid="edit-kiosk-kiosk-1"]').trigger('click')
        const form = () => wrapper.get('#kiosk-edit-form')
        await form().get('input').setValue('Nama Pertama')
        await form().trigger('submit')
        await form().trigger('submit')
        expect(api.updateKiosk).toHaveBeenCalledTimes(1)
        await wrapper
          .findAll('button')
          .find((button) => button.text() === 'Batal')!
          .trigger('click')
        await wrapper.get('[data-testid="edit-kiosk-kiosk-2"]').trigger('click')
        await form().get('input').setValue('Draf Kedua')
        expect(wrapper.get('[data-testid="save-kiosk-edit"]').attributes('disabled')).toBeDefined()
        settle()
        await flushPromises()
        expect(form().get<HTMLInputElement>('input').element.value).toBe('Draf Kedua')
        expect(
          wrapper.get('[data-testid="save-kiosk-edit"]').attributes('disabled'),
        ).toBeUndefined()
        if (outcome === 'success') expect(wrapper.text()).toContain('Nama Pertama')
        else
          expect(wrapper.text()).toContain(
            'Pengaturan layar "Nama Pertama" belum terkonfirmasi tersimpan.',
          )
        expect(api.updateKiosk).toHaveBeenCalledTimes(1)
      } finally {
        wrapper.unmount()
      }
    },
  )

  it('memberi petunjuk sesuai cakupan jika tidak ada kiosk untuk laboran', async () => {
    api.listKiosks.mockResolvedValue({ items: [], pagination: { total: 0 } })
    const wrapper = mount(KiosksView, { global: { plugins: [staffPinia('LABORANT')] } })
    await flushPromises()
    expect(wrapper.text()).toContain('Belum ada layar di laboratorium penugasan Anda')
    expect(wrapper.find('[data-testid="open-kiosk-registration"]').exists()).toBe(false)
    expect(api.createKiosk).not.toHaveBeenCalled()
  })

  it('memuat halaman berikutnya untuk layar, perangkat, dan PIN laboratorium', async () => {
    const laterKiosk = {
      ...kiosk,
      id: 'kiosk-101',
      device_id: 'device-101',
      laboratory_id: 'lab-101',
      display_name: 'Layar lanjutan',
    }
    const laterDevice = {
      ...device,
      device_id: 'device-101',
      laboratory_id: 'lab-101',
      laboratory_name: 'Lab lanjutan',
      name: 'Perangkat lanjutan',
    }
    const laterLab = { id: 'lab-101', code: 'L-101', name: 'Lab lanjutan', has_display_pin: false }
    const first = Array.from({ length: 100 }, (_, index) => index)
    api.listKiosks.mockImplementation(async ({ offset }) => ({
      items: offset === 0 ? first.map((n) => ({ ...kiosk, id: `kiosk-a${n}` })) : [laterKiosk],
      pagination: { total: 101 },
    }))
    api.listDevices.mockImplementation(async ({ offset }) => ({
      items:
        offset === 0 ? first.map((n) => ({ ...device, device_id: `device-a${n}` })) : [laterDevice],
      pagination: { total: 101 },
    }))
    api.listLaboratories.mockImplementation(async ({ offset }) => ({
      items:
        offset === 0
          ? first.map((n) => ({ id: `lab-a${n}`, code: `L-${n}`, name: `Lab ${n}` }))
          : [laterLab],
      pagination: { total: 101 },
    }))
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    try {
      await flushPromises()
      for (const loader of [api.listKiosks, api.listDevices, api.listLaboratories]) {
        expect(loader.mock.calls).toEqual([
          [{ limit: 100, offset: 0 }],
          [{ limit: 100, offset: 100 }],
        ])
      }
      const later = wrapper
        .findAll('[data-testid="kiosk-row"]')
        .find((row) => row.text().includes('Layar lanjutan'))
      expect(later?.text()).toContain('Perangkat lanjutan')
      expect(later?.text()).toContain('Lab lanjutan')
      expect(wrapper.find('[data-testid="edit-public-pin-lab-101"]').exists()).toBe(true)
      await wrapper.get('[data-testid="open-kiosk-registration"]').trigger('click')
      await wrapper.get('[data-testid="kiosk-device"]').setValue('device-101')
      expect(wrapper.get('[data-testid="selected-kiosk-lab"]').text()).toBe('Lab lanjutan')
    } finally {
      wrapper.unmount()
    }
  })

  it('tidak mempublikasikan inventaris separuh saat halaman lanjutan gagal, lalu bisa muat ulang', async () => {
    let failed = true
    api.listKiosks.mockImplementation(async ({ offset }) => {
      if (!offset) return { items: [kiosk], pagination: { total: 2 } }
      if (failed) throw new Error('fixture second page unavailable')
      return { items: [{ ...kiosk, id: 'kiosk-2' }], pagination: { total: 2 } }
    })
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    try {
      await flushPromises()
      expect(wrapper.get('[role="alert"]').text()).toContain(
        'Data layar presensi belum dapat dimuat',
      )
      expect(wrapper.findAll('[data-testid="kiosk-row"]')).toHaveLength(0)
      expect(
        wrapper.get('[data-testid="open-kiosk-registration"]').attributes('disabled'),
      ).toBeDefined()
      expect(wrapper.get('[data-testid="laboratory-display-pin-table"]').text()).not.toContain(
        'Belum ada laboratorium.',
      )
      failed = false
      await wrapper.get('[data-testid="reload-kiosk-registry"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[role="alert"]').exists()).toBe(false)
      expect(wrapper.findAll('[data-testid="kiosk-row"]')).toHaveLength(2)
      expect(
        wrapper.get('[data-testid="open-kiosk-registration"]').attributes('disabled'),
      ).toBeUndefined()
    } finally {
      wrapper.unmount()
    }
  })

  it('mempertahankan inventaris lengkap lama jika halaman berikutnya mengulang entri', async () => {
    const duplicate = { ...kiosk, id: 'kiosk-duplicate', display_name: 'Layar belum terverifikasi' }
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    try {
      await flushPromises()
      expect(wrapper.get('[data-testid="kiosk-row"]').text()).toContain('Kiosk Uji')
      api.listKiosks.mockResolvedValue({ items: [duplicate], pagination: { total: 2 } })
      await wrapper.get('[data-testid="reload-kiosk-registry"]').trigger('click')
      await flushPromises()
      expect(api.listKiosks.mock.calls).toEqual([
        [{ limit: 100, offset: 0 }],
        [{ limit: 100, offset: 0 }],
        [{ limit: 100, offset: 1 }],
      ])
      expect(wrapper.get('[role="alert"]').text()).toContain(
        'Data layar presensi belum dapat dimuat',
      )
      expect(wrapper.get('[role="alert"]').text()).toContain(
        'Menampilkan hasil pemuatan sebelumnya',
      )
      expect(wrapper.get('[data-testid="kiosk-row"]').text()).toContain('Kiosk Uji')
      expect(wrapper.text()).not.toContain('Layar belum terverifikasi')
    } finally {
      wrapper.unmount()
    }
  })

  it('menampilkan masa sesi default dan mengubahnya lewat modal edit layar', async () => {
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    await flushPromises()
    expect(wrapper.find('[data-testid="kiosk-row"]').text()).toContain('Pengaturan server')
    await wrapper.get('[data-testid="edit-kiosk-kiosk-1"]').trigger('click')
    expect(wrapper.find('[data-testid="kiosk-edit-dialog"]').exists()).toBe(true)
    api.updateKiosk.mockResolvedValueOnce({ ...kiosk, token_ttl_hours: 8 })
    await wrapper.get('[data-testid="edit-kiosk-ttl"]').setValue('8')
    await wrapper.find('#kiosk-edit-form').trigger('submit.prevent')
    await flushPromises()
    expect(api.updateKiosk).toHaveBeenCalledWith(
      'kiosk-1',
      expect.objectContaining({ token_ttl_hours: 8 }),
    )
    expect(wrapper.find('[data-testid="kiosk-edit-dialog"]').exists()).toBe(false)
  })

  it('meminta konfirmasi sebelum mencabut akses kiosk', async () => {
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    await flushPromises()
    api.revokeKiosk.mockResolvedValueOnce(undefined)

    const action = wrapper.get('[data-testid="revoke-kiosk-kiosk-1"]')
    await action.trigger('click')
    expect(api.revokeKiosk).not.toHaveBeenCalled()
    const dialog = wrapper.get('[data-testid="kiosk-revoke-dialog"]')
    expect(dialog.attributes('role')).toBe('alertdialog')
    await dialog
      .findAll('button')
      .find((button) => button.text() === 'Batal')!
      .trigger('click')
    expect(wrapper.find('[data-testid="kiosk-revoke-dialog"]').exists()).toBe(false)
    expect(api.revokeKiosk).not.toHaveBeenCalled()

    await action.trigger('click')
    await wrapper.get('[data-testid="confirm-revoke-kiosk"]').trigger('click')
    await flushPromises()
    expect(api.revokeKiosk).toHaveBeenCalledExactlyOnceWith('kiosk-1')
    expect(wrapper.find('[data-testid="kiosk-revoke-dialog"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('menampilkan Buat PIN jika layar belum memiliki PIN', async () => {
    api.listKiosks.mockResolvedValue({
      items: [{ ...kiosk, has_pin: false }],
      pagination: { total: 1 },
    })
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    await flushPromises()

    expect(wrapper.get('[data-testid="kiosk-pin-action-kiosk-1"]').text()).toBe('Buat PIN')
    wrapper.unmount()
  })

  it('moves keyboard focus to the once-only receipt heading and back without focusing the PIN', async () => {
    api.resetKioskPin.mockResolvedValueOnce({ id: kiosk.id, temporary_pin: '111111' })
    const w = mount(KiosksView, { attachTo: document.body, global: { plugins: [adminPinia()] } })
    try {
      await flushPromises()
      const opener = w.get<HTMLButtonElement>('[data-testid="kiosk-pin-action-kiosk-1"]')
      opener.element.focus()
      await opener.trigger('click')
      await flushPromises()
      const receipt = w.get('[data-testid="kiosk-pin-once"]')
      expect(receipt.element.contains(document.activeElement)).toBe(true)
      expect(document.activeElement?.textContent?.trim()).toBe('PIN sementara siap ditampilkan')
      expect(document.activeElement?.tagName).toBe('H2')
      const dismiss = receipt.get<HTMLButtonElement>('[data-testid="dismiss-kiosk-pin"]')
      dismiss.element.focus()
      await dismiss.trigger('click')
      await flushPromises()
      expect(w.find('[data-testid="kiosk-pin-once"]').exists()).toBe(false)
      expect(document.activeElement).toBe(opener.element)
      expect(api.resetKioskPin).toHaveBeenCalledExactlyOnceWith(kiosk.id)
    } finally {
      w.unmount()
    }
  })

  it('does not steal focus when the operator moves to another control while waiting for the PIN', async () => {
    let finish!: (value: { id: string; temporary_pin: string }) => void
    api.resetKioskPin.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)))
    const w = mount(KiosksView, { attachTo: document.body, global: { plugins: [adminPinia()] } })
    try {
      await flushPromises()
      const opener = w.get<HTMLButtonElement>('[data-testid="kiosk-pin-action-kiosk-1"]')
      opener.element.focus()
      await opener.trigger('click')
      const another = w.get<HTMLAnchorElement>('[data-testid="open-kiosk-new-tab"]')
      another.element.focus()
      finish({ id: kiosk.id, temporary_pin: '111111' })
      await flushPromises()
      expect(w.find('[data-testid="kiosk-pin-once"]').exists()).toBe(true)
      expect(document.activeElement).toBe(another.element)
    } finally {
      w.unmount()
    }
  })

  it('menahan reset PIN berulang dan menampilkan hasil hanya untuk layar yang dipilih', async () => {
    const second = { ...kiosk, id: 'kiosk-2', display_name: 'Layar Kedua' }
    api.listKiosks.mockResolvedValue({ items: [kiosk, second], pagination: { total: 2 } })
    let finishPin!: (value: { id: string; temporary_pin: string }) => void
    api.resetKioskPin.mockImplementationOnce(() => new Promise((resolve) => (finishPin = resolve)))
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    try {
      await flushPromises()
      const first = wrapper.get('[data-testid="kiosk-pin-action-kiosk-1"]')
      const other = wrapper.get('[data-testid="kiosk-pin-action-kiosk-2"]')
      await first.trigger('click')
      await first.trigger('click')
      await other.trigger('click')
      expect(api.resetKioskPin).toHaveBeenCalledExactlyOnceWith('kiosk-1')
      expect(first.attributes('disabled')).toBeDefined()
      expect(other.attributes('disabled')).toBeDefined()
      finishPin({ id: 'kiosk-1', temporary_pin: '111111' })
      await flushPromises()
      const result = wrapper.get('[data-testid="kiosk-pin-once"]')
      expect(result.text()).toContain('Kiosk Uji')
      expect(result.text()).toContain('111111')
      expect(result.text()).not.toContain('Layar Kedua')
      expect(other.attributes('disabled')).toBeUndefined()
      await wrapper.get('[data-testid="dismiss-kiosk-pin"]').trigger('click')
      expect(wrapper.find('[data-testid="kiosk-pin-once"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('membedakan gagal reset dari hasil PIN lama dan memulihkan kontrol untuk percobaan sadar', async () => {
    api.resetKioskPin
      .mockResolvedValueOnce({ id: 'kiosk-1', temporary_pin: '111111' })
      .mockRejectedValueOnce(new Error('transient fixture failure'))
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    try {
      await flushPromises()
      const action = wrapper.get('[data-testid="kiosk-pin-action-kiosk-1"]')
      await action.trigger('click')
      await flushPromises()
      expect(wrapper.get('[data-testid="kiosk-pin-once"]').text()).toContain('111111')
      await action.trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="kiosk-pin-once"]').exists()).toBe(false)
      expect(wrapper.get('[data-testid="kiosk-pin-error"]').text()).toContain('Kiosk Uji')
      expect(action.attributes('disabled')).toBeUndefined()
      expect(api.resetKioskPin).toHaveBeenCalledTimes(2)
    } finally {
      wrapper.unmount()
    }
  })

  it('mengabaikan PIN yang baru diterima setelah halaman ditinggalkan', async () => {
    let finishPin!: (value: { id: string; temporary_pin: string }) => void
    api.resetKioskPin.mockImplementationOnce(() => new Promise((resolve) => (finishPin = resolve)))
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    await flushPromises()
    await wrapper.get('[data-testid="kiosk-pin-action-kiosk-1"]').trigger('click')
    wrapper.unmount()
    finishPin({ id: 'kiosk-1', temporary_pin: '111111' })
    await flushPromises()
    expect(api.listKiosks).toHaveBeenCalledTimes(1)
  })

  it('tidak menimpa daftar terbaru ketika refresh lama selesai setelah pembuatan PIN', async () => {
    type PageFixture = { items: (typeof kiosk)[]; pagination: { total: number } }
    let finishOldRefresh!: (value: PageFixture) => void
    api.listKiosks
      .mockResolvedValueOnce({ items: [kiosk], pagination: { total: 1 } })
      .mockImplementationOnce(() => new Promise((resolve) => (finishOldRefresh = resolve)))
      .mockResolvedValueOnce({
        items: [{ ...kiosk, display_name: 'Nama layar terbaru' }],
        pagination: { total: 1 },
      })
    api.resetKioskPin.mockResolvedValueOnce({ id: 'kiosk-1', temporary_pin: '111111' })
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    try {
      await flushPromises()
      await wrapper
        .findAll('button')
        .find((button) => button.text() === 'Muat ulang')!
        .trigger('click')
      await wrapper.get('[data-testid="kiosk-pin-action-kiosk-1"]').trigger('click')
      await flushPromises()
      expect(wrapper.get('[data-testid="kiosk-row"]').text()).toContain('Nama layar terbaru')
      finishOldRefresh({
        items: [{ ...kiosk, display_name: 'Nama layar lama' }],
        pagination: { total: 1 },
      })
      await flushPromises()
      expect(wrapper.get('[data-testid="kiosk-row"]').text()).toContain('Nama layar terbaru')
      expect(wrapper.get('[data-testid="kiosk-pin-once"]').text()).toContain('111111')
    } finally {
      wrapper.unmount()
    }
  })

  it('tombol pendaftaran membuka modal dan memilih lab dari perangkat', async () => {
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    await flushPromises()
    expect(wrapper.find('[data-testid="kiosk-registration-dialog"]').exists()).toBe(false)
    await wrapper.get('[data-testid="open-kiosk-registration"]').trigger('click')
    expect(wrapper.find('[data-testid="kiosk-registration-dialog"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="selected-kiosk-lab"]').text()).toContain('Lab Kimia 1')
    await wrapper.find('[data-testid="kiosk-name"]').setValue('Kiosk Baru')
    await wrapper.find('[data-testid="kiosk-ttl"]').setValue('2')
    api.createKiosk.mockResolvedValueOnce({ ...kiosk, id: 'kiosk-2' })
    await wrapper.find('#kiosk-registration-form').trigger('submit.prevent')
    await flushPromises()
    expect(api.createKiosk).toHaveBeenCalledWith(
      expect.objectContaining({
        display_name: 'Kiosk Baru',
        device_id: 'device-1',
        laboratory_id: 'lab-1',
        token_ttl_hours: 2,
      }),
    )
    expect(wrapper.find('[data-testid="kiosk-registration-dialog"]').exists()).toBe(false)
  })

  it('membuka layar kiosk di tab baru', async () => {
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    await flushPromises()

    const link = wrapper.get('[data-testid="open-kiosk-new-tab"]')
    expect(link.attributes('href')).toBe('/presensi')
    expect(link.attributes('target')).toBe('_blank')
    expect(link.attributes('rel')).toContain('noopener')
    expect(link.text()).toContain('Buka kiosk di tab baru')
    wrapper.unmount()
  })

  it('mengelola PIN publik lab dari halaman kiosk dan hanya menerima angka', async () => {
    api.listLaboratories.mockResolvedValue({
      items: [
        {
          id: 'lab-1',
          code: 'LAB-1',
          name: 'Lab Kimia 1',
          location: null,
          is_active: true,
          created_at: '2026-11-06T00:00:00Z',
          updated_at: '2026-11-06T00:00:00Z',
          has_display_pin: false,
        },
      ],
      pagination: { total: 1 },
    })
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    await flushPromises()

    expect(wrapper.find('[data-testid="laboratory-display-pin-table"]').text()).toContain(
      'Belum diatur',
    )
    await wrapper.get('button[aria-label="Atur PIN untuk Lab Kimia 1"]').trigger('click')
    expect(wrapper.find('[data-testid="laboratory-display-pin-dialog"]').exists()).toBe(true)
    const input = wrapper.get('[data-testid="laboratory-display-pin-input"]')
    await input.setValue('12a34')
    expect((input.element as HTMLInputElement).value).toBe('1234')
    await wrapper.get('[data-testid="save-laboratory-display-pin"]').trigger('click')
    await flushPromises()

    expect(api.setLaboratoryDisplayPin).toHaveBeenCalledWith('lab-1', '1234')
    expect(wrapper.find('[data-testid="laboratory-display-pin-table"]').text()).toContain(
      'Sudah diatur',
    )
    expect(wrapper.find('[data-testid="laboratory-display-pin-dialog"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('menghapus PIN publik lewat konfirmasi dan mencabut sesi layar aktif', async () => {
    api.listLaboratories.mockResolvedValue({
      items: [
        {
          id: 'lab-1',
          code: 'LAB-1',
          name: 'Lab Kimia 1',
          location: null,
          is_active: true,
          created_at: '2026-11-06T00:00:00Z',
          updated_at: '2026-11-06T00:00:00Z',
          has_display_pin: true,
        },
      ],
      pagination: { total: 1 },
    })
    const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
    await flushPromises()

    await wrapper.get('[data-testid="delete-public-pin-lab-1"]').trigger('click')
    expect(wrapper.find('[data-testid="delete-public-pin-dialog"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="delete-public-pin-dialog"]').text().toLowerCase()).toContain(
      'sesi layar publik yang sedang aktif juga akan dicabut',
    )
    await wrapper.get('[data-testid="confirm-delete-public-pin"]').trigger('click')
    await flushPromises()

    expect(api.revokeLaboratoryDisplayPin).toHaveBeenCalledWith('lab-1')
    expect(wrapper.find('[data-testid="delete-public-pin-dialog"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="laboratory-display-pin-table"]').text()).toContain(
      'Belum diatur',
    )
  })
})

it('Web Central uses laboratory PINs without requesting registered devices or screens', async () => {
  api.getPublicDisplayProfile.mockResolvedValue({ deployment_profile: 'AI_WEB_CENTRAL' })
  api.listLaboratories.mockResolvedValue({
    items: [{ id: 'lab-1', code: 'L1', name: 'Lab 1', has_display_pin: true }],
    pagination: { total: 1 },
  })
  api.listDevices.mockClear()
  api.listKiosks.mockClear()
  const wrapper = mount(KiosksView, { global: { plugins: [adminPinia()] } })
  try {
    await flushPromises()
    expect(wrapper.get('[data-testid="laboratory-display-pin-table"]').text()).toContain('Lab 1')
    expect(wrapper.find('[data-testid="open-kiosk-registration"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('Belum ada layar terdaftar')
    expect(api.listDevices).not.toHaveBeenCalled()
    expect(api.listKiosks).not.toHaveBeenCalled()
  } finally {
    wrapper.unmount()
  }
})
