import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  ApiError,
  changePassword,
  endOperatorSession,
  getCurrentAccount,
  loginWithPassword,
  refreshOperatorSession,
} from '../api/client'
import { useAuthStore } from './auth'

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    changePassword: vi.fn(),
    endOperatorSession: vi.fn(),
    getCurrentAccount: vi.fn(),
    loginWithPassword: vi.fn(),
    refreshOperatorSession: vi.fn(),
  }
})

const accountFixture = {
  id: '9c6c68d0-9b70-4c80-a9bd-15c2a55ecb27',
  email: 'teacher@example.test',
  full_name: 'Test Teacher',
  roles: ['TEACHER'],
  must_change_password: false,
  permissions: [],
}

describe('auth store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    vi.mocked(endOperatorSession).mockResolvedValue()
  })

  afterEach(async () => {
    await useAuthStore().logout()
  })

  it('keeps a successful session in memory and loads the current account', async () => {
    vi.mocked(loginWithPassword).mockResolvedValue({
      access_token: 'unit-fixture-access-token',
      token_type: 'bearer',
      expires_in_seconds: 60,
      password_change_required: false,
    })
    vi.mocked(getCurrentAccount).mockResolvedValue(accountFixture)
    const auth = useAuthStore()

    await auth.login('teacher@example.test', 'unit-fixture-password')

    expect(auth.account?.roles).toEqual(['TEACHER'])
    expect(auth.hasActiveSession()).toBe(true)
    expect(Boolean(auth.getValidAccessToken())).toBe(true)
    expect(localStorage.length).toBe(0)
  })

  it('keeps the bootstrap token limited to the forced password-change flow', async () => {
    vi.mocked(loginWithPassword).mockResolvedValue({
      access_token: 'unit-fixture-bootstrap-token',
      token_type: 'bearer',
      expires_in_seconds: 60,
      password_change_required: true,
    })
    const auth = useAuthStore()

    await auth.login('admin@local.test', 'unit-fixture-temporary-password')

    expect(auth.passwordChangeRequired).toBe(true)
    expect(auth.account).toBeNull()
    expect(auth.hasActiveSession()).toBe(true)
    expect(getCurrentAccount).not.toHaveBeenCalled()
  })

  it('keeps a still-valid operator session through a temporary refresh outage and retries', async () => {
    vi.useFakeTimers()
    try {
      vi.mocked(loginWithPassword).mockResolvedValue({
        access_token: 'unit-fixture-first-token',
        token_type: 'bearer',
        expires_in_seconds: 60,
        password_change_required: false,
      })
      vi.mocked(getCurrentAccount).mockResolvedValue(accountFixture)
      vi.mocked(refreshOperatorSession)
        .mockRejectedValueOnce(new ApiError(503, 'unavailable', 'Core API sedang tidak tersedia.'))
        .mockResolvedValueOnce({
          access_token: 'unit-fixture-next-token',
          token_type: 'bearer',
          expires_in_seconds: 900,
          password_change_required: false,
        })
      const auth = useAuthStore()
      const expired = vi.fn()
      auth.setSessionExpiredHandler(expired)
      await auth.login('teacher@example.test', 'unit-fixture-password')

      await vi.advanceTimersByTimeAsync(30_000)
      expect(refreshOperatorSession).toHaveBeenCalledOnce()
      expect(auth.getValidAccessToken()).toBe('unit-fixture-first-token')
      expect(auth.account?.email).toBe(accountFixture.email)
      expect(expired).not.toHaveBeenCalled()

      await vi.advanceTimersByTimeAsync(5_000)
      expect(refreshOperatorSession).toHaveBeenCalledTimes(2)
      expect(auth.getValidAccessToken()).toBe('unit-fixture-next-token')
      expect(auth.account?.email).toBe(accountFixture.email)
      expect(expired).not.toHaveBeenCalled()
      await auth.logout()
    } finally {
      vi.useRealTimers()
    }
  })

  it('stops retrying when a temporary outage lasts through session expiry', async () => {
    vi.useFakeTimers()
    try {
      vi.mocked(loginWithPassword).mockResolvedValue({
        access_token: 'unit-fixture-expiring-token',
        token_type: 'bearer',
        expires_in_seconds: 60,
        password_change_required: false,
      })
      vi.mocked(getCurrentAccount).mockResolvedValue(accountFixture)
      vi.mocked(refreshOperatorSession).mockRejectedValue(
        new ApiError(0, 'network_error', 'Koneksi terputus.'),
      )
      const auth = useAuthStore()
      const expired = vi.fn()
      auth.setSessionExpiredHandler(expired)
      await auth.login('teacher@example.test', 'unit-fixture-password')

      await vi.advanceTimersByTimeAsync(55_000)
      expect(refreshOperatorSession).toHaveBeenCalledTimes(6)
      expect(expired).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(5_000)
      expect(refreshOperatorSession).toHaveBeenCalledTimes(6)
      expect(expired).toHaveBeenCalledOnce()
      expect(auth.hasActiveSession()).toBe(false)
      expect(auth.account).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('ends the UI session at its original expiry when a refresh retry hangs', async () => {
    vi.useFakeTimers()
    try {
      vi.mocked(loginWithPassword).mockResolvedValue({
        access_token: 'unit-fixture-expiring-token',
        token_type: 'bearer',
        expires_in_seconds: 60,
        password_change_required: false,
      })
      vi.mocked(getCurrentAccount).mockResolvedValue(accountFixture)
      vi.mocked(refreshOperatorSession)
        .mockRejectedValueOnce(new ApiError(0, 'network_error', 'Koneksi terputus.'))
        .mockImplementationOnce(() => new Promise(() => {}))
      const auth = useAuthStore()
      const expired = vi.fn()
      auth.setSessionExpiredHandler(expired)
      await auth.login('teacher@example.test', 'unit-fixture-password')

      await vi.advanceTimersByTimeAsync(59_999)
      expect(refreshOperatorSession).toHaveBeenCalledTimes(2)
      expect(auth.hasActiveSession()).toBe(true)
      expect(expired).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(1)
      expect(auth.hasActiveSession()).toBe(false)
      expect(auth.account).toBeNull()
      expect(expired).toHaveBeenCalledOnce()
    } finally {
      vi.useRealTimers()
    }
  })

  it('ends the existing UI session immediately when renewal definitively rejects it', async () => {
    vi.useFakeTimers()
    try {
      vi.mocked(loginWithPassword).mockResolvedValue({
        access_token: 'unit-fixture-current-token',
        token_type: 'bearer',
        expires_in_seconds: 60,
        password_change_required: false,
      })
      vi.mocked(getCurrentAccount).mockResolvedValue(accountFixture)
      vi.mocked(refreshOperatorSession).mockRejectedValue(
        new ApiError(401, 'browser_session_invalid', 'Sesi tidak valid.'),
      )
      const auth = useAuthStore()
      const expired = vi.fn()
      auth.setSessionExpiredHandler(expired)
      await auth.login('teacher@example.test', 'unit-fixture-password')

      await vi.advanceTimersByTimeAsync(30_000)
      expect(auth.hasActiveSession()).toBe(false)
      expect(auth.account).toBeNull()
      expect(expired).toHaveBeenCalledOnce()
      await vi.advanceTimersByTimeAsync(30_000)
      expect(refreshOperatorSession).toHaveBeenCalledOnce()
    } finally {
      vi.useRealTimers()
    }
  })

  it('cancels a pending offline retry when the operator logs out', async () => {
    vi.useFakeTimers()
    try {
      vi.mocked(loginWithPassword).mockResolvedValue({
        access_token: 'unit-fixture-one-token',
        token_type: 'bearer',
        expires_in_seconds: 60,
        password_change_required: false,
      })
      vi.mocked(getCurrentAccount).mockResolvedValue(accountFixture)
      vi.mocked(refreshOperatorSession).mockRejectedValue(
        new ApiError(0, 'network_error', 'Koneksi terputus.'),
      )
      const auth = useAuthStore()
      const expired = vi.fn()
      auth.setSessionExpiredHandler(expired)
      await auth.login('teacher@example.test', 'unit-fixture-password')

      await vi.advanceTimersByTimeAsync(30_000)
      expect(auth.hasActiveSession()).toBe(true)
      await auth.logout()
      await vi.advanceTimersByTimeAsync(30_000)
      expect(refreshOperatorSession).toHaveBeenCalledOnce()
      expect(auth.hasActiveSession()).toBe(false)
      expect(expired).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('restores a session from the HttpOnly cookie after a page reload', async () => {
    vi.mocked(refreshOperatorSession).mockResolvedValue({
      access_token: 'unit-fixture-refreshed-token',
      token_type: 'bearer',
      expires_in_seconds: 900,
      password_change_required: false,
    })
    vi.mocked(getCurrentAccount).mockResolvedValue(accountFixture)
    const auth = useAuthStore()

    await auth.restoreSession()

    expect(refreshOperatorSession).toHaveBeenCalledOnce()
    expect(auth.account?.email).toBe('teacher@example.test')
    expect(auth.getValidAccessToken()).toBe('unit-fixture-refreshed-token')
    expect(auth.hasActiveSession()).toBe(true)
    expect(localStorage.length).toBe(0)
  })

  it('does not restore a session when the server rejects the cookie', async () => {
    vi.mocked(refreshOperatorSession).mockRejectedValue(
      new ApiError(401, 'unauthorized', 'Authentication is required.'),
    )
    const auth = useAuthStore()

    await auth.restoreSession()

    expect(refreshOperatorSession).toHaveBeenCalledOnce()
    expect(auth.hasActiveSession()).toBe(false)
    expect(auth.account).toBeNull()
  })

  it('changes the password through the API then clears the current session', async () => {
    vi.mocked(changePassword).mockResolvedValue({
      password_changed: true,
      sign_in_again: true,
    })
    const auth = useAuthStore()
    auth.$patch({
      accessToken: 'unit-fixture-access-token',
      expiresAt: Date.now() + 60_000,
      account: accountFixture,
    })

    await auth.updatePassword('old-unit-password', 'new-unit-password-123')

    expect(changePassword).toHaveBeenCalledWith({
      current_password: 'old-unit-password',
      new_password: 'new-unit-password-123',
    })
    expect(auth.hasActiveSession()).toBe(false)
    expect(auth.account).toBeNull()
  })

  it('clears session state and shows a safe message after failed login', async () => {
    vi.mocked(loginWithPassword).mockRejectedValue(
      new ApiError(401, 'unauthorized', 'Authentication is required.'),
    )
    const auth = useAuthStore()

    await expect(
      auth.login('teacher@example.test', 'invalid-unit-password'),
    ).rejects.toBeInstanceOf(ApiError)

    expect(auth.hasActiveSession()).toBe(false)
    expect(auth.errorMessage).toBe('Email atau kata sandi tidak valid.')
    expect(Boolean(auth.accessToken)).toBe(false)
  })

  it('shows the server message when login is rate-limited', async () => {
    vi.mocked(loginWithPassword).mockRejectedValue(
      new ApiError(
        429,
        'auth_login_rate_limit_exceeded',
        'Terlalu banyak percobaan masuk untuk akun ini. Coba lagi sebentar.',
      ),
    )
    const auth = useAuthStore()

    await expect(
      auth.login('teacher@example.test', 'unit-fixture-password'),
    ).rejects.toBeInstanceOf(ApiError)

    expect(auth.hasActiveSession()).toBe(false)
    expect(auth.errorMessage).toBe(
      'Terlalu banyak percobaan masuk untuk akun ini. Coba lagi sebentar.',
    )
  })
})
