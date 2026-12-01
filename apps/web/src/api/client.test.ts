import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  ApiError,
  apiTimeout,
  fetchWithTimeout,
  streamDisplayUpdates,
  toTransportError,
} from './client'

describe('api client timeout', () => {
  afterEach(() => {
    apiTimeout.milliseconds = 30_000
    vi.unstubAllGlobals()
  })

  it('menggagalkan request yang menggantung setelah batas waktu', async () => {
    apiTimeout.milliseconds = 5
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (_input: RequestInfo | URL, init?: RequestInit) =>
          new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener('abort', () => {
              reject(new DOMException('The operation was aborted.', 'AbortError'))
            })
          }),
      ),
    )
    await expect(fetchWithTimeout(new Request('http://localhost/api/x'))).rejects.toMatchObject({
      name: 'AbortError',
    })
  })

  it('meloloskan respons cepat tanpa abort', async () => {
    apiTimeout.milliseconds = 1_000
    const response = new Response('{}', { status: 200 })
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve(response)),
    )
    await expect(fetchWithTimeout(new Request('http://localhost/api/x'))).resolves.toBe(response)
  })

  it('meneruskan abort milik penelepon', async () => {
    const controller = new AbortController()
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (_input: RequestInfo | URL, init?: RequestInit) =>
          new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener('abort', () => {
              reject(new DOMException('The operation was aborted.', 'AbortError'))
            })
          }),
      ),
    )
    const pending = fetchWithTimeout(
      new Request('http://localhost/api/x', { signal: controller.signal }),
    )
    controller.abort()
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
  })

  it('memakai pagu kustom saat diminta', async () => {
    apiTimeout.milliseconds = 1_000
    const response = new Response('{}', { status: 200 })
    let observedSignal: AbortSignal | undefined
    vi.stubGlobal(
      'fetch',
      vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
        observedSignal = init?.signal ?? undefined
        return Promise.resolve(response)
      }),
    )
    await fetchWithTimeout(new Request('http://localhost/api/x'), 50)
    expect(observedSignal).toBeInstanceOf(AbortSignal)
  })

  it('memetakan AbortError ke request_timeout', () => {
    const failure = toTransportError(new DOMException('aborted', 'AbortError'))
    expect(failure).toBeInstanceOf(ApiError)
    expect(failure.code).toBe('request_timeout')
  })

  it('memetakan galat jaringan ke network_error', () => {
    const failure = toTransportError(new TypeError('Failed to fetch'))
    expect(failure).toBeInstanceOf(ApiError)
    expect(failure.code).toBe('network_error')
  })
})

describe('bounded JSON response consumption', () => {
  const bytes = [new Blob(['synthetic'], { type: 'image/jpeg' })]
  const student = 'synthetic-student'
  const NativeRequest = globalThis.Request

  async function stubStreamingFetch(status = 200, stalledAt: 'headers' | 'body' = 'body') {
    let signal: AbortSignal | null | undefined
    // Browser Request resolves relative API URLs; Node Request in jsdom does not.
    vi.stubGlobal(
      'Request',
      class extends NativeRequest {
        constructor(input: RequestInfo | URL, init?: RequestInit) {
          super(typeof input === 'string' ? new URL(input, 'http://localhost') : input, init)
        }
      },
    )
    vi.stubGlobal(
      'fetch',
      vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
        signal = init?.signal
        if (stalledAt === 'headers') {
          return new Promise<Response>((_resolve, reject) => {
            signal?.addEventListener(
              'abort',
              () => reject(new DOMException('Request canceled', 'AbortError')),
              { once: true },
            )
          })
        }
        const partial = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(new TextEncoder().encode('{'))
            signal?.addEventListener(
              'abort',
              () => {
                controller.error(new DOMException('Body canceled', 'AbortError'))
              },
              { once: true },
            )
          },
        })
        return Promise.resolve(
          new Response(partial, {
            status,
            headers: { 'Content-Type': 'application/json' },
          }),
        )
      }),
    )
    vi.resetModules()
    const client = await import('./client')
    return { captured: () => signal, client }
  }

  afterEach(() => {
    apiTimeout.milliseconds = 30_000
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it.each(['lab snapshot', 'kiosk snapshot', 'laboratories', 'screens'] as const)(
    'bounds a stalled kiosk startup %s body after headers',
    async (lookup) => {
      vi.useFakeTimers()
      const { captured, client } = await stubStreamingFetch()
      client.apiTimeout.milliseconds = 30
      const outcome = vi.fn()
      const loaders = {
        'lab snapshot': () => client.getPublicDisplay('synthetic-token'),
        'kiosk snapshot': () => client.getKioskDisplay('synthetic-token'),
        laboratories: () => client.listPublicLaboratories(),
        screens: () => client.listPublicKioskScreens('synthetic-lab'),
      }
      void loaders[lookup]().then(outcome, outcome)
      await vi.advanceTimersByTimeAsync(29)
      expect(outcome).not.toHaveBeenCalled()
      expect(captured()?.aborted).toBe(false)
      await vi.advanceTimersByTimeAsync(1)
      expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
      expect(captured()?.aborted).toBe(true)
      expect(fetch).toHaveBeenCalledTimes(1)
    },
  )

  it.each(['lab', 'kiosk'] as const)(
    'bounds a stalled %s token rotation body without issuing another request',
    async (kind) => {
      vi.useFakeTimers()
      const { captured, client } = await stubStreamingFetch()
      client.apiTimeout.milliseconds = 30
      const outcome = vi.fn()
      const rotate =
        kind === 'lab' ? client.rotatePublicDisplaySession : client.rotateKioskDisplaySession
      void rotate('synthetic-token').then(outcome, outcome)
      await vi.advanceTimersByTimeAsync(30)
      expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
      expect(captured()?.aborted).toBe(true)
      expect(fetch).toHaveBeenCalledTimes(1)
    },
  )

  it('still bounds unavailable headers when a kiosk snapshot never responds', async () => {
    vi.useFakeTimers()
    const { captured, client } = await stubStreamingFetch(200, 'headers')
    client.apiTimeout.milliseconds = 30
    const outcome = vi.fn()
    void client.getKioskDisplay('synthetic-token').then(outcome, outcome)
    await vi.advanceTimersByTimeAsync(30)
    expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
    expect(captured()?.aborted).toBe(true)
  })

  it('cancels a stalled kiosk snapshot body when the caller leaves', async () => {
    const { captured, client } = await stubStreamingFetch()
    const controller = new AbortController()
    const outcome = vi.fn()
    const pending = client.getKioskDisplay('synthetic-token', true, controller.signal)
    void pending.then(outcome, outcome)
    await new Promise((resolve) => setTimeout(resolve, 0))
    controller.abort()
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
    expect(captured()?.aborted).toBe(true)
  })

  it('bounds a schedule list JSON read that stalls after headers', async () => {
    vi.useFakeTimers()
    const { captured, client } = await stubStreamingFetch()
    client.apiTimeout.milliseconds = 30
    const outcome = vi.fn()
    void client.listSchedules({ limit: 10, offset: 0 }).then(outcome, outcome)
    await vi.advanceTimersByTimeAsync(29)
    expect(outcome).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
    expect(captured()?.aborted).toBe(true)
  })

  it('bounds a roster JSON body that stalls after headers', async () => {
    vi.useFakeTimers()
    const { captured, client } = await stubStreamingFetch()
    client.apiTimeout.milliseconds = 30
    const outcome = vi.fn()
    void client.getMyClass('synthetic-class').then(outcome, outcome)
    await vi.advanceTimersByTimeAsync(29)
    expect(outcome).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
    expect(captured()?.aborted).toBe(true)
  })

  it('bounds an audit activity JSON body that stalls after headers', async () => {
    vi.useFakeTimers()
    const { captured, client } = await stubStreamingFetch()
    client.apiTimeout.milliseconds = 30
    const outcome = vi.fn()
    void client.listAuditActivity({ offset: 20 }).then(outcome, outcome)
    await vi.advanceTimersByTimeAsync(29)
    expect(outcome).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
    expect(captured()?.aborted).toBe(true)
  })

  const exportQuery = { starts_on: '2026-10-01', ends_on: '2026-10-31', student_number: 'QA-42' }

  it.each([200, 503])('bounds a stalled report export body after HTTP %s', async (status) => {
    vi.useFakeTimers()
    const { captured, client } = await stubStreamingFetch(status)
    const outcome = vi.fn()
    void client.downloadAttendanceReport(exportQuery, 'csv').then(outcome, outcome)
    await vi.advanceTimersByTimeAsync(119_999)
    expect(outcome).not.toHaveBeenCalled()
    expect(captured()?.aborted).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
    expect(captured()?.aborted).toBe(true)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it.each([
    [206, 'bytes 0-5/100', 'stub data'],
    [200, 'bytes 0-5/100', 'stub data'],
    [200, null, ''],
  ] as const)(
    'rejects explicit partial or empty downloads (HTTP %s, range %s)',
    async (status, range, bytes) => {
      const { client } = await stubStreamingFetch()
      vi.stubGlobal(
        'fetch',
        vi.fn(
          async () =>
            new Response(bytes, {
              status,
              headers: range ? { 'Content-Range': range } : {},
            }),
        ),
      )
      await expect(client.downloadAttendanceReport(exportQuery, 'xlsx')).rejects.toMatchObject({
        code: 'incomplete_report_export',
      })
      expect(fetch).toHaveBeenCalledTimes(1)
    },
  )

  it('rejects an interrupted stream instead of returning the partial export bytes', async () => {
    const { client } = await stubStreamingFetch()
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(
            new ReadableStream<Uint8Array>({
              start(controller) {
                controller.enqueue(new TextEncoder().encode('synthetic,prefix'))
                controller.error(new TypeError('Transfer ended early'))
              },
            }),
          ),
      ),
    )
    await expect(client.downloadAttendanceReport(exportQuery, 'csv')).rejects.toMatchObject({
      code: 'network_error',
    })
  })

  it('bounds JSON decoding for the opening policy GET', async () => {
    vi.useFakeTimers()
    const { captured, client } = await stubStreamingFetch()
    client.apiTimeout.milliseconds = 30
    const outcome = vi.fn()
    void client.getSessionOpeningPolicy().then(outcome, outcome)
    await vi.advanceTimersByTimeAsync(30)
    expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
    expect(captured()?.aborted).toBe(true)
  })

  it('bounds JSON decoding for the EWS policy GET', async () => {
    vi.useFakeTimers()
    const { captured, client } = await stubStreamingFetch()
    client.apiTimeout.milliseconds = 30
    const outcome = vi.fn()
    void client.getAtRiskPolicy().then(outcome, outcome)
    await vi.advanceTimersByTimeAsync(30)
    expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
    expect(captured()?.aborted).toBe(true)
  })

  it.each([200, 503])('times out a confirm body stalled after HTTP %s', async (status) => {
    vi.useFakeTimers()
    const { captured, client } = await stubStreamingFetch(status)
    client.apiTimeout.milliseconds = 30
    const outcome = vi.fn()
    const pending = client.confirmEnrollmentCaptures(student, bytes, 'synthetic-receipt').then(
      () => outcome('success'),
      (error) => outcome(error),
    )
    await vi.advanceTimersByTimeAsync(29)
    expect(outcome).not.toHaveBeenCalled()
    expect(captured()?.aborted).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(outcome).toHaveBeenCalledWith(
      expect.objectContaining({
        status: 0,
        code: 'request_timeout',
      }),
    )
    expect(captured()?.aborted).toBe(true)
    await pending
  })

  it('bounds a stalled student-import reply without resending the write', async () => {
    vi.useFakeTimers()
    const { captured, client } = await stubStreamingFetch(201)
    client.apiTimeout.milliseconds = 30
    const outcome = vi.fn()
    const pending = client
      .commitStudentImport(new File(['test'], 'test.csv'), {
        student_number_column: 'NIS',
        full_name_column: 'Nama',
        class_code_column: 'Kelas',
      })
      .then(
        () => outcome('success'),
        (error) => outcome(error),
      )
    await vi.advanceTimersByTimeAsync(29)
    expect(outcome).not.toHaveBeenCalled()
    expect(captured()?.aborted).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(outcome).toHaveBeenCalledWith(
      expect.objectContaining({ status: 0, code: 'request_timeout' }),
    )
    expect(captured()?.aborted).toBe(true)
    expect(fetch).toHaveBeenCalledTimes(1)
    await pending
  })

  it('aborts a partial review body when the operator cancels', async () => {
    const { captured, client } = await stubStreamingFetch()
    const cancel = new AbortController()
    const pending = client.reviewEnrollmentCaptures(student, bytes, cancel.signal).then(
      () => null,
      (error: unknown) => error,
    )
    await new Promise((resolve) => setTimeout(resolve, 0))
    cancel.abort()
    expect(await pending).toMatchObject({ code: 'request_timeout' })
    expect(captured()?.aborted).toBe(true)
  })

  it.each(['class status', 'active templates'] as const)(
    'bounds a stalled enrollment %s response body too',
    async (lookup) => {
      vi.useFakeTimers()
      const { client } = await stubStreamingFetch()
      client.apiTimeout.milliseconds = 30
      const outcome = vi.fn()
      const pending = (
        lookup === 'class status'
          ? client.listClassEnrollmentStatus('synthetic-class')
          : client.listFaceTemplates('synthetic-student')
      ).then(
        () => outcome('success'),
        (error) => outcome(error),
      )
      await vi.advanceTimersByTimeAsync(30)
      expect(outcome).toHaveBeenCalledWith(expect.objectContaining({ code: 'request_timeout' }))
      await pending
    },
  )
})

it('only signals completed Core ping lines even across chunks and CRLF', async () => {
  const encoder = new TextEncoder()
  const onPing = vi.fn()
  const onEvent = vi.fn()
  vi.stubGlobal(
    'fetch',
    vi.fn(
      async () =>
        new Response(
          new ReadableStream<Uint8Array>({
            start(stream) {
              for (const chunk of [
                ': noop\n: pin',
                'g\r',
                '\n\n: ping extra\n\nevent: snapshot\ndata: {}\n\n',
              ]) {
                stream.enqueue(encoder.encode(chunk))
              }
              stream.close()
            },
          }),
        ),
    ),
  )
  try {
    await streamDisplayUpdates(
      'http://localhost/api/x',
      'synthetic',
      new AbortController().signal,
      onEvent,
      onPing,
    )
    expect(onPing).toHaveBeenCalledTimes(1)
    expect(onEvent).toHaveBeenCalledExactlyOnceWith('snapshot', '{}', expect.any(Function))
  } finally {
    vi.unstubAllGlobals()
  }
})
