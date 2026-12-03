import { delay } from './browserCaptureFrames'

/**
 * Only retry an explicit terminal busy receipt. Never retransmit a possibly
 * committed attempt or an old frame burst. Caller captures fresh frames and
 * creates a fresh attempt ID on every invocation.
 */
export async function retryExplicitBusy<T extends { outcome: string }>(
  attempt: () => Promise<T>,
  signal: AbortSignal,
  mayRetry: () => boolean,
  onBackoff: () => void = () => undefined,
  wait: (ms: number, signal: AbortSignal) => Promise<void> = delay,
): Promise<T> {
  signal.throwIfAborted()
  let result = await attempt()
  for (const base of [1000, 2000]) {
    signal.throwIfAborted()
    if (result.outcome !== 'busy' || !mayRetry()) return result
    onBackoff()
    await wait(base + Math.floor(Math.random() * 400), signal)
    signal.throwIfAborted()
    if (!mayRetry()) return result
    result = await attempt()
  }
  return result
}
