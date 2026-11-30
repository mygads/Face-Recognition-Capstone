import { afterEach, describe, expect, it, vi } from 'vitest'
import { fetchWithPreviewTimeout, previewBlob, previewJson } from './previewFetch'

describe('preview fetch timeout', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  function pending(signal: AbortSignal | null | undefined) {
    return new Promise<never>((_resolve, reject) => {
      const abort = () => reject(new DOMException('Aborted', 'AbortError'))
      if (signal?.aborted) abort()
      else signal?.addEventListener('abort', abort, { once: true })
    })
  }

  it('bounds header wait, even when the caller also passes a signal', async () => {
    vi.useFakeTimers()
    const caller = new AbortController()
    vi.stubGlobal(
      'fetch',
      vi.fn((_url: string, init: RequestInit) => pending(init.signal)),
    )
    const failure = expect(
      fetchWithPreviewTimeout('/status', { signal: caller.signal }, previewJson, 5),
    ).rejects.toThrow('tidak merespons tepat waktu')
    await vi.advanceTimersByTimeAsync(5)
    await failure
    expect(caller.signal.aborted).toBe(false)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('maps a native browser TimeoutError and a disconnected agent separately', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockRejectedValueOnce(new DOMException('Timed out', 'TimeoutError'))
        .mockRejectedValueOnce(new TypeError('Failed to fetch')),
    )
    await expect(fetchWithPreviewTimeout('/status', {}, previewJson)).rejects.toThrow(
      'tidak merespons tepat waktu',
    )
    await expect(fetchWithPreviewTimeout('/status', {}, previewJson)).rejects.toThrow(
      'tidak terjangkau',
    )
  })

  it('works without static AbortSignal.timeout or any, and honors future caller abort', async () => {
    const caller = new AbortController()
    const remove = vi.spyOn(caller.signal, 'removeEventListener')
    vi.stubGlobal('AbortSignal', class {})
    const request = vi.fn((_url: string, init: RequestInit) => pending(init.signal))
    vi.stubGlobal('fetch', request)
    const waiting = fetchWithPreviewTimeout('/frame.jpg', { signal: caller.signal }, previewBlob)
    expect(request).toHaveBeenCalledTimes(1)
    caller.abort()
    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    expect(remove).toHaveBeenCalledWith('abort', expect.any(Function))
  })

  it.each(['json', 'blob'] as const)(
    'bounds stalled %s body after headers arrived',
    async (kind) => {
      vi.useFakeTimers()
      const body = vi.fn()
      vi.stubGlobal(
        'fetch',
        vi.fn((_url: string, init: RequestInit) => {
          body.mockImplementation(() => pending(init.signal))
          return Promise.resolve({ ok: true, status: 200, headers: new Headers(), [kind]: body })
        }),
      )
      const failure = expect(
        fetchWithPreviewTimeout(
          '/resource',
          {},
          (r) => (kind === 'json' ? previewJson(r) : previewBlob(r)),
          7,
        ),
      ).rejects.toThrow('tidak merespons tepat waktu')
      await vi.advanceTimersByTimeAsync(6)
      expect(body).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(1)
      await failure
      expect(vi.getTimerCount()).toBe(0)
    },
  )

  it('returns status/headers and parsed data, skips unused error bodies, and clears deadlines', async () => {
    vi.useFakeTimers()
    const cancel = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValueOnce(new Response('{"ok":1}', { headers: { 'x-frame': '41' } }))
        .mockResolvedValueOnce({
          ok: false,
          status: 401,
          headers: new Headers(),
          body: { cancel },
        }),
    )
    const result = await fetchWithPreviewTimeout('/status', {}, previewJson)
    expect(result).toMatchObject({ ok: true, status: 200, data: { ok: 1 } })
    expect(result.headers.get('x-frame')).toBe('41')
    expect(await fetchWithPreviewTimeout('/status', {}, previewJson)).toMatchObject({
      ok: false,
      status: 401,
    })
    expect(cancel).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  })
})
