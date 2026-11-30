/** Batas untuk satu permintaan agent, dari awal hingga body selesai dibaca. */
export const PREVIEW_TIMEOUT_MS = 10_000

export type PreviewResult<T> =
  | { ok: true; status: number; headers: Headers; data: T }
  | { ok: false; status: number; headers: Headers }

export async function fetchWithPreviewTimeout<T>(
  url: string,
  init: RequestInit,
  read: (response: Response) => Promise<T>,
  timeoutMs = PREVIEW_TIMEOUT_MS,
): Promise<PreviewResult<T>> {
  const caller = init.signal
  const controller = new AbortController()
  let timedOut = false
  const cancel = () => controller.abort()
  if (caller?.aborted) cancel()
  else caller?.addEventListener('abort', cancel, { once: true })
  const timer = setTimeout(() => {
    if (controller.signal.aborted) return
    timedOut = true
    controller.abort()
  }, timeoutMs)
  try {
    const response = await fetch(url, { ...init, signal: controller.signal })
    const { status, headers } = response
    if (!response.ok) {
      // These endpoints only use the status of failed requests; release their body.
      void response.body?.cancel().catch(() => undefined)
      return { ok: false, status, headers }
    }
    return { ok: true, status, headers, data: await read(response) }
  } catch (error) {
    if (!timedOut && caller?.aborted) throw error
    if (timedOut || (error instanceof DOMException && error.name === 'TimeoutError')) {
      throw new Error(
        'Agent preview tidak merespons tepat waktu. Periksa koneksi ke komputer AI_EDGE.',
        { cause: error },
      )
    }
    if (error instanceof TypeError) {
      throw new Error(
        'Agent preview tidak terjangkau. Pastikan aplikasi companion berjalan di komputer lab yang dipilih.',
        { cause: error },
      )
    }
    throw error
  } finally {
    clearTimeout(timer)
    caller?.removeEventListener('abort', cancel)
  }
}

export const previewJson = (response: Response): Promise<unknown> => response.json()
export const previewBlob = (response: Response): Promise<Blob> => response.blob()
