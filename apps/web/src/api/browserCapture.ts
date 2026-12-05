import type { components } from './generated/schema'
import { browserCaptureRequest } from './client'

export type CaptureCapabilities = components['schemas']['BrowserCaptureCapabilities']
export type CaptureLease = components['schemas']['BrowserCaptureLeaseResponse']
export type CaptureReceipt = components['schemas']['BrowserCaptureReceipt']

export const getCaptureCapabilities = () =>
  browserCaptureRequest<CaptureCapabilities>('capabilities')

export const openCaptureLease = (sessionId: string, signal?: AbortSignal) =>
  browserCaptureRequest<CaptureLease>(
    'leases',
    'POST',
    { session_id: sessionId, supervised: true },
    signal,
  )

export const renewCaptureLease = (leaseId: string, signal?: AbortSignal) =>
  browserCaptureRequest<CaptureLease>('leases/' + leaseId + '/renew', 'POST', undefined, signal)

export const closeCaptureLease = (leaseId: string) =>
  browserCaptureRequest<void>('leases/' + leaseId, 'DELETE')

export const sendCaptureAttempt = (
  leaseId: string,
  attemptId: string,
  bytes: ArrayBuffer,
  signal?: AbortSignal,
) =>
  browserCaptureRequest<CaptureReceipt>(
    'leases/' + leaseId + '/attempts/' + attemptId,
    'POST',
    bytes,
    signal,
  )

export const getCaptureReceipt = (leaseId: string, attemptId: string, signal?: AbortSignal) =>
  browserCaptureRequest<CaptureReceipt>(
    'leases/' + leaseId + '/attempts/' + attemptId,
    'GET',
    undefined,
    signal,
  )

export type IdentityPreviewReceipt = components['schemas']['BrowserIdentityPreviewResponse']

export const verifyPreviewIdentity = (bytes: ArrayBuffer, signal?: AbortSignal) =>
  browserCaptureRequest<IdentityPreviewReceipt>(
    'identity-preview?supervised=true',
    'POST',
    bytes,
    signal,
  )
