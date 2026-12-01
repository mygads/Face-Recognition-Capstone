import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import ProfileView from './ProfileView.vue'

const api = vi.hoisted(() => ({
  getOpeningPreference: vi.fn(),
  listMyClasses: vi.fn(),
  saveOpeningPreference: vi.fn(),
}))

vi.mock('../api/client', () => ({ ApiError: class ApiError extends Error {}, ...api }))

const classFixture = { id: 'class-qa', name: 'Kelas Sintetis', code: 'QA-1' }
const classes = { items: [classFixture], pagination: { total: 1 } }
const noClasses = { items: [], pagination: { total: 0 } }

beforeEach(() => {
  vi.resetAllMocks()
  api.getOpeningPreference.mockResolvedValue({ opening_mode: 'automatic' })
  api.listMyClasses.mockResolvedValue(classes)
  api.saveOpeningPreference.mockResolvedValue({ opening_mode: 'manual' })
})

function mountProfile(role: 'TEACHER' | 'LABORANT' = 'TEACHER', attachTo?: HTMLElement) {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    account: {
      id: 'user-qa',
      full_name: 'Staf Sintetis',
      email: 'staff@example.test',
      roles: [role],
      permissions: [],
      must_change_password: false,
    },
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component: { template: '<div />' } }],
  })
  return mount(ProfileView, {
    attachTo,
    global: { plugins: [pinia, router], stubs: ['PasswordChangeForm'] },
  })
}

it('recovers only the failed preference read, leaving verified classes visible and never saving a default', async () => {
  api.getOpeningPreference.mockRejectedValueOnce(new Error('fixture preference unavailable'))
  const w = mountProfile()
  try {
    await flushPromises()
    expect(w.find('[data-testid="profile-classes"]').text()).toContain('Kelas Sintetis')
    expect(w.get('[data-testid="opening-load-error"]').text()).toContain(
      'Preferensi sesi belum dapat dimuat',
    )
    expect(w.get<HTMLInputElement>('[data-testid="opening-manual"]').element.checked).toBe(false)
    expect(w.get('[data-testid="opening-save"]').attributes('disabled')).toBeDefined()
    await w.get('form').trigger('submit')
    await w.get('[data-testid="retry-opening-preference"]').trigger('click')
    await flushPromises()
    expect(w.get<HTMLInputElement>('[data-testid="opening-automatic"]').element.checked).toBe(true)
    expect(api.getOpeningPreference).toHaveBeenCalledTimes(2)
    expect(api.listMyClasses).toHaveBeenCalledTimes(1)
    await w.get('form').trigger('submit')
    expect(api.saveOpeningPreference).not.toHaveBeenCalled()
    await w.get('[data-testid="opening-manual"]').setValue(true)
    expect(w.get('[data-testid="opening-save"]').attributes('disabled')).toBeUndefined()
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(api.saveOpeningPreference).toHaveBeenCalledExactlyOnceWith({ opening_mode: 'manual' })
    expect(w.text()).toContain('Preferensi tersimpan')
  } finally {
    w.unmount()
  }
})

it('distinguishes roster failure from empty, with a roster-only retry independent of preference', async () => {
  api.listMyClasses
    .mockRejectedValueOnce(new Error('fixture roster unavailable'))
    .mockResolvedValueOnce(noClasses)
  const w = mountProfile()
  try {
    await flushPromises()
    expect(w.get<HTMLInputElement>('[data-testid="opening-automatic"]').element.checked).toBe(true)
    expect(w.find('[data-testid="opening-load-error"]').exists()).toBe(false)
    expect(w.get('[data-testid="profile-classes-error"]').text()).toContain(
      'Daftar kelas belum dapat dimuat',
    )
    expect(w.text()).not.toContain('Belum ada kelas yang ditugaskan.')
    await w.get('[data-testid="retry-profile-classes"]').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('Belum ada kelas yang ditugaskan.')
    expect(api.getOpeningPreference).toHaveBeenCalledTimes(1)
    expect(api.listMyClasses).toHaveBeenCalledTimes(2)
    expect(api.saveOpeningPreference).not.toHaveBeenCalled()
  } finally {
    w.unmount()
  }
})

it('loads classes in parallel while the preference is still pending, without changing non-teacher flows', async () => {
  api.getOpeningPreference.mockReturnValueOnce(new Promise(() => {}))
  const w = mountProfile()
  const other = mountProfile('LABORANT')
  try {
    await flushPromises()
    expect(w.get('[data-testid="profile-classes"]').text()).toContain('Kelas Sintetis')
    expect(w.get('[data-testid="opening-loading"]').text()).toContain('Memuat preferensi sesi')
    expect(other.find('[data-testid="opening-save"]').exists()).toBe(false)
    expect(api.getOpeningPreference).toHaveBeenCalledTimes(1)
    expect(api.listMyClasses).toHaveBeenCalledTimes(1)
    expect(api.saveOpeningPreference).not.toHaveBeenCalled()
  } finally {
    other.unmount()
    w.unmount()
  }
})

it.each(['initial', 'manual'])(
  'does not steal moved focus on a successful %s preference read',
  async (read) => {
    let finish!: () => void
    if (read === 'manual')
      api.getOpeningPreference.mockRejectedValueOnce(new Error('Synthetic outage'))
    api.getOpeningPreference.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = () => resolve({ opening_mode: 'automatic' })
      }),
    )
    const elsewhere = document.createElement('button')
    document.body.appendChild(elsewhere)
    const w = mountProfile('TEACHER', document.body)
    try {
      await flushPromises()
      if (read === 'manual') {
        const retry = w.get<HTMLButtonElement>('[data-testid="retry-opening-preference"]')
        retry.element.focus()
        await retry.trigger('click')
      }
      elsewhere.focus()
      finish()
      await flushPromises()
      expect(w.get<HTMLInputElement>('[data-testid="opening-automatic"]').element.checked).toBe(
        true,
      )
      expect(document.activeElement).toBe(elsewhere)
      expect(api.listMyClasses).toHaveBeenCalledTimes(1)
      expect(api.saveOpeningPreference).not.toHaveBeenCalled()
    } finally {
      w.unmount()
      elsewhere.remove()
    }
  },
)
