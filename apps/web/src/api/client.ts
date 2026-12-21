import createClient, { type Middleware } from 'openapi-fetch'
import type { components, operations, paths } from './generated/schema'

export type AuthenticatedAccount = components['schemas']['CurrentUserResponse']
export type AiReadiness = components['schemas']['AiReadinessResponse']
export type ConfigurationVersion = components['schemas']['ConfigurationVersionResponse']
export type EnrollmentQualityConfiguration = components['schemas']['EnrollmentQualityConfiguration']
export type RecognitionConfiguration = components['schemas']['RecognitionConfiguration']
export type StbGatewayConfiguration = components['schemas']['StbGatewayConfiguration']
export type DeviceRuntimeConfiguration = components['schemas']['DeviceConfigurationResponse']
export type AccessToken = components['schemas']['TokenResponse']
export type PasswordChangeRequest = components['schemas']['PasswordChangeRequest']
export type PasswordChangeResult = components['schemas']['PasswordChangeResponse']
export type Student = components['schemas']['StudentResponse']
export type StudentDetails = components['schemas']['StudentDetailResponse']
export type StudentCreate = components['schemas']['StudentCreateRequest']
export type StudentUpdate = components['schemas']['StudentUpdateRequest']
export type SchoolClass = components['schemas']['ClassResponse']
export type ClassDetails = components['schemas']['ClassDetailResponse']
export type ClassStudent = components['schemas']['ClassStudentResponse']
export type ClassCreate = components['schemas']['ClassCreateRequest']
export type ClassUpdate = components['schemas']['ClassUpdateRequest']
export type Laboratory = components['schemas']['LaboratoryResponse']
export type LaboratoryCreate = components['schemas']['LaboratoryCreateRequest']
export type LaboratoryUpdate = components['schemas']['LaboratoryUpdateRequest']
export type Device = components['schemas']['DeviceResponse']
export type DeviceCreate = components['schemas']['DeviceCreateRequest']
export type DeviceUpdate = components['schemas']['DeviceUpdateRequest']
export type DeviceCredential = components['schemas']['DeviceCredentialResponse']
export type StudentImportPreview = components['schemas']['StudentImportPreviewResponse']
export type StudentImportCommit = components['schemas']['StudentImportCommitResponse']
export type Schedule = components['schemas']['ScheduleResponse']
export type ScheduleCreate = components['schemas']['ScheduleCreateRequest']
export type ScheduleUpdate = components['schemas']['ScheduleUpdateRequest']
export type ScheduleDuplicateRequest = components['schemas']['ScheduleDuplicateRequest']
export type ScheduleDuplicateResult = components['schemas']['ScheduleDuplicateResponse']
export type ScheduleTeacher = components['schemas']['ScheduleTeacherResponse']
export type DeleteResult = components['schemas']['DeleteResult']
export type AttendanceSession = components['schemas']['AttendanceSessionResponse']
export type SessionOpeningPolicy = components['schemas']['SessionOpeningPolicy']
export type SessionOpeningPolicyResponse = components['schemas']['SessionOpeningPolicyResponse']
export type TeacherOpeningPreference = components['schemas']['TeacherOpeningPreference']
export type TeacherOpeningPreferenceResponse =
  components['schemas']['TeacherOpeningPreferenceResponse']
export type SessionRosterEntry = components['schemas']['SessionRosterEntry']
export type ManualMarkRequest = components['schemas']['ManualMarkRequest']
export type ManualMarkResponse = components['schemas']['ManualMarkResponse']
export type StaffAccountCreate = components['schemas']['StaffAccountCreateRequest']
export type StaffAccountCreated = components['schemas']['StaffAccountCreatedResponse']
export type Account = components['schemas']['AccountResponse']
export type AccountDetail = components['schemas']['AccountDetailResponse']
export type StaffAccountUpdate = components['schemas']['StaffAccountUpdateRequest']
export type StaffPasswordReset = components['schemas']['StaffPasswordResetResponse']
export type StaffPasswordSet = components['schemas']['StaffPasswordSetResponse']
export type EwsFollowUp = components['schemas']['EwsFollowUpResponse']
export type PublicLaboratory = components['schemas']['PublicLaboratory']
export type PublicDisplay = components['schemas']['PublicDisplayResponse']
export type AttendanceReportQuery =
  operations['get_attendance_report_api_v1_reports_attendance_get']['parameters']['query']
export type AttendanceReportSummary = components['schemas']['AttendanceReportResponse']
export type AttendanceReportRow = components['schemas']['AttendanceReportRow']
export type AttendanceReportPage = components['schemas']['AttendanceReportPage']
export type AtRiskQuery =
  operations['list_at_risk_students_api_v1_reports_attendance_at_risk_get']['parameters']['query']
export type AtRiskStudentRow = components['schemas']['AtRiskStudentRow']
export type AtRiskPage = components['schemas']['AtRiskPage']
export type AtRiskPolicy = components['schemas']['AtRiskPolicy']
export type AtRiskPolicyResponse = components['schemas']['AtRiskPolicyResponse']
export type SessionDashboardSnapshot = components['schemas']['SessionDashboardSnapshot']
export type SessionRecentActivity = components['schemas']['SessionRecentActivity']
export type SessionDashboardDevice = components['schemas']['SessionDashboardDevice']
export type OpenableSchedule = components['schemas']['OpenableScheduleResponse']
export type EnrollmentStudentStatus = components['schemas']['EnrollmentStudentStatusResponse']
export type EnrollmentCaptureResult = components['schemas']['EnrollmentCaptureResultResponse']
export type EnrollmentCaptureReview = components['schemas']['EnrollmentCaptureReviewResponse']
export type FaceTemplate = components['schemas']['FaceTemplateResponse']
export type TemplateRevocation = components['schemas']['TemplateRevocationResponse']
export type ErrorDetail = components['schemas']['ErrorDetail']
type ErrorEnvelope = components['schemas']['ErrorEnvelope']
type Page<T> = {
  items: T[]
  pagination: components['schemas']['Pagination']
}

type ApiAuthHandlers = {
  getAccessToken: () => string | null
  onUnauthorized: () => void
}

let authHandlers: ApiAuthHandlers = {
  getAccessToken: () => null,
  onUnauthorized: () => undefined,
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details?: ErrorDetail[] | null,
    readonly retryAfterSeconds?: number,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export function configureApiAuth(handlers: ApiAuthHandlers): void {
  authHandlers = handlers
}

const authMiddleware: Middleware = {
  onRequest({ request }) {
    const token = authHandlers.getAccessToken()
    if (
      token &&
      !request.headers.has('Authorization') &&
      !new URL(request.url).pathname.startsWith('/api/v1/public/')
    )
      request.headers.set('Authorization', `Bearer ${token}`)
    return request
  },
  onResponse({ response, schemaPath }) {
    if (
      response.status === 401 &&
      !schemaPath.startsWith('/api/v1/public/') &&
      !['/api/v1/auth/login', '/api/v1/auth/refresh', '/api/v1/auth/logout'].includes(schemaPath)
    ) {
      authHandlers.onUnauthorized()
    }
  },
  onError({ error }) {
    return toTransportError(error)
  },
}

/**
 * Batas waktu request browser. Tanpa ini, koneksi yang menggantung (kabel
 * lepas, AP lab macet) membuat spinner/loading jalan selamanya karena
 * `fetch` tidak punya timeout bawaan. 30 dtk selaras dengan guard
 * `PRESENSI_DB_STATEMENT_TIMEOUT_MS` server: respons normal harusnya
 * milidetik; yang lewat dari ini sudah pasti jaringan, bukan antrean.
 * Diuji via `apiTimeout.milliseconds`; abort penelepon ikut diteruskan
 * sehingga pembatalan eksplisit tetap berfungsi berdampingan dengan pagu.
 */
export const apiTimeout = {
  milliseconds: 30_000,
}

export function fetchWithTimeout(
  request: Request,
  timeoutMs = apiTimeout.milliseconds,
): Promise<Response> {
  // `request.signal` selalu ada (default tak pernah abort), jadi tidak bisa
  // dipakai untuk mendeteksi signal penelepon - teruskan saja: abort dari
  // penelepon ikut membatalkan, timeout kita tetap jadi pagu terakhir.
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  if (request.signal.aborted) {
    controller.abort()
  } else {
    request.signal.addEventListener('abort', () => controller.abort(), { once: true })
  }
  return fetch(request, { credentials: 'include', signal: controller.signal }).finally(() => {
    clearTimeout(timer)
  })
}

/** Petakan kegagalan transport ke ApiError berkode agar UI bisa bicara jelas. */
export function toTransportError(error: unknown): ApiError {
  if (error instanceof DOMException && error.name === 'AbortError') {
    return new ApiError(
      0,
      'request_timeout',
      'Permintaan kedaluwarsa. Periksa koneksi lalu coba lagi.',
    )
  }
  return new ApiError(0, 'network_error', 'Tidak dapat terhubung ke server.')
}

const apiClient = createClient<paths>({
  baseUrl: '',
  fetch: (request) => fetchWithTimeout(request),
})
apiClient.use(authMiddleware)

type ApiResult<T> = {
  data?: T
  error?: unknown
  response: Response
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function toApiError(status: number, payload: unknown, headers?: Headers): ApiError {
  const candidate = isRecord(payload) && isRecord(payload.error) ? payload.error : null
  const details = candidate?.details
  const wait = status === 429 ? Number(headers?.get('Retry-After')) : 0

  return new ApiError(
    status,
    typeof candidate?.code === 'string' ? candidate.code : 'request_failed',
    typeof candidate?.message === 'string' ? candidate.message : 'Permintaan tidak dapat diproses.',
    Array.isArray(details) ? (details as ErrorEnvelope['error']['details']) : undefined,
    Number.isSafeInteger(wait) && wait > 0 ? wait : undefined,
  )
}

function unwrap<T>(result: ApiResult<T>): T {
  if (!result.response.ok)
    throw toApiError(result.response.status, result.error, result.response.headers)
  if (result.data === undefined) {
    throw new ApiError(result.response.status, 'empty_response', 'Respons server kosong.')
  }
  return result.data
}

export async function loginWithPassword(email: string, password: string): Promise<AccessToken> {
  const result = await apiClient.POST('/api/v1/auth/login', {
    body: { username: email.trim(), password, scope: '' },
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded',
      'X-Presensi-Session': 'browser',
    },
  })
  return unwrap(result)
}

export async function refreshOperatorSession(): Promise<AccessToken> {
  const result = await apiClient.POST('/api/v1/auth/refresh', {
    headers: { 'X-Presensi-Session': 'browser' },
  })
  return unwrap(result)
}

export async function endOperatorSession(): Promise<void> {
  const result = await apiClient.POST('/api/v1/auth/logout', {
    headers: { 'X-Presensi-Session': 'browser' },
  })
  if (!result.response.ok) throw toApiError(result.response.status, result.error)
}

export async function getCurrentAccount(): Promise<AuthenticatedAccount> {
  const result = await apiClient.GET('/api/v1/auth/me')
  return unwrap(result)
}

export async function getAiReadiness(): Promise<AiReadiness> {
  const result = await apiClient.GET('/api/v1/admin/system/ai-readiness')
  return unwrap(result)
}

export async function getEnrollmentQualityConfiguration(): Promise<ConfigurationVersion> {
  return unwrap(await apiClient.GET('/api/v1/admin/settings/enrollment-quality'))
}

export async function saveEnrollmentQualityConfiguration(
  body: EnrollmentQualityConfiguration,
): Promise<ConfigurationVersion> {
  return unwrap(await apiClient.PUT('/api/v1/admin/settings/enrollment-quality', { body }))
}

export async function getCentralRecognitionConfiguration(): Promise<ConfigurationVersion> {
  return unwrap(await apiClient.GET('/api/v1/admin/settings/ai-central'))
}

export async function saveCentralRecognitionConfiguration(
  body: RecognitionConfiguration,
): Promise<ConfigurationVersion> {
  return unwrap(await apiClient.PUT('/api/v1/admin/settings/ai-central', { body }))
}

export async function getDeviceRuntimeConfiguration(
  deviceId: string,
): Promise<DeviceRuntimeConfiguration> {
  return unwrap(
    await apiClient.GET('/api/v1/admin/settings/devices/{device_id}', {
      params: { path: { device_id: deviceId } },
    }),
  )
}

export async function saveEdgeDeviceConfiguration(
  deviceId: string,
  body: RecognitionConfiguration,
): Promise<DeviceRuntimeConfiguration> {
  return unwrap(
    await apiClient.PUT('/api/v1/admin/settings/devices/{device_id}/ai-edge', {
      params: { path: { device_id: deviceId } },
      body,
    }),
  )
}

export async function saveGatewayDeviceConfiguration(
  deviceId: string,
  body: StbGatewayConfiguration,
): Promise<DeviceRuntimeConfiguration> {
  return unwrap(
    await apiClient.PUT('/api/v1/admin/settings/devices/{device_id}/stb-gateway', {
      params: { path: { device_id: deviceId } },
      body,
    }),
  )
}

export async function changePassword(body: PasswordChangeRequest): Promise<PasswordChangeResult> {
  const result = await apiClient.POST('/api/v1/auth/change-password', { body })
  return unwrap(result)
}

export async function createStaffAccount(body: StaffAccountCreate): Promise<StaffAccountCreated> {
  const result = await apiClient.POST('/api/v1/accounts', { body })
  return unwrap(result)
}

export async function listAccounts(query: {
  limit: number
  offset: number
}): Promise<Page<Account>> {
  const result = await apiClient.GET('/api/v1/accounts', { params: { query } })
  return unwrap(result)
}

type ListQuery = {
  limit: number
  offset: number
  search?: string
  is_active?: boolean
  class_id?: string
}

export async function listStudents(query: ListQuery): Promise<Page<Student>> {
  const result = await apiClient.GET('/api/v1/students', { params: { query } })
  return unwrap(result)
}

export async function getStudent(studentId: string): Promise<StudentDetails> {
  const result = await apiClient.GET('/api/v1/students/{student_id}', {
    params: { path: { student_id: studentId } },
  })
  return unwrap(result)
}

export async function createStudent(body: StudentCreate): Promise<Student> {
  const result = await apiClient.POST('/api/v1/students', { body })
  return unwrap(result)
}

export async function updateStudent(studentId: string, body: StudentUpdate): Promise<Student> {
  const result = await apiClient.PATCH('/api/v1/students/{student_id}', {
    params: { path: { student_id: studentId } },
    body,
  })
  return unwrap(result)
}

export async function listClasses(query: ListQuery): Promise<Page<SchoolClass>> {
  const result = await apiClient.GET('/api/v1/classes', { params: { query } })
  return unwrap(result)
}

export async function getClass(classId: string): Promise<ClassDetails> {
  const result = await apiClient.GET('/api/v1/classes/{class_id}', {
    params: { path: { class_id: classId } },
  })
  return unwrap(result)
}

export async function createClass(body: ClassCreate): Promise<SchoolClass> {
  const result = await apiClient.POST('/api/v1/classes', { body })
  return unwrap(result)
}

export async function updateClass(classId: string, body: ClassUpdate): Promise<SchoolClass> {
  const result = await apiClient.PATCH('/api/v1/classes/{class_id}', {
    params: { path: { class_id: classId } },
    body,
  })
  return unwrap(result)
}

export async function enrollStudent(classId: string, studentId: string): Promise<ClassStudent> {
  const result = await apiClient.POST('/api/v1/classes/{class_id}/students', {
    params: { path: { class_id: classId } },
    body: { student_id: studentId },
  })
  return unwrap(result)
}

export async function moveStudentToClass(
  classId: string,
  studentId: string,
): Promise<ClassStudent> {
  const result = await apiClient.PUT('/api/v1/students/{student_id}/class-memberships/{class_id}', {
    params: { path: { student_id: studentId, class_id: classId } },
  })
  return unwrap(result)
}

export async function removeStudentFromClass(classId: string, studentId: string): Promise<void> {
  const result = await apiClient.DELETE('/api/v1/classes/{class_id}/students/{student_id}', {
    params: { path: { class_id: classId, student_id: studentId } },
  })
  if (!result.response.ok) throw toApiError(result.response.status, result.error)
}

export async function listLaboratories(query: ListQuery): Promise<Page<Laboratory>> {
  const result = await apiClient.GET('/api/v1/laboratories', { params: { query } })
  return unwrap(result)
}

export async function getLaboratory(laboratoryId: string): Promise<Laboratory> {
  const result = await apiClient.GET('/api/v1/laboratories/{laboratory_id}', {
    params: { path: { laboratory_id: laboratoryId } },
  })
  return unwrap(result)
}

export async function createLaboratory(body: LaboratoryCreate): Promise<Laboratory> {
  const result = await apiClient.POST('/api/v1/laboratories', { body })
  return unwrap(result)
}

export async function updateLaboratory(
  laboratoryId: string,
  body: LaboratoryUpdate,
): Promise<Laboratory> {
  const result = await apiClient.PATCH('/api/v1/laboratories/{laboratory_id}', {
    params: { path: { laboratory_id: laboratoryId } },
    body,
  })
  return unwrap(result)
}

export async function listDevices(
  query: {
    limit: number
    offset: number
    search?: string
    laboratory_id?: string
    deployment_profile?: Device['deployment_profile']
    is_active?: boolean
    health_status?: Device['health_status']
  },
  signal?: AbortSignal,
): Promise<Page<Device>> {
  const read = async (requestSignal?: AbortSignal) =>
    unwrap(await apiClient.GET('/api/v1/devices', { params: { query }, signal: requestSignal }))
  return signal ? withJsonResponseDeadline(read, signal) : read()
}

export async function createDevice(body: DeviceCreate): Promise<Device> {
  const result = await apiClient.POST('/api/v1/devices', { body })
  return unwrap(result)
}

export async function updateDevice(deviceId: string, body: DeviceUpdate): Promise<Device> {
  const result = await apiClient.PATCH('/api/v1/devices/{device_id}', {
    params: { path: { device_id: deviceId } },
    body,
  })
  return unwrap(result)
}

export async function setDeviceCameraEnabled(deviceId: string, enabled: boolean): Promise<Device> {
  return unwrap(
    await apiClient.PUT('/api/v1/devices/{device_id}/camera-control', {
      params: { path: { device_id: deviceId } },
      body: { enabled },
    }),
  )
}

export async function deleteDevice(
  deviceId: string,
  options: { permanent?: boolean } = {},
): Promise<void> {
  const result = await apiClient.DELETE('/api/v1/devices/{device_id}', {
    params: {
      path: { device_id: deviceId },
      query: { permanent: options.permanent },
    },
  })
  if (!result.response.ok) throw toApiError(result.response.status, result.error)
}

export async function provisionDeviceCredential(deviceId: string): Promise<DeviceCredential> {
  const result = await apiClient.POST('/api/v1/devices/{device_id}/credentials', {
    params: { path: { device_id: deviceId } },
  })
  return unwrap(result)
}

export async function rotateDeviceCredential(
  deviceId: string,
  reason: string,
): Promise<DeviceCredential> {
  const result = await apiClient.POST('/api/v1/devices/{device_id}/credentials/rotate', {
    params: { path: { device_id: deviceId } },
    body: { reason },
  })
  return unwrap(result)
}

export async function listSchedules(
  query: {
    limit: number
    offset: number
    search?: string
    weekday?: number
    starts_on?: string
    ends_on?: string
    is_active?: boolean
  },
  signal?: AbortSignal,
): Promise<Page<Schedule>> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.GET('/api/v1/schedules', {
      params: { query },
      signal: requestSignal,
    })
    return unwrap(result)
  }, signal)
}

export async function getSchedule(scheduleId: string): Promise<Schedule> {
  const result = await apiClient.GET('/api/v1/schedules/{schedule_id}', {
    params: { path: { schedule_id: scheduleId } },
  })
  return unwrap(result)
}

export async function createSchedule(body: ScheduleCreate): Promise<Schedule> {
  const result = await apiClient.POST('/api/v1/schedules', { body })
  return unwrap(result)
}

export async function duplicateSchedule(
  scheduleId: string,
  body: ScheduleDuplicateRequest,
): Promise<ScheduleDuplicateResult> {
  const result = await apiClient.POST('/api/v1/schedules/{schedule_id}/duplicates', {
    params: { path: { schedule_id: scheduleId } },
    body,
  })
  return unwrap(result)
}

export async function updateSchedule(scheduleId: string, body: ScheduleUpdate): Promise<Schedule> {
  const result = await apiClient.PATCH('/api/v1/schedules/{schedule_id}', {
    params: { path: { schedule_id: scheduleId } },
    body,
  })
  return unwrap(result)
}

export async function deleteSchedule(scheduleId: string): Promise<DeleteResult> {
  const result = await apiClient.DELETE('/api/v1/schedules/{schedule_id}', {
    params: { path: { schedule_id: scheduleId } },
  })
  return unwrap(result)
}

export async function deleteStudent(studentId: string): Promise<DeleteResult> {
  const result = await apiClient.DELETE('/api/v1/students/{student_id}', {
    params: { path: { student_id: studentId } },
  })
  return unwrap(result)
}

export async function deleteClass(classId: string): Promise<DeleteResult> {
  const result = await apiClient.DELETE('/api/v1/classes/{class_id}', {
    params: { path: { class_id: classId } },
  })
  return unwrap(result)
}

export async function listScheduleTeachers(query?: {
  class_id: string
  laboratory_id: string
  effective_on: string
}): Promise<ScheduleTeacher[]> {
  const result = await apiClient.GET('/api/v1/schedules/teachers', {
    params: { query },
  })
  return unwrap(result)
}

export async function listOpenableSchedules(): Promise<OpenableSchedule[]> {
  const result = await apiClient.GET('/api/v1/sessions/openable-schedules')
  return unwrap(result)
}

export async function getSessionOpeningPolicy(
  signal?: AbortSignal,
): Promise<SessionOpeningPolicyResponse> {
  return withJsonResponseDeadline(async (requestSignal) => {
    return unwrap(await apiClient.GET('/api/v1/sessions/policy', { signal: requestSignal }))
  }, signal)
}

export async function saveSessionOpeningPolicy(
  body: SessionOpeningPolicy,
): Promise<SessionOpeningPolicyResponse> {
  return unwrap(await apiClient.PUT('/api/v1/sessions/policy', { body }))
}

export async function listAttendanceSessions(query: {
  status?: 'active' | 'manual_override' | 'closed' | 'cancelled'
  limit: number
  offset: number
}): Promise<Page<AttendanceSession>> {
  const result = await apiClient.GET('/api/v1/sessions', { params: { query } })
  return unwrap(result)
}

export async function getOpeningPreference(): Promise<TeacherOpeningPreferenceResponse> {
  return unwrap(await apiClient.GET('/api/v1/sessions/opening-preference'))
}

export async function saveOpeningPreference(
  body: TeacherOpeningPreference,
): Promise<TeacherOpeningPreferenceResponse> {
  return unwrap(await apiClient.PUT('/api/v1/sessions/opening-preference', { body }))
}

export async function getSessionRoster(sessionId: string): Promise<SessionRosterEntry[]> {
  const result = await apiClient.GET('/api/v1/sessions/{session_id}/roster', {
    params: { path: { session_id: sessionId } },
  })
  return unwrap(result)
}

export async function markManualAttendance(
  sessionId: string,
  body: ManualMarkRequest,
): Promise<ManualMarkResponse> {
  const result = await apiClient.POST('/api/v1/attendance/sessions/{session_id}/manual-marks', {
    params: { path: { session_id: sessionId } },
    body,
  })
  return unwrap(result)
}

export async function getStaffAccount(accountId: string): Promise<AccountDetail> {
  const result = await apiClient.GET('/api/v1/accounts/{account_id}', {
    params: { path: { account_id: accountId } },
  })
  return unwrap(result)
}

export async function updateStaffAccount(
  accountId: string,
  body: StaffAccountUpdate,
): Promise<AccountDetail> {
  const result = await apiClient.PATCH('/api/v1/accounts/{account_id}', {
    params: { path: { account_id: accountId } },
    body,
  })
  return unwrap(result)
}

export async function resetStaffPassword(accountId: string): Promise<StaffPasswordReset> {
  const result = await apiClient.POST('/api/v1/accounts/{account_id}/reset-password', {
    params: { path: { account_id: accountId } },
  })
  return unwrap(result)
}

export async function setStaffPassword(
  accountId: string,
  newPassword: string,
): Promise<StaffPasswordSet> {
  const result = await apiClient.POST('/api/v1/accounts/{account_id}/set-password', {
    params: { path: { account_id: accountId } },
    body: { new_password: newPassword },
  })
  return unwrap(result)
}

export async function downloadStudentImportTemplate(): Promise<{ blob: Blob; filename: string }> {
  const headers = new Headers()
  const token = authHandlers.getAccessToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  let response: Response
  try {
    response = await fetchWithTimeout(new Request('/api/v1/students/import/template', { headers }))
  } catch (error) {
    throw toTransportError(error)
  }
  if (response.status === 401) authHandlers.onUnauthorized()
  if (!response.ok) {
    let payload: unknown = null
    try {
      payload = await response.json()
    } catch {
      // Keep the shared safe error when a proxy returns a non-JSON response.
    }
    throw toApiError(response.status, payload)
  }
  const disposition = response.headers.get('content-disposition') ?? ''
  const quoted = disposition.match(/filename="([^"]+)"/i)?.[1]
  return { blob: await response.blob(), filename: quoted ?? 'template-import-siswa.csv' }
}

export async function listLabLaborants(
  laboratoryId: string,
  signal?: AbortSignal,
): Promise<{
  items: { user_id: string; full_name: string | null; email: string | null }[]
}> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.GET(
      '/api/v1/laboratories/{laboratory_id}/laborant-assignments',
      {
        params: { path: { laboratory_id: laboratoryId } },
        signal: requestSignal,
      },
    )
    return unwrap(result) as unknown as {
      items: { user_id: string; full_name: string | null; email: string | null }[]
    }
  }, signal)
}

export async function listLaborantAssignments(accountId: string): Promise<{
  items: { laboratory_id: string; code: string | null; name: string | null }[]
}> {
  const result = await apiClient.GET('/api/v1/accounts/{account_id}/laborant-assignments', {
    params: { path: { account_id: accountId } },
  })
  return unwrap(result) as unknown as {
    items: { laboratory_id: string; code: string | null; name: string | null }[]
  }
}

export async function addLaborantAssignment(
  accountId: string,
  laboratoryId: string,
): Promise<unknown> {
  const result = await apiClient.POST('/api/v1/accounts/{account_id}/laborant-assignments', {
    params: { path: { account_id: accountId } },
    body: { laboratory_id: laboratoryId },
  })
  return unwrap(result)
}

export async function removeLaborantAssignment(
  accountId: string,
  laboratoryId: string,
): Promise<unknown> {
  const result = await apiClient.DELETE(
    '/api/v1/accounts/{account_id}/laborant-assignments/{laboratory_id}',
    { params: { path: { account_id: accountId, laboratory_id: laboratoryId } } },
  )
  return unwrap(result)
}

export async function listPermissionGrants(accountId: string): Promise<{
  base_permissions: string[]
  extra_permissions: string[]
  grantable: string[]
}> {
  const result = await apiClient.GET('/api/v1/accounts/{account_id}/permission-grants', {
    params: { path: { account_id: accountId } },
  })
  return unwrap(result) as unknown as {
    base_permissions: string[]
    extra_permissions: string[]
    grantable: string[]
  }
}

export async function grantOptionalPermission(
  accountId: string,
  permission: string,
): Promise<unknown> {
  const result = await apiClient.POST('/api/v1/accounts/{account_id}/permission-grants', {
    params: { path: { account_id: accountId } },
    body: { permission },
  })
  return unwrap(result)
}

export async function revokeOptionalPermission(
  accountId: string,
  permission: string,
): Promise<unknown> {
  const result = await apiClient.DELETE(
    '/api/v1/accounts/{account_id}/permission-grants/{permission}',
    { params: { path: { account_id: accountId, permission } } },
  )
  return unwrap(result)
}

export async function setLaboratoryDisplayPin(
  laboratoryId: string,
  pin: string,
): Promise<Laboratory> {
  const result = await apiClient.POST('/api/v1/laboratories/{laboratory_id}/display-pin', {
    params: { path: { laboratory_id: laboratoryId } },
    body: { pin },
  })
  return unwrap(result)
}

export async function revokeLaboratoryDisplayPin(laboratoryId: string): Promise<Laboratory> {
  const result = await apiClient.DELETE('/api/v1/laboratories/{laboratory_id}/display-pin', {
    params: { path: { laboratory_id: laboratoryId } },
  })
  return unwrap(result)
}

export async function listEwsFollowUps(studentId: string): Promise<EwsFollowUp[]> {
  const result = await apiClient.GET('/api/v1/reports/attendance/at-risk/{student_id}/follow-ups', {
    params: { path: { student_id: studentId } },
  })
  return unwrap(result)
}

export async function createEwsFollowUp(studentId: string, note: string): Promise<EwsFollowUp> {
  const result = await apiClient.POST(
    '/api/v1/reports/attendance/at-risk/{student_id}/follow-ups',
    { params: { path: { student_id: studentId } }, body: { note } },
  )
  return unwrap(result)
}

export async function getPublicDisplayProfile(): Promise<
  components['schemas']['PublicDisplayProfile']
> {
  return withJsonResponseDeadline(async (signal) => {
    const result = await apiClient.GET('/api/v1/public/display-profile', { signal })
    return unwrap(result)
  })
}

export async function listPublicLaboratories(): Promise<PublicLaboratory[]> {
  return withJsonResponseDeadline(async (signal) => {
    const result = await apiClient.GET('/api/v1/public/laboratories', { signal })
    return unwrap(result)
  })
}

export interface DisplaySession {
  display_token: string
  capture_token?: string | null
  expires_in_seconds: number
  snapshot: PublicDisplay
}

export async function openPublicDisplaySession(
  laboratoryId: string,
  pin: string,
  light = true,
  supervisedCapture = false,
): Promise<DisplaySession> {
  const result = await apiClient.POST('/api/v1/public/display/session', {
    body: {
      laboratory_id: laboratoryId,
      pin,
      light,
      supervised_capture: supervisedCapture,
    },
  })
  return unwrap(result)
}

export async function getPublicDisplay(
  token: string,
  light = true,
  signal?: AbortSignal,
): Promise<PublicDisplay> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.GET('/api/v1/public/display', {
      params: { query: { light }, header: { authorization: `Bearer ${token}` } },
      signal: requestSignal,
    })
    return unwrap(result)
  }, signal)
}

export async function rotatePublicDisplaySession(
  token: string,
  signal?: AbortSignal,
): Promise<DisplaySession> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.POST('/api/v1/public/display/rotate', {
      body: { display_token: token },
      signal: requestSignal,
    })
    return unwrap(result)
  }, signal)
}

export interface KioskLiveSpotlight {
  full_name: string
  student_number?: string | null
  attendance_at?: string | null
  status: string
  recorded_at: string | null
  recognition_event_id: string | null
  source: string | null
  already_recorded?: boolean
  observed_at?: string | null
}

export type KioskDisplaySnapshot = PublicDisplay & {
  spotlight?: KioskLiveSpotlight | null
  server_time?: string
}

export interface KioskLiveUpdate {
  laboratory_id: string
  laboratory_name: string
  session_id: string | null
  subject: string | null
  class_name: string | null
  status: string | null
  opened_at: string | null
  present_count: number
  late_count: number
  waiting_count: number
  total_roster: number
  spotlight: KioskLiveSpotlight | null
  grace_period_minutes: number | null
  server_time: string
}

export function publicDisplayStreamUrl(token: string): string {
  return `/api/v1/public/display/stream?token=${encodeURIComponent(token)}`
}

export function publicDisplayStreamPath(): string {
  return '/api/v1/public/display/stream'
}

export function kioskDisplayStreamPath(): string {
  return '/api/v1/public/kiosk-display/stream'
}

export type DisplayStreamEventHandler = (event: string, data: string, done: () => void) => void

/** SSE via fetch agar token lewat header Authorization, bukan URL. */
export async function streamDisplayUpdates(
  path: string,
  token: string,
  signal: AbortSignal,
  onEvent: DisplayStreamEventHandler,
  onPing?: () => void,
): Promise<void> {
  let done = false
  const finish = (): void => {
    done = true
  }
  const response = await fetch(
    new Request(path, {
      headers: { Authorization: `Bearer ${token}`, Accept: 'text/event-stream' },
      signal,
    }),
    { credentials: 'include' },
  ).catch((error: unknown) => {
    throw toTransportError(error)
  })
  if (response.status === 401 || response.status === 403) {
    throw new ApiError(response.status, 'display_token_invalid', 'Sesi layar tidak valid.')
  }
  if (!response.ok || !response.body)
    throw new ApiError(response.status, 'stream_unavailable', 'Stream tidak tersedia.')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let currentEvent = 'message'
  const pump = async (): Promise<void> => {
    for (;;) {
      if (done || signal.aborted) {
        await reader.cancel().catch(() => undefined)
        return
      }
      const chunk = await reader.read()
      if (chunk.done) return
      buffer += decoder.decode(chunk.value, { stream: true })
      let boundary = buffer.indexOf('\n')
      while (boundary !== -1) {
        const line = buffer.slice(0, boundary).replace(/\r$/, '')
        buffer = buffer.slice(boundary + 1)
        if (line === '') {
          currentEvent = 'message'
        } else if (line === ': ping') {
          onPing?.()
        } else if (line.startsWith('event:')) {
          currentEvent = line.slice(6).trim() || 'message'
        } else if (line.startsWith('data:')) {
          onEvent(currentEvent, line.slice(5).trimStart(), finish)
          if (done || signal.aborted) {
            await reader.cancel().catch(() => undefined)
            return
          }
          currentEvent = 'message'
        }
        boundary = buffer.indexOf('\n')
      }
    }
  }
  signal.addEventListener('abort', () => void reader.cancel().catch(() => undefined), {
    once: true,
  })
  await pump()
}

export async function getAttendanceReportSummary(
  query: AttendanceReportQuery,
): Promise<AttendanceReportSummary> {
  const result = await apiClient.GET('/api/v1/reports/attendance', { params: { query } })
  return unwrap(result)
}

export async function listAttendanceReportRows(
  query: AttendanceReportQuery,
): Promise<AttendanceReportPage> {
  const result = await apiClient.GET('/api/v1/reports/attendance/records', {
    params: { query },
  })
  return unwrap(result)
}

export async function listAtRiskStudents(query: AtRiskQuery): Promise<AtRiskPage> {
  const result = await apiClient.GET('/api/v1/reports/attendance/at-risk', {
    params: { query },
  })
  return unwrap(result)
}

export async function getAtRiskPolicy(signal?: AbortSignal): Promise<AtRiskPolicyResponse> {
  return withJsonResponseDeadline(async (requestSignal) => {
    return unwrap(
      await apiClient.GET('/api/v1/reports/attendance/at-risk/policy', { signal: requestSignal }),
    )
  }, signal)
}

export async function updateAtRiskPolicy(body: AtRiskPolicy): Promise<AtRiskPolicyResponse> {
  const result = await apiClient.PUT('/api/v1/reports/attendance/at-risk/policy', {
    body,
  })
  return unwrap(result)
}

export async function downloadAttendanceReport(
  query: AttendanceReportQuery,
  format: 'csv' | 'xlsx',
): Promise<{ blob: Blob; filename: string }> {
  const search = new URLSearchParams()
  Object.entries({ ...query, format }).forEach(([key, value]) => {
    if (value !== undefined && value !== null) search.set(key, String(value))
  })
  // Indonesian Excel uses a decimal comma and a semicolon between columns.
  if (format === 'csv') search.set('csv_delimiter', ';')
  const headers = new Headers()
  const token = authHandlers.getAccessToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)

  // Semester exports may be several megabytes. Budget the same 120 seconds
  // for the full transfer, not just the first response headers.
  return withResponseDeadline(async (signal) => {
    const request = new Request(`/api/v1/reports/attendance/export?${search.toString()}`, {
      headers,
    })
    let response: Response
    try {
      response = await fetch(request, { credentials: 'include', signal })
    } catch (error) {
      throw toTransportError(error)
    }
    if (response.status === 401) authHandlers.onUnauthorized()
    if (!response.ok) {
      let payload: unknown = null
      try {
        payload = await response.json()
      } catch {
        // Keep the shared safe error when a proxy returns a non-JSON response.
      }
      throw toApiError(response.status, payload)
    }
    const incomplete = () =>
      new ApiError(
        response.status,
        'incomplete_report_export',
        'Berkas ekspor belum diterima lengkap. Silakan coba lagi.',
      )
    if (response.status === 206 || response.headers.has('content-range')) {
      void response.body?.cancel().catch(() => undefined)
      throw incomplete()
    }

    const disposition = response.headers.get('content-disposition') ?? ''
    const encodedFilename = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
    const filename = encodedFilename
      ? decodeURIComponent(encodedFilename)
      : `rekap-presensi-${query.starts_on}-sampai-${query.ends_on}.${format}`
    let blob: Blob
    try {
      blob = await response.blob()
    } catch (error) {
      throw toTransportError(error)
    }
    if (!blob.size) throw incomplete()
    return { blob, filename }
  }, 120_000)
}

export async function openAttendanceSession(
  practicumScheduleId: string,
  gracePeriodMinutes = 15,
): Promise<AttendanceSession> {
  const result = await apiClient.POST('/api/v1/sessions', {
    body: {
      practicum_schedule_id: practicumScheduleId,
      grace_period_minutes: gracePeriodMinutes,
    },
  })
  return unwrap(result)
}

export async function getAttendanceSessionStatus(sessionId: string): Promise<AttendanceSession> {
  const result = await apiClient.GET('/api/v1/sessions/{session_id}', {
    params: { path: { session_id: sessionId } },
  })
  return unwrap(result)
}

export async function getSessionDashboardSnapshot(
  sessionId: string,
): Promise<SessionDashboardSnapshot> {
  const result = await apiClient.GET('/api/v1/sessions/{session_id}/dashboard', {
    params: { path: { session_id: sessionId } },
  })
  return unwrap(result)
}

export function sessionDashboardWebSocketUrl(sessionId: string): string {
  const url = new URL(
    `/api/v1/sessions/${encodeURIComponent(sessionId)}/updates`,
    window.location.origin,
  )
  url.protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}

export async function closeAttendanceSession(sessionId: string): Promise<AttendanceSession> {
  const result = await apiClient.POST('/api/v1/sessions/{session_id}/close', {
    params: { path: { session_id: sessionId } },
  })
  return unwrap(result)
}

function withJsonResponseDeadline<T>(
  operation: (signal: AbortSignal) => Promise<T>,
  caller?: AbortSignal,
): Promise<T> {
  return withResponseDeadline(operation, apiTimeout.milliseconds, caller)
}

// Fetch resolves when headers arrive. Keep cancellation alive through
// consumption of finite responses, not SSE or other long-lived streams.
async function withResponseDeadline<T>(
  operation: (signal: AbortSignal) => Promise<T>,
  timeoutMs: number,
  caller?: AbortSignal,
): Promise<T> {
  const controller = new AbortController()
  const abort = () => controller.abort()
  if (caller?.aborted) {
    throw toTransportError(new DOMException('Canceled before request.', 'AbortError'))
  }
  caller?.addEventListener('abort', abort, { once: true })
  const deadline = setTimeout(abort, timeoutMs)
  try {
    const result = await operation(controller.signal)
    if (controller.signal.aborted)
      throw new DOMException('Response deadline expired.', 'AbortError')
    return result
  } catch (error) {
    if (
      controller.signal.aborted ||
      (error instanceof DOMException && error.name === 'AbortError')
    ) {
      throw toTransportError(new DOMException('Response consumption interrupted.', 'AbortError'))
    }
    throw error
  } finally {
    clearTimeout(deadline)
    caller?.removeEventListener('abort', abort)
  }
}

export async function listClassEnrollmentStatus(
  classId: string,
  signal?: AbortSignal,
): Promise<EnrollmentStudentStatus[]> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.GET('/api/v1/enrollments/class-status', {
      params: { query: { class_id: classId } },
      signal: requestSignal,
    })
    return unwrap(result)
  }, signal)
}

function enrollmentCaptureForm(
  studentId: string,
  captures: readonly Blob[],
  additional = false,
): FormData {
  const body = new FormData()
  body.append('student_id', studentId)
  if (additional) body.append('additional', 'true')
  captures.forEach((capture, index) => {
    body.append('captures', capture, `capture-${index + 1}.jpg`)
  })
  return body
}

export async function reviewEnrollmentCaptures(
  studentId: string,
  captures: readonly Blob[],
  signal: AbortSignal,
  additional = false,
): Promise<EnrollmentCaptureReview> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.POST('/api/v1/enrollments/captures/review', {
      body: enrollmentCaptureForm(
        studentId,
        captures,
        additional,
      ) as unknown as components['schemas']['Body_review_enrollment_captures_api_v1_enrollments_captures_review_post'],
      signal: requestSignal,
      cache: 'no-store',
    })
    return unwrap(result)
  }, signal)
}

export async function confirmEnrollmentCaptures(
  studentId: string,
  captures: readonly Blob[],
  reviewToken: string,
  additional = false,
): Promise<EnrollmentCaptureResult> {
  const body = enrollmentCaptureForm(studentId, captures, additional)
  body.append('review_token', reviewToken)
  body.append('confirmed', 'true')
  return withJsonResponseDeadline(async (signal) => {
    const result = await apiClient.POST('/api/v1/enrollments/captures/confirm', {
      body: body as unknown as components['schemas']['Body_confirm_enrollment_captures_api_v1_enrollments_captures_confirm_post'],
      signal,
      cache: 'no-store',
    })
    return unwrap(result)
  })
}

export async function listFaceTemplates(
  studentId: string,
  signal?: AbortSignal,
): Promise<FaceTemplate[]> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.GET('/api/v1/face-templates', {
      params: { query: { student_id: studentId, include_revoked: false, limit: 100, offset: 0 } },
      signal: requestSignal,
      cache: 'no-store',
    })
    return unwrap(result).items
  }, signal)
}

export async function revokeFaceTemplate(
  templateId: string,
  reason?: string,
): Promise<TemplateRevocation> {
  const result = await apiClient.POST('/api/v1/face-templates/{template_id}/revoke', {
    params: { path: { template_id: templateId } },
    ...(reason === undefined ? {} : { body: { reason } }),
  })
  return unwrap(result)
}

export type StudentImportMapping = {
  student_number_column: string
  full_name_column: string
  class_code_column: string
}

function studentImportForm(file: File, mapping: StudentImportMapping): FormData {
  const body = new FormData()
  body.append('upload', file, file.name)
  body.append('student_number_column', mapping.student_number_column)
  body.append('full_name_column', mapping.full_name_column)
  body.append('class_code_column', mapping.class_code_column)
  return body
}

export async function previewStudentImport(
  file: File,
  mapping: StudentImportMapping,
): Promise<StudentImportPreview> {
  const result = await apiClient.POST('/api/v1/students/import/preview', {
    body: studentImportForm(
      file,
      mapping,
    ) as unknown as components['schemas']['Body_preview_student_import_api_v1_students_import_preview_post'],
  })
  return unwrap(result)
}

export async function commitStudentImport(
  file: File,
  mapping: StudentImportMapping,
): Promise<StudentImportCommit> {
  return withJsonResponseDeadline(async (signal) => {
    const result = await apiClient.POST('/api/v1/students/import/commit', {
      body: studentImportForm(
        file,
        mapping,
      ) as unknown as components['schemas']['Body_commit_student_import_api_v1_students_import_commit_post'],
      signal,
    })
    return unwrap(result)
  })
}

export type Kiosk = components['schemas']['KioskResponse']
export type KioskCreate = components['schemas']['KioskCreateRequest']
export type KioskUpdate = components['schemas']['KioskUpdateRequest']
export type AuditEntry = {
  id: string
  actor_user_id: string | null
  action: string
  entity_type: string
  entity_id: string
  before_state: Record<string, unknown> | null
  after_state: Record<string, unknown> | null
  created_at: string | null
}

export async function listMyClasses(query: {
  limit?: number
  offset?: number
}): Promise<Page<SchoolClass>> {
  const result = await apiClient.GET('/api/v1/my-classes', {
    params: { query: { limit: 50, offset: 0, ...query } },
  })
  return unwrap(result)
}

export async function getMyClass(classId: string, signal?: AbortSignal): Promise<ClassDetails> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.GET('/api/v1/my-classes/{class_id}', {
      params: { path: { class_id: classId } },
      signal: requestSignal,
    })
    return unwrap(result)
  }, signal)
}

export async function updateEwsFollowUp(
  studentId: string,
  followUpId: string,
  status: 'open' | 'done',
): Promise<EwsFollowUp> {
  const result = await apiClient.PATCH(
    '/api/v1/reports/attendance/at-risk/{student_id}/follow-ups/{follow_up_id}',
    { params: { path: { student_id: studentId, follow_up_id: followUpId } }, body: { status } },
  )
  return unwrap(result)
}

export async function listKiosks(query: {
  laboratory_id?: string
  limit?: number
  offset?: number
}): Promise<Page<Kiosk>> {
  const result = await apiClient.GET('/api/v1/kiosks', {
    params: { query: { limit: 50, offset: 0, ...query } },
  })
  return unwrap(result)
}

export async function createKiosk(body: KioskCreate): Promise<Kiosk> {
  const result = await apiClient.POST('/api/v1/kiosks', { body })
  return unwrap(result)
}

export async function updateKiosk(kioskId: string, body: KioskUpdate): Promise<Kiosk> {
  const result = await apiClient.PATCH('/api/v1/kiosks/{kiosk_id}', {
    params: { path: { kiosk_id: kioskId } },
    body,
  })
  return unwrap(result)
}

export async function resetKioskPin(
  kioskId: string,
): Promise<{ id: string; temporary_pin: string }> {
  const result = await apiClient.POST('/api/v1/kiosks/{kiosk_id}/pin', {
    params: { path: { kiosk_id: kioskId } },
  })
  return unwrap(result)
}

export async function revokeKiosk(kioskId: string): Promise<unknown> {
  const result = await apiClient.DELETE('/api/v1/kiosks/{kiosk_id}', {
    params: { path: { kiosk_id: kioskId } },
  })
  return unwrap(result)
}

export async function openKioskDisplaySession(
  deviceId: string,
  pin: string,
  light = true,
): Promise<DisplaySession> {
  const result = await apiClient.POST('/api/v1/public/kiosk-display/session', {
    body: { device_id: deviceId, pin, light },
  })
  return unwrap(result)
}

export async function getKioskDisplay(
  token: string,
  light = true,
  signal?: AbortSignal,
): Promise<KioskDisplaySnapshot> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.GET('/api/v1/public/kiosk-display', {
      params: { query: { light }, header: { authorization: `Bearer ${token}` } },
      signal: requestSignal,
    })
    const snapshot = unwrap(result)
    const spotlight = snapshot.spotlight
    return {
      ...snapshot,
      spotlight: spotlight
        ? {
            ...spotlight,
            recorded_at: spotlight.recorded_at ?? null,
            recognition_event_id: spotlight.recognition_event_id ?? null,
            source: spotlight.source ?? null,
          }
        : null,
    }
  }, signal)
}

export async function rotateKioskDisplaySession(
  token: string,
  signal?: AbortSignal,
): Promise<DisplaySession> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.POST('/api/v1/public/kiosk-display/rotate', {
      body: { display_token: token },
      signal: requestSignal,
    })
    return unwrap(result)
  }, signal)
}

export function kioskDisplayStreamUrl(token: string): string {
  return `/api/v1/public/kiosk-display/stream?token=${encodeURIComponent(token)}`
}

export async function listAuditActivity(
  query: {
    action?: string
    entity_type?: string
    limit?: number
    offset?: number
  },
  signal?: AbortSignal,
): Promise<Page<AuditEntry>> {
  return withJsonResponseDeadline(async (requestSignal) => {
    const result = await apiClient.GET('/api/v1/audit/activity', {
      params: { query: { limit: 50, offset: 0, ...query } },
      signal: requestSignal,
    })
    return unwrap(result) as unknown as Page<AuditEntry>
  }, signal)
}

export async function listClassTeachers(classId: string): Promise<{
  items: {
    user_id: string
    full_name: string | null
    starts_on: string | null
    ends_on: string | null
    is_substitute: boolean
  }[]
}> {
  const result = await apiClient.GET('/api/v1/accounts/classes/{class_id}/teacher-assignments', {
    params: { path: { class_id: classId } },
  })
  return unwrap(result) as unknown as {
    items: {
      user_id: string
      full_name: string | null
      starts_on: string | null
      ends_on: string | null
      is_substitute: boolean
    }[]
  }
}

export async function listTeacherAssignments(accountId: string): Promise<{
  items: {
    class_id: string
    code: string | null
    name: string | null
    starts_on: string | null
    ends_on: string | null
    is_substitute: boolean
  }[]
}> {
  const result = await apiClient.GET('/api/v1/accounts/{account_id}/teacher-assignments', {
    params: { path: { account_id: accountId } },
  })
  return unwrap(result) as unknown as {
    items: {
      class_id: string
      code: string | null
      name: string | null
      starts_on: string | null
      ends_on: string | null
      is_substitute: boolean
    }[]
  }
}

export async function addTeacherAssignment(
  accountId: string,
  body: {
    class_id: string
    starts_on?: string | null
    ends_on?: string | null
    is_substitute: boolean
  },
): Promise<unknown> {
  const result = await apiClient.POST('/api/v1/accounts/{account_id}/teacher-assignments', {
    params: { path: { account_id: accountId } },
    body,
  })
  return unwrap(result)
}

export async function removeTeacherAssignment(
  accountId: string,
  classId: string,
): Promise<unknown> {
  const result = await apiClient.DELETE(
    '/api/v1/accounts/{account_id}/teacher-assignments/{class_id}',
    {
      params: { path: { account_id: accountId, class_id: classId } },
    },
  )
  return unwrap(result)
}

export async function listClassLaboratories(): Promise<{
  items: { class_id: string; laboratory_id: string }[]
}> {
  const result = await apiClient.GET('/api/v1/accounts/class-laboratories')
  return unwrap(result) as unknown as {
    items: { class_id: string; laboratory_id: string }[]
  }
}

export async function addClassLaboratory(classId: string, laboratoryId: string): Promise<unknown> {
  const result = await apiClient.POST('/api/v1/accounts/class-laboratories', {
    body: { class_id: classId, laboratory_id: laboratoryId },
  })
  return unwrap(result)
}

export async function removeClassLaboratory(
  classId: string,
  laboratoryId: string,
): Promise<unknown> {
  const result = await apiClient.DELETE(
    '/api/v1/accounts/class-laboratories/{class_id}/{laboratory_id}',
    { params: { path: { class_id: classId, laboratory_id: laboratoryId } } },
  )
  return unwrap(result)
}

export type PublicKioskOption = {
  device_id: string
  display_name: string
  camera_label: string | null
}

export async function listPublicKioskScreens(laboratoryId: string): Promise<PublicKioskOption[]> {
  const items = await withJsonResponseDeadline(async (signal) => {
    const result = await apiClient.GET('/api/v1/public/kiosk-screens', {
      params: { query: { laboratory_id: laboratoryId } },
      signal,
    })
    return unwrap(result)
  })
  return items.map((item) => ({
    device_id: item.device_id,
    display_name: item.display_name,
    camera_label: item.camera_label ?? null,
  }))
}

/** Authenticated binary browser capture; never upload a frame to the private AI service. */
export async function browserCaptureRequest<T>(
  path: string,
  method = 'GET',
  body?: ArrayBuffer | ReadableStream<Uint8Array> | Record<string, unknown>,
  signal?: AbortSignal,
  kioskGrant?: string,
  onResponseHeaders?: (headers: Headers) => void,
): Promise<T> {
  const headers = new Headers()
  const token = kioskGrant ?? authHandlers.getAccessToken()
  if (token) headers.set('Authorization', 'Bearer ' + token)
  const streaming = typeof ReadableStream !== 'undefined' && body instanceof ReadableStream
  if (streaming || body instanceof ArrayBuffer)
    headers.set('Content-Type', 'application/octet-stream')
  else if (body !== undefined) headers.set('Content-Type', 'application/json')
  const request = new Request(
    new URL(
      '/api/v1/browser-capture/' + (kioskGrant ? 'kiosk/' : '') + path,
      window.location.origin,
    ),
    {
      method,
      headers,
      body:
        streaming || body instanceof ArrayBuffer
          ? body
          : body === undefined
            ? undefined
            : JSON.stringify(body),
      ...(streaming ? { duplex: 'half', redirect: 'error' as const } : {}),
      signal,
      cache: 'no-store',
    },
  )
  let response: Response
  try {
    response = await fetchWithTimeout(request, method === 'GET' ? 2500 : 20000)
  } catch (err) {
    throw toTransportError(err)
  }
  if (response.status === 401 && !kioskGrant) authHandlers.onUnauthorized()
  if (response.status === 204) return undefined as T
  const payload: unknown = await response.json().catch(() => null)
  if (!response.ok) throw toApiError(response.status, payload, response.headers)
  if (!payload) throw new ApiError(502, 'invalid_response', 'Respons server tidak dapat dibaca.')
  onResponseHeaders?.(response.headers)
  return payload as T
}
