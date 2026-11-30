<script setup lang="ts">
import UiDataTable from '../components/ui/UiDataTable.vue'
import UiRowAction from '../components/ui/UiRowAction.vue'
import UiPagination from '../components/ui/UiPagination.vue'
import UiEmptyState from '../components/ui/UiEmptyState.vue'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import UiDrawer from '../components/ui/UiDrawer.vue'
import { UiBadge, UiButton, UiInput, UiModal, UiPageHeader, UiSelect } from '../components/ui'
import {
  addLaborantAssignment,
  addTeacherAssignment,
  ApiError,
  createStaffAccount,
  getStaffAccount,
  grantOptionalPermission,
  listAccounts,
  listClasses,
  listLaboratories,
  listLaborantAssignments,
  listPermissionGrants,
  listTeacherAssignments,
  removeLaborantAssignment,
  removeTeacherAssignment,
  revokeOptionalPermission,
  setStaffPassword,
  updateStaffAccount,
  type Account,
  type AccountDetail,
  type Laboratory,
  type SchoolClass,
  type StaffAccountCreate,
} from '../api/client'

const emptyCreateForm = (): StaffAccountCreate => ({
  full_name: '',
  email: '',
  role: 'TEACHER',
  password: '',
})
const form = ref<StaffAccountCreate>(emptyCreateForm())
const isCreateOpen = ref(false)
const isSaving = ref(false)
const createError = ref<string | null>(null)
const createdMessage = ref<string | null>(null)
const accounts = ref<Account[]>([])
const accountsTotal = ref(0)
const accountsPageSize = 20
const accountsPage = ref(1)
const accountsTotalPages = computed(() =>
  Math.max(1, Math.ceil(accountsTotal.value / accountsPageSize)),
)
const isLoadingAccounts = ref(false)
const accountsError = ref<string | null>(null)
const selectedDetail = ref<AccountDetail | null>(null)
const detailError = ref<string | null>(null)
const laboratories = ref<Laboratory[]>([])
const isLoadingLabOptions = ref(false)
const labOptionsError = ref(false)
const isLoadingClassOptions = ref(false)
const classOptionsError = ref(false)
const ASSIGNMENT_OPTION_PAGE_SIZE = 100
const ASSIGNMENT_WRITE_REFRESH_MESSAGE =
  'Perubahan sudah disimpan. Muat ulang daftar untuk melihat penugasan terbaru.'
const assignments = ref<{ laboratory_id: string; code: string | null; name: string | null }[]>([])
const grants = ref<{
  base_permissions: string[]
  extra_permissions: string[]
  grantable: string[]
}>({
  base_permissions: [],
  extra_permissions: [],
  grantable: [],
})
const permissionGrantsLoadFailed = ref(false)
const isUpdatingGrants = ref(false)
const isSavingAccount = ref(false)
const isLoadingAccountAccess = ref(false)
const assignmentReadState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const assignmentReadError = ref<string | null>(null)
const isWritingAssignment = ref(false)
const canChangeAssignment = computed(
  () => assignmentReadState.value === 'ready' && !isWritingAssignment.value,
)
let drawerVersion = 0
const activeAdditionalPermissions = computed(() =>
  grants.value.extra_permissions.filter(
    (permission) => !grants.value.base_permissions.includes(permission),
  ),
)

import { PERMISSION_META } from '../utils/permissions'

const grantGroups = (permList: string[]): { group: string; perms: string[] }[] => {
  const groups: { group: string; perms: string[] }[] = []
  for (const perm of permList) {
    const group = PERMISSION_META[perm]?.group ?? 'Lainnya'
    const found = groups.find((g) => g.group === group)
    if (found) found.perms.push(perm)
    else groups.push({ group, perms: [perm] })
  }
  return groups
}

const allOperationalSelected = (permList: string[]): boolean =>
  permList.length > 0 && permList.every((p) => grants.value.extra_permissions.includes(p))

const partlyOperationalSelected = (permList: string[]): boolean =>
  !allOperationalSelected(permList) &&
  permList.some((p) => grants.value.extra_permissions.includes(p))

type ManagedRole = 'ADMIN' | 'TEACHER' | 'LABORANT'
const managedRole = (detail: AccountDetail | null): ManagedRole => {
  if (!detail) return 'TEACHER'
  if (detail.roles.includes('ADMIN')) return 'ADMIN'
  if (detail.roles.includes('LABORANT')) return 'LABORANT'
  return 'TEACHER'
}
const isTeacherAccount = (detail: AccountDetail | null): boolean =>
  managedRole(detail) === 'TEACHER'
const isLaborantAccount = (detail: AccountDetail | null): boolean =>
  managedRole(detail) === 'LABORANT'
const isAdminAccount = (detail: AccountDetail | null): boolean => managedRole(detail) === 'ADMIN'
const manageSubtitle = (detail: AccountDetail | null): string => {
  const role = managedRole(detail)
  if (role === 'TEACHER') return 'Kelola guru'
  if (role === 'LABORANT') return 'Kelola laboran'
  return 'Kelola admin'
}
type DrawerScope = { version: number; accountId: string; role: ManagedRole }
function captureDrawer(): DrawerScope | null {
  const current = selectedDetail.value
  return current
    ? { version: drawerVersion, accountId: current.id, role: managedRole(current) }
    : null
}

function ownsDrawer(scope: DrawerScope): boolean {
  return (
    scope.version === drawerVersion &&
    selectedDetail.value?.id === scope.accountId &&
    managedRole(selectedDetail.value) === scope.role
  )
}

const accountRoleLabels: Record<string, string> = {
  ADMIN: 'Admin',
  TEACHER: 'Guru',
  LABORANT: 'Laboran',
}
const accountRoleLabel = (role: string): string => accountRoleLabels[role] ?? role
const permissionLabels = (permissions: string[]): string =>
  permissions.map((permission) => PERMISSION_META[permission]?.label ?? permission).join(', ') ||
  '-'

function permissionDependencyOrder(permissions: string[]): string[] {
  const included = new Set(permissions)
  const visited = new Set<string>()
  const ordered: string[] = []
  const visit = (permission: string): void => {
    if (visited.has(permission)) return
    visited.add(permission)
    const prerequisite = PERMISSION_META[permission]?.needs
    if (prerequisite && included.has(prerequisite)) visit(prerequisite)
    ordered.push(permission)
  }
  permissions.forEach(visit)
  return ordered
}

async function updateGrants(permissions: string[], enabled: boolean): Promise<void> {
  const scope = captureDrawer()
  if (!scope || isUpdatingGrants.value || isSavingAccount.value) return
  isUpdatingGrants.value = true
  detailError.value = null
  manageMessage.value = null
  try {
    const ordered = permissionDependencyOrder(permissions)
    const changes = enabled ? ordered : [...ordered].reverse()
    for (const permission of changes) {
      if (!ownsDrawer(scope)) return
      const active = grants.value.extra_permissions.includes(permission)
      if (active === enabled) continue
      if (enabled) await grantOptionalPermission(scope.accountId, permission)
      else await revokeOptionalPermission(scope.accountId, permission)
      if (!(await refreshPermissionGrants(scope))) return
    }
    if (ownsDrawer(scope)) {
      manageMessage.value = 'Hak akses tambahan diperbarui.'
    }
  } catch (error) {
    if (ownsDrawer(scope)) {
      const errorMessage = formatError(error)
      await refreshPermissionGrants(scope)
      if (ownsDrawer(scope)) detailError.value = errorMessage
    }
  } finally {
    if (ownsDrawer(scope)) isUpdatingGrants.value = false
  }
}

async function onGrantChange(event: Event, permission: string): Promise<void> {
  const input = event.currentTarget as HTMLInputElement
  await updateGrants([permission], input.checked)
  // :checked does not reset a browser-edited input if the reactive value
  // remains unchanged after a rejected request.
  input.checked = grants.value.extra_permissions.includes(permission)
}

async function onGroupGrantChange(event: Event, permissions: string[]): Promise<void> {
  const input = event.currentTarget as HTMLInputElement
  await updateGrants(permissions, input.checked)
  input.checked = allOperationalSelected(permissions)
  input.indeterminate = partlyOperationalSelected(permissions)
}
const editName = ref('')
const editActive = ref(true)
const editOpeningMode = ref<'manual' | 'automatic'>('manual')
const editRole = ref<'TEACHER' | 'LABORANT'>('TEACHER')
const editDeactivationReason = ref('')
const requiresDeactivationReason = computed(
  () => !!selectedDetail.value?.is_active && !editActive.value,
)
const schoolClasses = ref<SchoolClass[]>([])
const teacherAssignments = ref<
  {
    class_id: string
    code: string | null
    name: string | null
    starts_on: string | null
    ends_on: string | null
    is_substitute: boolean
  }[]
>([])
const assignmentDateFormatter = new Intl.DateTimeFormat('id-ID', {
  dateStyle: 'long',
  timeZone: 'UTC',
})

function formatAssignmentDate(value: string): string {
  // A school date is not an instant; anchor the day to the formatter's UTC zone.
  return assignmentDateFormatter.format(new Date(value + 'T00:00:00Z'))
}

function teacherAssignmentPeriod({
  starts_on,
  ends_on,
}: (typeof teacherAssignments.value)[number]): string {
  if (starts_on && ends_on)
    return `${formatAssignmentDate(starts_on)} s.d. ${formatAssignmentDate(ends_on)}`
  if (starts_on) return `mulai ${formatAssignmentDate(starts_on)}`
  if (ends_on) return `s.d. ${formatAssignmentDate(ends_on)}`
  return 'tanpa batas tanggal'
}

const selectedTeacherClass = ref('')
const availableTeacherClasses = computed(() => {
  const assignedClassIds = new Set(teacherAssignments.value.map((item) => item.class_id))
  return schoolClasses.value.filter((schoolClass) => !assignedClassIds.has(schoolClass.id))
})
const manageMessage = ref<string | null>(null)
const managingId = ref<string | null>(null)
const newPassword = ref('')
const showPasswordForm = ref(false)
const setPasswordMessage = ref<string | null>(null)
const setPasswordError = ref<string | null>(null)
const isSettingPassword = ref(false)

async function loadAccounts(nextPage = accountsPage.value): Promise<void> {
  isLoadingAccounts.value = true
  accountsError.value = null
  try {
    const page = await listAccounts({
      limit: accountsPageSize,
      offset: (nextPage - 1) * accountsPageSize,
    })
    accounts.value = page.items
    accountsTotal.value = page.pagination.total
    accountsPage.value = nextPage
  } catch (error) {
    accountsError.value = formatError(error)
  } finally {
    isLoadingAccounts.value = false
  }
}

async function readAssignmentOptions<T extends { id: string }>(
  readPage: (query: {
    limit: number
    offset: number
  }) => Promise<{ items: T[]; pagination: { total: number } }>,
): Promise<T[]> {
  const options = new Map<string, T>()
  let offset = 0
  // Stage all pages before publishing any options. An incomplete list is not
  // an empty list and must not be usable for an assignment.
  for (let pageNumber = 0; pageNumber < 100; pageNumber += 1) {
    const page = await readPage({ limit: ASSIGNMENT_OPTION_PAGE_SIZE, offset })
    for (const item of page.items) {
      if (options.has(item.id)) throw new Error('Pilihan penugasan berubah saat dimuat.')
      options.set(item.id, item)
    }
    offset += page.items.length
    if (offset >= page.pagination.total) return [...options.values()]
    if (!page.items.length) throw new Error('Pilihan penugasan belum lengkap.')
  }
  throw new Error('Pilihan penugasan melebihi batas halaman.')
}

async function loadLabs(): Promise<void> {
  if (isLoadingLabOptions.value) return
  isLoadingLabOptions.value = true
  labOptionsError.value = false
  try {
    laboratories.value = await readAssignmentOptions(listLaboratories)
  } catch {
    laboratories.value = []
    labOptionsError.value = true
  } finally {
    isLoadingLabOptions.value = false
  }
}

async function refreshPermissionGrants(scope: DrawerScope): Promise<boolean> {
  if (!ownsDrawer(scope)) return false
  try {
    const result = await listPermissionGrants(scope.accountId)
    if (!ownsDrawer(scope)) return false
    grants.value = result
    permissionGrantsLoadFailed.value = false
    return true
  } catch (error) {
    if (ownsDrawer(scope)) {
      permissionGrantsLoadFailed.value = true
      detailError.value = formatError(error)
    }
    return false
  }
}

async function readStaffAssignments(scope: DrawerScope): Promise<boolean> {
  if (!ownsDrawer(scope) || scope.role === 'ADMIN' || assignmentReadState.value === 'loading') {
    return false
  }
  assignmentReadState.value = 'loading'
  assignmentReadError.value = null
  try {
    if (scope.role === 'LABORANT') {
      const { items } = await listLaborantAssignments(scope.accountId)
      if (!ownsDrawer(scope)) return false
      assignments.value = items
    } else {
      const { items } = await listTeacherAssignments(scope.accountId)
      if (!ownsDrawer(scope)) return false
      teacherAssignments.value = items
    }
    assignmentReadState.value = 'ready'
    return true
  } catch (error) {
    if (ownsDrawer(scope)) {
      assignmentReadState.value = 'error'
      assignmentReadError.value = formatError(error)
    }
    return false
  }
}

async function retryStaffAssignments(): Promise<void> {
  const scope = captureDrawer()
  if (!scope || assignmentReadState.value !== 'error' || isWritingAssignment.value) return
  const refreshed = await readStaffAssignments(scope)
  if (refreshed && ownsDrawer(scope) && manageMessage.value === ASSIGNMENT_WRITE_REFRESH_MESSAGE) {
    manageMessage.value = 'Perubahan disimpan dan penugasan terbaru sudah dimuat.'
  }
}

async function loadAccountAccess(scope: DrawerScope): Promise<void> {
  assignments.value = []
  teacherAssignments.value = []
  selectedTeacherClass.value = ''
  assignmentReadState.value = 'idle'
  assignmentReadError.value = null
  isWritingAssignment.value = false
  grants.value = { base_permissions: [], extra_permissions: [], grantable: [] }
  permissionGrantsLoadFailed.value = false
  isLoadingAccountAccess.value = scope.role !== 'ADMIN'
  if (scope.role === 'ADMIN') return
  void readStaffAssignments(scope)
  try {
    await refreshPermissionGrants(scope)
  } finally {
    if (ownsDrawer(scope)) isLoadingAccountAccess.value = false
  }
}

async function selectAccount(account: Account): Promise<void> {
  if (managingId.value) return
  const version = ++drawerVersion
  managingId.value = account.id
  detailError.value = null
  manageMessage.value = null
  permissionGrantsLoadFailed.value = false
  showPasswordForm.value = false
  setPasswordMessage.value = null
  setPasswordError.value = null
  newPassword.value = ''
  try {
    const detail = await getStaffAccount(account.id)
    if (version !== drawerVersion || detail.id !== account.id) return
    selectedDetail.value = detail
    editName.value = detail.full_name
    editActive.value = detail.is_active
    editOpeningMode.value = detail.opening_mode === 'automatic' ? 'automatic' : 'manual'
    editRole.value = detail.roles.includes('TEACHER') ? 'TEACHER' : 'LABORANT'
    editDeactivationReason.value = ''
    const scope = captureDrawer()
    if (scope) void loadAccountAccess(scope)
  } catch (error) {
    if (version === drawerVersion) detailError.value = formatError(error)
  } finally {
    if (version === drawerVersion) managingId.value = null
  }
}

function closeManage(): void {
  drawerVersion += 1
  managingId.value = null
  selectedDetail.value = null
  isUpdatingGrants.value = false
  newPassword.value = ''
  showPasswordForm.value = false
  setPasswordMessage.value = null
  setPasswordError.value = null
}

function openPasswordForm(): void {
  newPassword.value = ''
  setPasswordMessage.value = null
  setPasswordError.value = null
  showPasswordForm.value = true
}

function closePasswordForm(): void {
  if (isSettingPassword.value) return
  newPassword.value = ''
  setPasswordError.value = null
  showPasswordForm.value = false
}

async function saveAccount(): Promise<void> {
  if (!selectedDetail.value || isSavingAccount.value || isUpdatingGrants.value) return
  detailError.value = null
  manageMessage.value = null
  if (requiresDeactivationReason.value && !editDeactivationReason.value.trim()) {
    detailError.value = 'Masukkan alasan penonaktifan sebelum menyimpan.'
    return
  }
  const accountId = selectedDetail.value.id
  const saveDrawerVersion = drawerVersion
  const ownsSaveDrawer = () =>
    drawerVersion === saveDrawerVersion && selectedDetail.value?.id === accountId
  isSavingAccount.value = true
  try {
    const roleForSave = managedRole(selectedDetail.value)
    const updated = await updateStaffAccount(accountId, {
      full_name: editName.value.trim() || undefined,
      is_active: editActive.value,
      opening_mode: roleForSave === 'TEACHER' ? editOpeningMode.value : undefined,
      role: roleForSave === 'ADMIN' || editRole.value === roleForSave ? undefined : editRole.value,
      deactivation_reason: requiresDeactivationReason.value
        ? editDeactivationReason.value.trim()
        : undefined,
    })
    void loadAccounts()
    if (!ownsSaveDrawer()) return
    selectedDetail.value = updated
    const role = managedRole(updated)
    if (role !== roleForSave) {
      editOpeningMode.value = updated.opening_mode === 'automatic' ? 'automatic' : 'manual'
      const scope = captureDrawer()
      if (scope) await loadAccountAccess(scope)
    }
    if (!ownsSaveDrawer()) return
    manageMessage.value = 'Pengaturan akun disimpan.'
  } catch (error) {
    if (ownsSaveDrawer()) detailError.value = formatError(error)
  } finally {
    isSavingAccount.value = false
  }
}

async function doSetPassword(): Promise<void> {
  if (!selectedDetail.value || isSettingPassword.value) return
  setPasswordError.value = null
  setPasswordMessage.value = null
  const value = newPassword.value
  if (value.length < 8) {
    setPasswordError.value = 'Kata sandi minimal 8 karakter tanpa spasi.'
    return
  }
  if (/\s/.test(value)) {
    setPasswordError.value = 'Kata sandi tidak boleh mengandung spasi.'
    return
  }
  isSettingPassword.value = true
  try {
    await setStaffPassword(selectedDetail.value.id, value)
    newPassword.value = ''
    showPasswordForm.value = false
    setPasswordMessage.value =
      'Kata sandi diperbarui. Staf dapat langsung masuk memakai kata sandi baru.'
  } catch (error) {
    setPasswordError.value = formatError(error)
  } finally {
    isSettingPassword.value = false
  }
}

async function writeStaffAssignment(
  scope: DrawerScope,
  write: () => Promise<unknown>,
  message: string,
): Promise<void> {
  if (!ownsDrawer(scope) || !canChangeAssignment.value) return
  isWritingAssignment.value = true
  detailError.value = null
  manageMessage.value = null
  try {
    await write()
    if (!ownsDrawer(scope)) return
    const refreshed = await readStaffAssignments(scope)
    if (ownsDrawer(scope)) {
      manageMessage.value = refreshed ? message : ASSIGNMENT_WRITE_REFRESH_MESSAGE
    }
  } catch (error) {
    if (ownsDrawer(scope)) detailError.value = formatError(error)
  } finally {
    if (ownsDrawer(scope)) isWritingAssignment.value = false
  }
}

function assignLab(labId: string): void {
  const scope = captureDrawer()
  if (
    !scope ||
    scope.role !== 'LABORANT' ||
    !labId ||
    isLoadingLabOptions.value ||
    labOptionsError.value
  )
    return
  void writeStaffAssignment(
    scope,
    () => addLaborantAssignment(scope.accountId, labId),
    'Penugasan lab diperbarui.',
  )
}

function unassignLab(labId: string): void {
  const scope = captureDrawer()
  if (!scope || scope.role !== 'LABORANT') return
  void writeStaffAssignment(
    scope,
    () => removeLaborantAssignment(scope.accountId, labId),
    'Penugasan lab diperbarui.',
  )
}

async function loadClassOptions(): Promise<void> {
  if (isLoadingClassOptions.value) return
  isLoadingClassOptions.value = true
  classOptionsError.value = false
  try {
    schoolClasses.value = await readAssignmentOptions(listClasses)
  } catch {
    schoolClasses.value = []
    selectedTeacherClass.value = ''
    classOptionsError.value = true
  } finally {
    isLoadingClassOptions.value = false
  }
}

function assignTeacherClass(): void {
  const scope = captureDrawer()
  const classId = selectedTeacherClass.value
  if (
    !scope ||
    scope.role !== 'TEACHER' ||
    !classId ||
    isLoadingClassOptions.value ||
    classOptionsError.value
  )
    return
  void writeStaffAssignment(
    scope,
    async () => {
      await addTeacherAssignment(scope.accountId, { class_id: classId, is_substitute: false })
      if (ownsDrawer(scope)) selectedTeacherClass.value = ''
    },
    'Penugasan guru diperbarui.',
  )
}

function unassignTeacherClass(classId: string): void {
  const scope = captureDrawer()
  if (!scope || scope.role !== 'TEACHER') return
  void writeStaffAssignment(
    scope,
    () => removeTeacherAssignment(scope.accountId, classId),
    'Penugasan guru diperbarui.',
  )
}

onMounted(() => {
  void loadAccounts()
  void loadLabs()
  void loadClassOptions()
})
onBeforeUnmount(() => {
  drawerVersion += 1
})

function formatError(error: unknown): string {
  if (error instanceof ApiError) {
    const details = error.details?.map((item) => `${item.field}: ${item.message}`)
    return details?.length ? details.join(' · ') : error.message
  }
  return 'Permintaan tidak dapat diproses. Coba lagi.'
}

async function submitForm(): Promise<void> {
  createError.value = null
  isSaving.value = true
  try {
    const created = await createStaffAccount({
      ...form.value,
      full_name: form.value.full_name.trim(),
      email: form.value.email.trim(),
    })
    createdMessage.value = `Akun ${created.full_name} berhasil dibuat.`
    isCreateOpen.value = false
    form.value = emptyCreateForm()
    void loadAccounts()
  } catch (error) {
    createError.value = formatError(error)
  } finally {
    isSaving.value = false
  }
}

function openCreate(): void {
  form.value = emptyCreateForm()
  createError.value = null
  createdMessage.value = null
  isCreateOpen.value = true
}

function closeCreate(): void {
  if (isSaving.value) return
  isCreateOpen.value = false
  form.value.password = ''
}
</script>

<template>
  <div class="st-page" aria-label="Kelola akun staf">
    <UiPageHeader
      eyebrow="Administrasi"
      title="Kelola akun staf"
      description="Kelola akses guru dan laboran."
    >
      <template #actions>
        <UiButton variant="primary" type="button" @click="openCreate">Tambah Staf</UiButton>
      </template>
    </UiPageHeader>

    <p v-if="createdMessage" class="master-data__success" role="status">
      {{ createdMessage }}
    </p>

    <section class="master-data__panel">
      <div class="master-data__panel-heading">
        <div>
          <p class="master-data__eyebrow">Akun internal · {{ accountsTotal }} terdaftar</p>
          <h2>Akun staf terdaftar</h2>
        </div>
        <UiButton
          variant="secondary"
          type="button"
          :disabled="isLoadingAccounts"
          @click="loadAccounts()"
        >
          {{ isLoadingAccounts ? 'Memuat…' : 'Muat ulang' }}
        </UiButton>
      </div>
      <p v-if="accountsError" class="st-alert st-alert--error" role="alert">{{ accountsError }}</p>
      <UiDataTable
        caption="Akun staf terdaftar"
        data-testid="account-list"
        :busy="isLoadingAccounts"
      >
        <thead>
          <tr>
            <th scope="col">Nama</th>
            <th scope="col">Email</th>
            <th scope="col">Peran</th>
            <th scope="col">Status</th>
            <th scope="col" class="st-table__actions">Aksi</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!accounts.length">
            <td colspan="5" class="st-table__empty">
              <UiEmptyState
                :title="
                  isLoadingAccounts
                    ? 'Memuat daftar akun…'
                    : accountsError
                      ? 'Daftar akun belum dapat dimuat'
                      : 'Belum ada akun staf terdaftar'
                "
              />
            </td>
          </tr>
          <tr v-for="account in accounts" :key="account.id">
            <td class="st-table__mono">{{ account.full_name }}</td>
            <td>{{ account.email }}</td>
            <td>
              <div class="accounts-view__roles">
                <UiBadge
                  v-for="role in account.roles"
                  :key="role"
                  :tone="role === 'ADMIN' ? 'info' : 'neutral'"
                >
                  {{ accountRoleLabel(role) }}
                </UiBadge>
                <span v-if="!account.roles.length" class="st-table__muted">Tanpa peran</span>
              </div>
            </td>
            <td>
              <UiBadge :tone="account.is_active ? 'present' : 'absent'">
                {{ account.is_active ? 'Aktif' : 'Nonaktif' }}
              </UiBadge>
            </td>
            <td class="st-table__actions">
              <UiRowAction
                v-if="!account.roles.includes('ADMIN')"
                :data-testid="'manage-' + account.id"
                :disabled="managingId === account.id"
                title="Kelola akun"
                icon="edit"
                @click="selectAccount(account)"
              >
                {{ managingId === account.id ? 'Membuka…' : 'Kelola' }}
              </UiRowAction>
              <span v-else class="st-table__muted" aria-label="Akun administrator"> — </span>
            </td>
          </tr>
        </tbody>
      </UiDataTable>
      <UiPagination
        :page="accountsPage"
        :total-pages="accountsTotalPages"
        :page-size="accountsPageSize"
        :total="accountsTotal"
        :disabled="isLoadingAccounts"
        label="akun staf"
        @update:page="loadAccounts"
      />
    </section>

    <UiModal v-if="isCreateOpen" title="Tambah Staf" @close="closeCreate">
      <p class="accounts-view__hint">
        Isi identitas dan pilih peran staf. Kata sandi ini digunakan untuk masuk.
      </p>
      <p v-if="createError" class="st-alert st-alert--error" role="alert">{{ createError }}</p>
      <form id="create-staff-form" class="master-data__form" @submit.prevent="submitForm">
        <label>
          Nama lengkap
          <UiInput
            v-model="form.full_name"
            required
            minlength="2"
            maxlength="200"
            autocomplete="name"
          />
        </label>
        <label>
          Email untuk masuk
          <UiInput
            v-model="form.email"
            type="email"
            required
            maxlength="320"
            autocomplete="email"
          />
        </label>
        <label>
          Peran
          <UiSelect v-model="form.role" required>
            <option value="TEACHER">Guru</option>
            <option value="LABORANT">Laboran</option>
          </UiSelect>
        </label>
        <label>
          Kata sandi (minimal 8 karakter, tanpa spasi)
          <UiInput
            v-model="form.password"
            type="password"
            required
            minlength="8"
            maxlength="200"
            pattern="\S{8,200}"
            title="Kata sandi minimal 8 karakter tanpa spasi."
            autocomplete="new-password"
          />
        </label>
      </form>
      <template #footer>
        <UiButton variant="secondary" type="button" :disabled="isSaving" @click="closeCreate">
          Batal
        </UiButton>
        <UiButton variant="primary" type="submit" form="create-staff-form" :disabled="isSaving">
          {{ isSaving ? 'Membuat akun…' : 'Buat akun' }}
        </UiButton>
      </template>
    </UiModal>

    <UiDrawer
      v-if="selectedDetail"
      :title="`${selectedDetail.full_name} · ${selectedDetail.email}`"
      :subtitle="manageSubtitle(selectedDetail)"
      data-testid="account-manage"
      @close="closeManage"
    >
      <div class="accounts-view__manage">
        <p v-if="detailError" class="master-data__alert" role="alert">{{ detailError }}</p>
        <p
          v-if="permissionGrantsLoadFailed"
          class="st-alert st-alert--error"
          role="alert"
          data-testid="permission-grants-load-error"
        >
          Hak akses belum berhasil dimuat. Bagian izin disembunyikan agar akses bawaan tidak
          ditampilkan secara keliru.
        </p>
        <p v-if="isLoadingAccountAccess" class="accounts-view__hint" role="status">
          Memuat hak akses…
        </p>
        <p v-if="manageMessage" class="master-data__success" role="status">{{ manageMessage }}</p>
        <section class="accounts-view__section" aria-labelledby="account-settings-heading">
          <div class="accounts-view__summary" aria-label="Status akun">
            <UiBadge tone="info">{{
              selectedDetail.roles.map(accountRoleLabel).join(', ')
            }}</UiBadge>
            <UiBadge :tone="selectedDetail.is_active ? 'present' : 'neutral'">
              {{ selectedDetail.is_active ? 'Aktif' : 'Nonaktif' }}
            </UiBadge>
            <UiBadge v-if="isTeacherAccount(selectedDetail)" tone="neutral">
              {{ editOpeningMode === 'automatic' ? 'Buka otomatis' : 'Sesi manual' }}
            </UiBadge>
          </div>
          <h3 id="account-settings-heading">Pengaturan akun</h3>
          <form class="master-data__form" @submit.prevent="saveAccount">
            <label>
              Nama lengkap
              <UiInput v-model="editName" minlength="2" maxlength="200" required />
            </label>
            <label>
              Status akun
              <select v-model="editActive">
                <option :value="true">Aktif</option>
                <option :value="false">Nonaktif</option>
              </select>
            </label>
            <label v-if="requiresDeactivationReason">
              Alasan penonaktifan (wajib, dicatat dalam audit)
              <UiInput
                v-model="editDeactivationReason"
                required
                maxlength="500"
                placeholder="mis. mutasi / masa tugas selesai"
              />
            </label>
            <label v-if="!isAdminAccount(selectedDetail)">
              Peran akun
              <UiSelect v-model="editRole" data-testid="edit-role">
                <option value="TEACHER">Guru</option>
                <option value="LABORANT">Laboran</option>
              </UiSelect>
            </label>
            <p v-if="!isAdminAccount(selectedDetail)" class="accounts-view__hint">
              Jika peran berubah, penugasan dan izin yang tidak sesuai akan dilepas. Perubahan ini
              dicatat dalam audit.
            </p>
            <label v-if="isTeacherAccount(selectedDetail)">
              Mode pembukaan sesi (guru)
              <UiSelect v-model="editOpeningMode">
                <option value="manual">Saya membuka sesi sendiri</option>
                <option value="automatic">Sesi saya dibuka otomatis sesuai jadwal</option>
              </UiSelect>
            </label>
            <p v-if="isTeacherAccount(selectedDetail)" class="accounts-view__hint">
              Mode otomatis hanya berlaku untuk jadwal milik guru ini.
            </p>
            <div class="master-data__form-actions">
              <UiButton
                variant="primary"
                type="submit"
                :disabled="isSavingAccount || isUpdatingGrants"
              >
                {{ isSavingAccount ? 'Menyimpan…' : 'Simpan perubahan' }}
              </UiButton>
            </div>
          </form>
        </section>

        <section class="accounts-view__section" aria-labelledby="account-password-heading">
          <div class="accounts-view__section-heading">
            <div>
              <h3 id="account-password-heading">Kata sandi</h3>
              <p class="accounts-view__hint">
                Staf perlu masuk kembali setelah kata sandi diganti.
              </p>
            </div>
            <UiButton
              v-if="!showPasswordForm"
              variant="secondary"
              type="button"
              data-testid="open-password-form"
              @click="openPasswordForm"
            >
              Ganti kata sandi
            </UiButton>
          </div>
          <form
            v-if="showPasswordForm"
            class="master-data__form accounts-view__password-form"
            @submit.prevent="doSetPassword"
          >
            <label>
              Kata sandi baru (min. 8 karakter, tanpa spasi)
              <UiInput
                v-model="newPassword"
                type="password"
                required
                minlength="8"
                maxlength="200"
                autocomplete="new-password"
                data-testid="set-password-input"
              />
            </label>
            <div class="master-data__form-actions">
              <UiButton
                variant="secondary"
                type="button"
                :disabled="isSettingPassword"
                @click="closePasswordForm"
              >
                Batal
              </UiButton>
              <UiButton
                variant="primary"
                type="submit"
                :disabled="isSettingPassword || newPassword.length < 8 || /\s/.test(newPassword)"
                data-testid="set-password-submit"
              >
                {{ isSettingPassword ? 'Menyimpan…' : 'Simpan kata sandi' }}
              </UiButton>
            </div>
          </form>
          <p v-if="setPasswordMessage" class="master-data__success" role="status">
            {{ setPasswordMessage }}
          </p>
          <p v-if="setPasswordError" class="master-data__alert" role="alert">
            {{ setPasswordError }}
          </p>
        </section>
        <p v-if="assignmentReadState === 'loading'" class="accounts-view__hint" role="status">
          Memuat daftar penugasan…
        </p>
        <div v-else-if="assignmentReadError" class="st-alert st-alert--error">
          <p role="alert" data-testid="staff-assignment-read-error">
            Daftar penugasan belum dapat dimuat. {{ assignmentReadError }}
          </p>
          <UiButton
            variant="secondary"
            size="sm"
            type="button"
            data-testid="retry-staff-assignment-read"
            :disabled="isWritingAssignment"
            @click="retryStaffAssignments"
          >
            Muat ulang daftar penugasan
          </UiButton>
        </div>
        <template v-if="isTeacherAccount(selectedDetail)">
          <section class="accounts-view__section" aria-labelledby="teacher-assignments-heading">
            <h3 id="teacher-assignments-heading">Penugasan guru</h3>
            <p class="accounts-view__hint">
              Akses guru mengikuti penugasan dan masa berlakunya. Kelas dengan penugasan yang sudah
              tercatat tidak muncul di pilihan, termasuk apabila tanggal akhirnya telah lewat.
            </p>
            <ul v-if="assignmentReadState === 'ready'" class="accounts-view__assignments">
              <li v-for="t in teacherAssignments" :key="t.class_id">
                <span
                  >{{ t.code }} - {{ t.name }}<small v-if="t.is_substitute"> · Pengganti</small>
                  <small class="accounts-view__hint" data-testid="teacher-assignment-period">
                    Masa penugasan: {{ teacherAssignmentPeriod(t) }}
                  </small>
                </span>
                <UiButton
                  variant="text"
                  type="button"
                  :disabled="!canChangeAssignment"
                  @click="unassignTeacherClass(t.class_id)"
                >
                  Lepas
                </UiButton>
              </li>
              <li v-if="!teacherAssignments.length" class="accounts-view__empty">
                Belum ada penugasan kelas.
              </li>
            </ul>
            <div v-if="classOptionsError">
              <p class="st-alert st-alert--error" role="alert">Pilihan kelas belum dapat dimuat.</p>
              <UiButton
                variant="secondary"
                type="button"
                data-testid="retry-kelas-options"
                @click="loadClassOptions"
              >
                Coba lagi muat kelas
              </UiButton>
            </div>
            <form class="master-data__form" @submit.prevent="assignTeacherClass">
              <label>
                Tambah penugasan kelas
                <UiSelect
                  v-model="selectedTeacherClass"
                  aria-label="Pilih kelas untuk guru"
                  :disabled="!canChangeAssignment || isLoadingClassOptions || classOptionsError"
                >
                  <option value="">
                    {{ isLoadingClassOptions ? 'Memuat pilihan kelas…' : 'Pilih kelas…' }}
                  </option>
                  <option v-for="c in availableTeacherClasses" :key="c.id" :value="c.id">
                    {{ c.code }} - {{ c.name }}
                  </option>
                </UiSelect>
              </label>
              <div class="master-data__form-actions">
                <UiButton
                  variant="secondary"
                  type="submit"
                  :disabled="
                    !canChangeAssignment ||
                    !selectedTeacherClass ||
                    isLoadingClassOptions ||
                    classOptionsError
                  "
                >
                  Tugaskan
                </UiButton>
              </div>
            </form>
          </section>
        </template>
        <template v-if="isLaborantAccount(selectedDetail)">
          <section class="accounts-view__section" aria-labelledby="laborant-assignments-heading">
            <h3 id="laborant-assignments-heading">Penugasan laboran</h3>
            <p class="accounts-view__hint">
              Data yang dibaca laboran dibatasi pada laboratorium yang ditugaskan.
            </p>
            <ul v-if="assignmentReadState === 'ready'" class="accounts-view__assignments">
              <li v-for="a in assignments" :key="a.laboratory_id">
                <span>{{ a.code }} - {{ a.name }}</span>
                <UiButton
                  variant="text"
                  type="button"
                  :disabled="!canChangeAssignment"
                  @click="unassignLab(a.laboratory_id)"
                >
                  Lepas
                </UiButton>
              </li>
              <li v-if="!assignments.length" class="accounts-view__empty">
                Belum ada penugasan laboratorium.
              </li>
            </ul>
            <div v-if="labOptionsError">
              <p class="st-alert st-alert--error" role="alert">
                Pilihan laboratorium belum dapat dimuat.
              </p>
              <UiButton
                variant="secondary"
                type="button"
                data-testid="retry-laboratorium-options"
                @click="loadLabs"
              >
                Coba lagi muat laboratorium
              </UiButton>
            </div>
            <label class="accounts-view__field">
              Tambah laboratorium
              <UiSelect
                aria-label="Pilih lab untuk laboran"
                :disabled="!canChangeAssignment || isLoadingLabOptions || labOptionsError"
                @change="
                  (event: Event) => {
                    const input = event.target as HTMLSelectElement
                    assignLab(input.value)
                    input.value = ''
                  }
                "
              >
                <option value="">
                  {{ isLoadingLabOptions ? 'Memuat pilihan laboratorium…' : 'Pilih laboratorium…' }}
                </option>
                <option v-for="lab in laboratories" :key="lab.id" :value="lab.id">
                  {{ lab.code }} - {{ lab.name }}
                </option>
              </UiSelect>
            </label>
          </section>
        </template>
        <template
          v-if="
            (isLaborantAccount(selectedDetail) || isTeacherAccount(selectedDetail)) &&
            !permissionGrantsLoadFailed &&
            !isLoadingAccountAccess
          "
        >
          <section class="accounts-view__section" aria-labelledby="account-permissions-heading">
            <h3 id="account-permissions-heading">Akses akun</h3>
            <div class="accounts-view__permission-summary">
              <h4>Akses bawaan {{ isTeacherAccount(selectedDetail) ? 'guru' : 'laboran' }}</h4>
              <p class="accounts-view__hint">Otomatis aktif dari role.</p>
              <div class="accounts-view__roles" data-testid="base-permissions">
                <UiBadge
                  v-for="permission in grants.base_permissions"
                  :key="permission"
                  tone="info"
                >
                  {{ PERMISSION_META[permission]?.label ?? permission }}
                </UiBadge>
                <span v-if="!grants.base_permissions.length" class="accounts-view__hint">
                  Tidak ada akses bawaan.
                </span>
              </div>
            </div>
            <div class="accounts-view__permission-extra">
              <h4>Hak akses tambahan</h4>
              <p class="accounts-view__hint">
                Tambahkan izin di luar akses bawaan peran bila diperlukan.
              </p>
            </div>
            <div class="accounts-view__permission-groups">
              <div
                v-for="group in grantGroups(grants.grantable)"
                :key="group.group"
                class="accounts-view__permission-group"
              >
                <div class="accounts-view__permission-group-heading">
                  <h4>{{ group.group }}</h4>
                  <label class="accounts-view__select-all">
                    <input
                      type="checkbox"
                      :checked="allOperationalSelected(group.perms)"
                      :indeterminate.prop="partlyOperationalSelected(group.perms)"
                      :disabled="isUpdatingGrants || isSavingAccount"
                      @change="onGroupGrantChange($event, group.perms)"
                    />
                    Pilih semua
                  </label>
                </div>
                <ul class="accounts-view__permission-list">
                  <li
                    v-for="perm in group.perms"
                    :key="perm"
                    class="accounts-view__permission-item"
                  >
                    <label>
                      <input
                        type="checkbox"
                        :checked="grants.extra_permissions.includes(perm)"
                        :disabled="isUpdatingGrants || isSavingAccount"
                        @change="onGrantChange($event, perm)"
                      />
                      <span>{{ PERMISSION_META[perm]?.label ?? perm }}</span>
                    </label>
                    <details class="accounts-view__permission-details">
                      <summary>Detail izin</summary>
                      <small class="accounts-view__hint">
                        {{ PERMISSION_META[perm]?.hint ?? '' }}
                        <span v-if="PERMISSION_META[perm]?.needs">
                          Butuh: {{ PERMISSION_META[perm]?.needs }}.
                          <span
                            v-if="grants.base_permissions.includes(PERMISSION_META[perm].needs)"
                          >
                            Termasuk dalam akses bawaan peran.
                          </span>
                        </span>
                      </small>
                    </details>
                  </li>
                </ul>
              </div>
            </div>
            <p class="accounts-view__hint" data-testid="additional-permissions-summary">
              Hak akses tambahan aktif: {{ permissionLabels(activeAdditionalPermissions) }}
            </p>
            <details class="accounts-view__access-help" data-testid="grant-impact">
              <summary>Tentang hak akses</summary>
              <p class="accounts-view__hint">
                {{
                  isTeacherAccount(selectedDetail)
                    ? 'Koreksi sesi tertutup memerlukan alasan dan tercatat pada audit.'
                    : 'Izin mengatur menu operasional yang dapat dibuka laboran. Data lab tetap mengikuti penugasan laboratorium.'
                }}
              </p>
            </details>
          </section>
        </template>
      </div>
    </UiDrawer>
  </div>
</template>
