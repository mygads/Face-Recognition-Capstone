import { describe, expect, it, vi } from 'vitest'
import { retryExplicitBusy } from './browserCaptureRetry'

const ok = { outcome: 'recorded' }
const busy = { outcome: 'busy' }

describe('explicit busy retry', () => {
  it('retries at most twice with jittered, bounded backoff', async () => {
    const attempt = vi.fn().mockResolvedValue(busy)
    const wait = vi.fn().mockResolvedValue(undefined)
    const signal = new AbortController().signal
    expect(await retryExplicitBusy(attempt, signal, () => true, undefined, wait)).toEqual(busy)
    expect(attempt).toHaveBeenCalledTimes(3)
    expect(wait.mock.calls[0]?.[0]).toBeGreaterThanOrEqual(1000)
    expect(wait.mock.calls[0]?.[0]).toBeLessThan(1400)
    expect(wait.mock.calls[1]?.[0]).toBeGreaterThanOrEqual(2000)
    expect(wait.mock.calls[1]?.[0]).toBeLessThan(2400)
  })
  it('stops immediately after an accepted receipt', async () => {
    const attempt = vi.fn().mockResolvedValueOnce(busy).mockResolvedValueOnce(ok)
    const wait = vi.fn().mockResolvedValue(undefined)
    expect(
      await retryExplicitBusy(attempt, new AbortController().signal, () => true, undefined, wait),
    ).toEqual(ok)
    expect(attempt).toHaveBeenCalledTimes(2)
  })
  it('does not retry an ambiguous exception or a checking receipt', async () => {
    const signal = new AbortController().signal
    const fail = vi.fn().mockRejectedValue(new Error('network'))
    await expect(retryExplicitBusy(fail, signal, () => true)).rejects.toThrow('network')
    expect(fail).toHaveBeenCalledTimes(1)
    const checking = vi.fn().mockResolvedValue({ outcome: 'checking' })
    await retryExplicitBusy(checking, signal, () => true)
    expect(checking).toHaveBeenCalledTimes(1)
  })
  it('does not submit after face loss or abort during backoff', async () => {
    const attempt = vi.fn().mockResolvedValue(busy)
    const controller = new AbortController()
    let allowed = true
    await retryExplicitBusy(
      attempt,
      controller.signal,
      () => allowed,
      undefined,
      async () => {
        allowed = false
      },
    )
    expect(attempt).toHaveBeenCalledTimes(1)
    allowed = true
    await expect(
      retryExplicitBusy(
        attempt,
        controller.signal,
        () => allowed,
        undefined,
        async () => {
          controller.abort()
        },
      ),
    ).rejects.toBeDefined()
    expect(attempt).toHaveBeenCalledTimes(2)
  })
})
