import { defineStore } from 'pinia'
import { ref } from 'vue'
import {
  ApiError,
  changePassword,
  endOperatorSession,
  getCurrentAccount,
  loginWithPassword,
  refreshOperatorSession,
  type AccessToken,
  type AuthenticatedAccount,
} from '../api/client'

const REFRESH_RETRY_DELAY_MS = 5_000

function isTemporaryRefreshFailure(error: unknown): boolean {
  return (
    error instanceof ApiError && (error.status === 0 || error.status === 408 || error.status >= 500)
  )
}

export const useAuthStore = defineStore('auth', () => {
  const accessToken = ref<string | null>(null)
  const expiresAt = ref<number | null>(null)
  const account = ref<AuthenticatedAccount | null>(null)
  const passwordChangeRequired = ref(false)
  const isLoading = ref(false)
  const errorMessage = ref<string | null>(null)
  let expiryTimer: ReturnType<typeof setTimeout> | undefined
  let recoveryDeadline: ReturnType<typeof setTimeout> | undefined
  let restoreAttempted = false
  let refreshPromise: Promise<boolean> | undefined
  let sessionGeneration = 0
  let onSessionExpired: () => void = () => undefined

  function clearRecoveryDeadline(): void {
    if (recoveryDeadline !== undefined) clearTimeout(recoveryDeadline)
    recoveryDeadline = undefined
  }

  function clearSession(): void {
    // Logout, explicit login and password changes supersede an older renewal.
    sessionGeneration += 1
    refreshPromise = undefined
    clearRecoveryDeadline()
    if (expiryTimer !== undefined) clearTimeout(expiryTimer)
    expiryTimer = undefined
    accessToken.value = null
    expiresAt.value = null
    account.value = null
    passwordChangeRequired.value = false
  }

  function setSessionExpiredHandler(handler: () => void): void {
    onSessionExpired = handler
  }

  function endExpiredSession(notifyFailure: boolean): void {
    clearSession()
    restoreAttempted = true
    if (notifyFailure) onSessionExpired()
  }

  function scheduleRefresh(delay: number, retry = false): void {
    if (expiryTimer !== undefined) clearTimeout(expiryTimer)
    const generation = sessionGeneration
    expiryTimer = setTimeout(() => {
      if (generation !== sessionGeneration) return
      expiryTimer = undefined
      if (retry && !hasActiveSession()) {
        endExpiredSession(true)
        return
      }
      void refreshSession(true)
    }, delay)
  }

  function retryRefreshWithin(remaining: number): void {
    if (recoveryDeadline === undefined) {
      const generation = sessionGeneration
      // A retry may hang past expiry. The original token lifetime, not the
      // request timeout, limits how long the old authenticated view remains.
      recoveryDeadline = setTimeout(() => {
        if (generation === sessionGeneration) endExpiredSession(true)
      }, remaining)
    }
    scheduleRefresh(Math.min(REFRESH_RETRY_DELAY_MS, remaining), true)
  }

  function setAccessToken(token: AccessToken): void {
    clearRecoveryDeadline()
    restoreAttempted = false
    accessToken.value = token.access_token
    expiresAt.value = Date.now() + token.expires_in_seconds * 1000
    passwordChangeRequired.value = Boolean(token.password_change_required)
    scheduleRefresh(Math.max(1_000, token.expires_in_seconds * 1000 - 30_000))
  }

  function getValidAccessToken(): string | null {
    if (!accessToken.value || !expiresAt.value || expiresAt.value <= Date.now()) {
      return null
    }
    return accessToken.value
  }

  function hasActiveSession(): boolean {
    return getValidAccessToken() !== null
  }

  async function logout(): Promise<void> {
    restoreAttempted = true
    clearSession()
    errorMessage.value = null
    await endOperatorSession().catch(() => undefined)
  }

  function handleRejectedAccessToken(): void {
    clearSession()
    restoreAttempted = false
  }

  async function refreshSession(notifyFailure = false): Promise<boolean> {
    if (refreshPromise) return refreshPromise
    const generation = sessionGeneration
    refreshPromise = (async () => {
      let renewalReceived = false
      try {
        const token = await refreshOperatorSession()
        if (generation !== sessionGeneration) return false
        renewalReceived = true
        setAccessToken(token)
        if (passwordChangeRequired.value) {
          account.value = null
        } else {
          const nextAccount = await getCurrentAccount()
          if (generation !== sessionGeneration) return false
          account.value = nextAccount
        }
        return true
      } catch (error) {
        if (generation !== sessionGeneration) return false
        const remaining = (expiresAt.value ?? 0) - Date.now()
        if (
          notifyFailure &&
          !renewalReceived &&
          remaining > 0 &&
          isTemporaryRefreshFailure(error)
        ) {
          // The previous access token is unchanged; a failure is not proof the
          // session ended. Do not retry after its original expiry.
          retryRefreshWithin(remaining)
        } else {
          endExpiredSession(notifyFailure)
        }
        return false
      } finally {
        if (generation === sessionGeneration) refreshPromise = undefined
      }
    })()
    return refreshPromise
  }

  async function restoreSession(): Promise<void> {
    if (hasActiveSession() || restoreAttempted) return
    restoreAttempted = true
    await refreshSession()
  }

  async function login(email: string, password: string): Promise<void> {
    clearSession()
    restoreAttempted = true
    errorMessage.value = null
    isLoading.value = true

    try {
      const token = await loginWithPassword(email, password)
      setAccessToken(token)
      if (passwordChangeRequired.value) return
      account.value = await getCurrentAccount()
    } catch (error) {
      clearSession()
      restoreAttempted = true
      if (error instanceof ApiError && error.status === 401) {
        errorMessage.value = 'Email atau kata sandi tidak valid.'
      } else if (error instanceof ApiError && error.status === 429) {
        // Server menolak karena rate-limit: tampilkan pesannya (sudah
        // Bahasa Indonesia) agar pengguna tahu kapan boleh mencoba lagi.
        errorMessage.value = error.message || 'Terlalu banyak percobaan masuk. Coba lagi sebentar.'
      } else {
        errorMessage.value = 'Tidak dapat masuk saat ini. Periksa koneksi lalu coba lagi.'
      }
      throw error
    } finally {
      isLoading.value = false
    }
  }

  async function updatePassword(currentPassword: string, newPassword: string): Promise<void> {
    await changePassword({
      current_password: currentPassword,
      new_password: newPassword,
    })
    restoreAttempted = true
    clearSession()
  }

  return {
    accessToken,
    expiresAt,
    account,
    passwordChangeRequired,
    isLoading,
    errorMessage,
    setSessionExpiredHandler,
    getValidAccessToken,
    hasActiveSession,
    restoreSession,
    handleRejectedAccessToken,
    login,
    logout,
    updatePassword,
  }
})
