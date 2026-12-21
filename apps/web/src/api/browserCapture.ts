import type { components } from './generated/schema'
import { browserCaptureRequest } from './client'

export type CaptureCapabilities = components['schemas']['BrowserCaptureCapabilities']
export type CaptureLease = components['schemas']['BrowserCaptureLeaseResponse']
export type CaptureReceipt = components['schemas']['BrowserCaptureReceipt']

export const getCaptureCapabilities = (kioskGrant?: string) =>
  browserCaptureRequest<CaptureCapabilities>(
    'capabilities',
    'GET',
    undefined,
    undefined,
    kioskGrant,
  )

export const openCaptureLease = (sessionId: string, signal?: AbortSignal, kioskGrant?: string) =>
  browserCaptureRequest<CaptureLease>(
    'leases',
    'POST',
    { session_id: sessionId, supervised: true },
    signal,
    kioskGrant,
  )

export const renewCaptureLease = (leaseId: string, signal?: AbortSignal, kioskGrant?: string) =>
  browserCaptureRequest<CaptureLease>(
    'leases/' + leaseId + '/renew',
    'POST',
    undefined,
    signal,
    kioskGrant,
  )

export const closeCaptureLease = (leaseId: string, kioskGrant?: string) =>
  browserCaptureRequest<void>('leases/' + leaseId, 'DELETE', undefined, undefined, kioskGrant)

export const sendCaptureAttempt = (
  leaseId: string,
  attemptId: string,
  bytes: ArrayBuffer | ReadableStream<Uint8Array>,
  signal?: AbortSignal,
  kioskGrant?: string,
) =>
  browserCaptureRequest<CaptureReceipt>(
    'leases/' + leaseId + '/attempts/' + attemptId,
    'POST',
    bytes,
    signal,
    kioskGrant,
  )

export const getCaptureReceipt = (
  leaseId: string,
  attemptId: string,
  signal?: AbortSignal,
  kioskGrant?: string,
) =>
  browserCaptureRequest<CaptureReceipt>(
    'leases/' + leaseId + '/attempts/' + attemptId,
    'GET',
    undefined,
    signal,
    kioskGrant,
  )

export type IdentityPreviewReceipt = components['schemas']['BrowserIdentityPreviewResponse']

export const verifyPreviewIdentity = (
  bytes: ArrayBuffer,
  signal?: AbortSignal,
  onInterval?: (seconds: number) => void,
) =>
  browserCaptureRequest<IdentityPreviewReceipt>(
    'identity-preview?supervised=true',
    'POST',
    bytes,
    signal,
    undefined,
    (headers) => {
      const seconds = Number(headers.get('X-Preview-Interval'))
      if (Number.isSafeInteger(seconds) && seconds > 0) onInterval?.(seconds)
    },
  )
