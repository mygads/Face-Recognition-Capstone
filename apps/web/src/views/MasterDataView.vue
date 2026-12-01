<script setup lang="ts">
import UiDataTable from '../components/ui/UiDataTable.vue'
import UiRowAction from '../components/ui/UiRowAction.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { deviceHealthLabel } from '../utils/attendanceStatus'
import {
  addClassLaboratory,
  ApiError,
  commitStudentImport,
  createClass,
  createLaboratory,
  createStudent,
  deleteClass,
  deleteStudent,
  enrollStudent,
  moveStudentToClass,
  getClass,
  getLaboratory,
  getStudent,
  listClassLaboratories,
  listClassTeachers,
  removeClassLaboratory,
  listClasses,
  listDevices,
  listLabLaborants,
  listLaboratories,
  listStudents,
  downloadStudentImportTemplate,
  previewStudentImport,
  removeStudentFromClass,
  updateClass,
  updateLaboratory,
  updateStudent,
  type ClassDetails,
  type Device,
  type Laboratory,
  type SchoolClass,
  type Student,
  type StudentDetails,
  type StudentImportPreview,
} from '../api/client'
import UiAvatar from '../components/ui/UiAvatar.vue'
import UiBadge from '../components/ui/UiBadge.vue'
import UiButton from '../components/ui/UiButton.vue'
import UiCard from '../components/ui/UiCard.vue'
import UiDrawer from '../components/ui/UiDrawer.vue'
import UiEmptyState from '../components/ui/UiEmptyState.vue'
import UiField from '../components/ui/UiField.vue'
import UiInput from '../components/ui/UiInput.vue'
import UiModal from '../components/ui/UiModal.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'
import UiPagination from '../components/ui/UiPagination.vue'
import UiSearchInput from '../components/ui/UiSearchInput.vue'
import UiSelect from '../components/ui/UiSelect.vue'
import UiTabs from '../components/ui/UiTabs.vue'

type MasterTab = 'students' | 'classes' | 'laboratories'
type OptionsLoadState = 'loading' | 'loaded' | 'error'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const canManage = computed(() => auth.account?.roles.includes('ADMIN') ?? false)

const tab = ref<MasterTab>('students')
const rows = ref<(Student | SchoolClass | Laboratory)[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 10
const searchText = ref('')
const search = ref('')
const classFilter = ref('')
const statusFilter = ref('')
const isLoading = ref(false)
let rowsLoadVersion = 0
const errorMessage = ref<string | null>(null)
const formError = ref<string | null>(null)
const nisAvailability = computed(() => {
  const raw = String(form.value.student_number ?? '').trim()
  if (!raw) return 'idle' as const
  const taken = (rows.value as { id?: string; student_number?: string }[]).some(
    (r) => r.student_number?.trim() === raw && (!editingId.value || r.id !== editingId.value),
  )
  return taken ? ('taken' as const) : ('ok' as const)
})
const successMessage = ref<string | null>(null)
const pendingDelete = ref<
  { kind: 'student'; item: Student } | { kind: 'class'; item: SchoolClass } | null
>(null)
const isDeleting = ref(false)
const deleteError = ref<string | null>(null)

// form modal tambah/edit
const isFormOpen = ref(false)
const editingId = ref<string | null>(null)
const form = ref<Record<string, string | number | boolean>>({})
const editingStudentClasses = ref<Student['classes']>([])
const editingStudentPrimaryClassId = ref<string | null>(null)

// import
const isImportOpen = ref(false)
const isImportLoading = ref(false)
const isImportCommitting = ref(false)
const importFile = ref<File | null>(null)
const importMapping = ref({
  student_number_column: 'NIS/NISN',
  full_name_column: 'Nama Lengkap',
  class_code_column: 'Kode Kelas',
})
const importPreview = ref<StudentImportPreview | null>(null)
const importPreviewSummary = ref<HTMLElement | null>(null)
let importRequestVersion = 0
let validatedImportFile: File | null = null
const importPreviewPage = ref(1)
const importPreviewPageSize = 8
const importPreviewRows = computed(() => {
  const preview = importPreview.value?.rows ?? []
  return [...preview.filter((row) => !row.valid), ...preview.filter((row) => row.valid)]
})
const visibleImportRows = computed(() => {
  const start = (importPreviewPage.value - 1) * importPreviewPageSize
  return importPreviewRows.value.slice(start, start + importPreviewPageSize)
})
const importError = ref<string | null>(null)
const importOutcomeUnknown = ref(false)
const importCheckNotice = ref(false)
const isDownloadingTemplate = ref(false)

// detail siswa
const studentDetail = ref<StudentDetails | null>(null)
function displayShortDate(value: string | null | undefined): string {
  if (!value) return '-'
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return '-'
  return d.toLocaleDateString('id-ID', { day: 'numeric', month: 'short', year: 'numeric' })
}

function editStudentFromDetail(): void {
  if (!studentDetail.value || !canManage.value) return
  openEditStudent(studentDetail.value)
  closeStudentDrawer()
}

const isStudentDrawerOpen = ref(false)

// detail kelas
const classDetail = ref<ClassDetails | null>(null)
const classTeachers = ref<
  {
    user_id: string
    full_name: string | null
    starts_on: string | null
    ends_on: string | null
    is_substitute: boolean
  }[]
>([])
const classTab = ref<'members' | 'teachers'>('members')
const detailStudents = ref<Student[]>([])
const studentToEnroll = ref('')
const isDetailLoading = ref(false)
const studentOptionsLoadState = ref<OptionsLoadState>('loading')
let classOptionsVersion = 0
let studentOptionsVersion = 0
let detailVersion = 0
let detailScope = 0

// detail lab
const labDetail = ref<Laboratory | null>(null)
const labDetailReadError = ref<string | null>(null)
const labDevices = ref<Device[]>([])
const labMappedClassIds = ref(new Set<string>())
const labMappingLoadState = ref<OptionsLoadState>('loading')
let labMappingVersion = 0
const selectedLabClassId = ref('')
const labMappingMessage = ref<string | null>(null)
const labMappingError = ref<string | null>(null)
const labStaff = ref<{ user_id: string; full_name: string | null; email: string | null }[]>([])
type LabPanel = 'devices' | 'staff'
const labPanelState = ref<Record<LabPanel, OptionsLoadState>>({
  devices: 'loading',
  staff: 'loading',
})
const labPanelReads: Partial<Record<LabPanel, AbortController>> = {}

const tabs = [
  { id: 'students', label: 'Siswa' },
  { id: 'classes', label: 'Kelas' },
  { id: 'laboratories', label: 'Laboratorium' },
]
const tabPaths: Record<MasterTab, string> = {
  students: '/app/master-data/students',
  classes: '/app/master-data/classes',
  laboratories: '/app/master-data/laboratories',
}
const classOptions = ref<SchoolClass[]>([])
const classOptionsLoadState = ref<OptionsLoadState>('loading')
const labOptionsReady = computed(
  () => classOptionsLoadState.value === 'loaded' && labMappingLoadState.value === 'loaded',
)
const labClasses = computed(() =>
  classOptions.value.filter((item) => labMappedClassIds.value.has(item.id)),
)
const classOptionsForLab = computed(() =>
  labOptionsReady.value
    ? classOptions.value.filter((item) => !labMappedClassIds.value.has(item.id))
    : [],
)
const activeClassOptions = computed(() =>
  classOptions.value.filter((schoolClass) => schoolClass.is_active),
)
const canManageStudentRecords = computed(
  () =>
    canManage.value &&
    classOptionsLoadState.value === 'loaded' &&
    activeClassOptions.value.length > 0,
)
const studentClassOptions = computed(() => {
  const byId = new Map<string, { id: string; code: string; name: string; academic_year: string }>()
  for (const schoolClass of activeClassOptions.value) byId.set(schoolClass.id, schoolClass)
  for (const studentClass of editingStudentClasses.value) {
    if (!byId.has(studentClass.id)) byId.set(studentClass.id, studentClass)
  }
  return [...byId.values()].sort(
    (left, right) =>
      right.academic_year.localeCompare(left.academic_year) || left.code.localeCompare(right.code),
  )
})
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const activeFilterCount = computed(() => (classFilter.value ? 1 : 0) + (statusFilter.value ? 1 : 0))
const canResetList = computed(() =>
  Boolean(searchText.value.trim() || search.value || activeFilterCount.value),
)

function formatError(error: unknown): string {
  if (error instanceof ApiError) {
    const details = error.details?.map((item) => `${item.field}: ${item.message}`)
    return details?.length ? details.join(' · ') : error.message
  }
  return 'Permintaan tidak dapat diproses. Coba lagi.'
}

function syncTabFromRoute(): void {
  const name = String(route.name ?? '')
  if (name === 'master-data-class-detail' || name === 'master-data-classes') tab.value = 'classes'
  else if (name === 'master-data-laboratory-detail' || name === 'master-data-laboratories')
    tab.value = 'laboratories'
  else tab.value = 'students'
}

async function loadRows(): Promise<void> {
  const version = ++rowsLoadVersion
  isLoading.value = true
  errorMessage.value = null
  try {
    const query = {
      limit: pageSize,
      offset: (page.value - 1) * pageSize,
      search: search.value || undefined,
      is_active: statusFilter.value ? statusFilter.value === 'active' : undefined,
      class_id: tab.value === 'students' && classFilter.value ? classFilter.value : undefined,
    }
    const result =
      tab.value === 'students'
        ? await listStudents(query)
        : tab.value === 'classes'
          ? await listClasses(query)
          : await listLaboratories(query)
    if (version !== rowsLoadVersion) return
    const lastPage = Math.max(1, Math.ceil(result.pagination.total / pageSize))
    if (page.value > lastPage) {
      page.value = lastPage
      await loadRows()
      return
    }
    rows.value = result.items as (Student | SchoolClass | Laboratory)[]
    total.value = result.pagination.total
  } catch (error) {
    if (version === rowsLoadVersion) errorMessage.value = formatError(error)
  } finally {
    if (version === rowsLoadVersion) isLoading.value = false
  }
}

const OPTIONS_PAGE_SIZE = 100

async function readOptions<T extends { id: string }>(
  readPage: (offset: number) => Promise<{
    items: T[]
    pagination: { total: number; offset: number }
  }>,
  isCurrent: () => boolean,
): Promise<T[] | null> {
  const options = new Map<string, T>()
  let offset = 0
  let expectedTotal: number | undefined
  while (isCurrent()) {
    const page = await readPage(offset)
    if (!isCurrent()) return null
    expectedTotal ??= page.pagination.total
    if (
      page.pagination.offset !== offset ||
      !Number.isSafeInteger(expectedTotal) ||
      page.pagination.total !== expectedTotal ||
      expectedTotal < offset + page.items.length
    ) {
      throw new Error('Daftar pilihan berubah saat dimuat.')
    }
    for (const item of page.items) {
      if (options.has(item.id)) throw new Error('Daftar pilihan berulang.')
      options.set(item.id, item)
    }
    offset += page.items.length
    if (offset === expectedTotal) return [...options.values()]
    if (!page.items.length) throw new Error('Daftar pilihan belum lengkap.')
  }
  return null
}

async function loadClassOptions(): Promise<void> {
  const version = ++classOptionsVersion
  const isCurrent = () => version === classOptionsVersion
  classOptionsLoadState.value = 'loading'
  try {
    const options = await readOptions(
      (offset) => listClasses({ limit: OPTIONS_PAGE_SIZE, offset }),
      isCurrent,
    )
    if (!options || !isCurrent()) return
    classOptions.value = options
    if (classFilter.value && !options.some((option) => option.id === classFilter.value)) {
      classFilter.value = ''
      if (tab.value === 'students') {
        page.value = 1
        void loadRows()
      }
    }
    classOptionsLoadState.value = 'loaded'
  } catch {
    // Keep the last complete list for display but disable use until refreshed.
    if (isCurrent()) classOptionsLoadState.value = 'error'
  }
}

async function refreshAll(): Promise<void> {
  page.value = 1
  const detailId = route.params.id
  const detail =
    route.name === 'master-data-class-detail' && typeof detailId === 'string'
      ? openClassDetail(detailId)
      : route.name === 'master-data-laboratory-detail' && typeof detailId === 'string'
        ? openLabDetail(detailId)
        : Promise.resolve()
  await Promise.all([loadRows(), loadClassOptions(), detail])
}

function resetDetailForNavigation(): void {
  detailScope += 1
  detailVersion += 1
  studentOptionsVersion += 1
  labMappingVersion += 1
  classDetail.value = null
  labDetail.value = null
  labDetailReadError.value = null
  resetLabPanels()
  detailStudents.value = []
  studentToEnroll.value = ''
  selectedLabClassId.value = ''
  labMappedClassIds.value = new Set()
  labMappingMessage.value = null
  labMappingError.value = null
  isDetailLoading.value = false
}

function clearListFilters(): void {
  searchText.value = ''
  search.value = ''
  classFilter.value = ''
  statusFilter.value = ''
  page.value = 1
}

function setTab(next: string): void {
  const nextTab = next as MasterTab
  if (nextTab === tab.value && !route.params.id) return
  void router.push(tabPaths[nextTab])
}

function createDefaults(): Record<string, string | number | boolean> {
  if (tab.value === 'students')
    return { student_number: '', full_name: '', is_active: true, class_id: '' }
  if (tab.value === 'classes') {
    return {
      code: '',
      name: '',
      grade: 10,
      academic_year: `${new Date().getFullYear()}-${new Date().getFullYear() + 1}`,
      is_active: true,
    }
  }
  return { code: '', name: '', location: '', is_active: true }
}

function openCreate(): void {
  if (tab.value === 'students' && !canManageStudentRecords.value) return
  editingId.value = null
  editingStudentClasses.value = []
  editingStudentPrimaryClassId.value = null
  form.value = createDefaults()
  formError.value = null
  isFormOpen.value = true
}

function openEditStudent(row: Student): void {
  if (!canManageStudentRecords.value) return
  editingId.value = row.id
  editingStudentClasses.value = [...(row.classes ?? [])]
  editingStudentPrimaryClassId.value = row.classes?.[0]?.id ?? null
  form.value = {
    student_number: row.student_number,
    full_name: row.full_name,
    is_active: row.is_active,
    class_id: editingStudentPrimaryClassId.value ?? '',
  }
  formError.value = null
  isFormOpen.value = true
}

function studentMembershipWrite(selectedClass: SchoolClass): 'move' | 'enroll' | null {
  if (selectedClass.id === editingStudentPrimaryClassId.value) return null
  if (
    editingStudentClasses.value.some(
      (studentClass) =>
        studentClass.academic_year === selectedClass.academic_year &&
        studentClass.id !== selectedClass.id,
    )
  )
    return 'move'
  return editingStudentClasses.value.some((studentClass) => studentClass.id === selectedClass.id)
    ? null
    : 'enroll'
}

async function saveStudentClass(studentId: string, selectedClassId: string): Promise<void> {
  const previousClassId = editingStudentPrimaryClassId.value
  if (selectedClassId === (previousClassId ?? '')) return

  const selectedClass = classOptions.value.find(
    (studentClass) => studentClass.id === selectedClassId,
  )
  const previousClass = editingStudentClasses.value.find(
    (studentClass) => studentClass.id === previousClassId,
  )
  const membershipWrite = selectedClass ? studentMembershipWrite(selectedClass) : null

  if (selectedClass) {
    if (membershipWrite === 'move') {
      await moveStudentToClass(selectedClassId, studentId)
      editingStudentClasses.value = editingStudentClasses.value.filter(
        (studentClass) => studentClass.academic_year !== selectedClass.academic_year,
      )
    } else if (membershipWrite === 'enroll') {
      await enrollStudent(selectedClassId, studentId)
    }

    if (membershipWrite) {
      editingStudentClasses.value = [
        ...editingStudentClasses.value,
        {
          id: selectedClass.id,
          code: selectedClass.code,
          name: selectedClass.name,
          academic_year: selectedClass.academic_year,
        },
      ].sort(
        (left, right) =>
          right.academic_year.localeCompare(left.academic_year) ||
          left.code.localeCompare(right.code),
      )
    }
  }

  const changesAcademicYear =
    selectedClass && previousClass && selectedClass.academic_year !== previousClass.academic_year
  if (previousClassId && membershipWrite !== 'move' && !changesAcademicYear) {
    await removeStudentFromClass(previousClassId, studentId)
    editingStudentClasses.value = editingStudentClasses.value.filter(
      (studentClass) => studentClass.id !== previousClassId,
    )
  }
  editingStudentPrimaryClassId.value = selectedClassId || null
}

function requestDeleteStudent(item: Student): void {
  if (!canManage.value) return
  pendingDelete.value = { kind: 'student', item }
  deleteError.value = null
}

function requestDeleteClass(item: SchoolClass): void {
  if (!canManage.value) return
  pendingDelete.value = { kind: 'class', item }
  deleteError.value = null
}

async function confirmDelete(): Promise<void> {
  const target = pendingDelete.value
  if (!target || isDeleting.value) return
  isDeleting.value = true
  deleteError.value = null
  try {
    const result =
      target.kind === 'student'
        ? await deleteStudent(target.item.id)
        : await deleteClass(target.item.id)
    successMessage.value = result.message
    pendingDelete.value = null
    if (target.kind === 'student') {
      if (studentDetail.value?.id === target.item.id) closeStudentDrawer()
      await loadRows()
    } else {
      classDetail.value = null
      if (route.name === 'master-data-class-detail') {
        await router.replace(tabPaths.classes)
      } else {
        await loadRows()
      }
    }
  } catch (error) {
    deleteError.value = formatError(error)
  } finally {
    isDeleting.value = false
  }
}

function openEditRow(row: SchoolClass | Laboratory): void {
  editingId.value = row.id
  form.value = { ...row } as Record<string, string | number | boolean>
  formError.value = null
  isFormOpen.value = true
}

async function submitForm(): Promise<void> {
  formError.value = null
  try {
    if (tab.value === 'students') {
      if (!canManageStudentRecords.value) {
        formError.value =
          'Buat kelas aktif terlebih dahulu sebelum menambah atau mengubah data siswa.'
        return
      }
      const payload = {
        student_number: String(form.value.student_number ?? '').trim(),
        full_name: String(form.value.full_name ?? '').trim(),
      }
      const classId = String(form.value.class_id ?? '')
      let studentId = editingId.value
      if (editingId.value) {
        const selectedClass = classOptions.value.find((item) => item.id === classId)
        if (!form.value.is_active && selectedClass && studentMembershipWrite(selectedClass)) {
          formError.value =
            'Siswa nonaktif tidak dapat ditambahkan atau dipindahkan ke kelas. Pertahankan status Aktif untuk menetapkan kelas baru.'
          return
        }
        await updateStudent(editingId.value, {
          ...payload,
          is_active: Boolean(form.value.is_active),
        })
      } else {
        const created = await createStudent(payload)
        studentId = created.id
        // Preserve the created record if assigning its selected class fails;
        // retrying the open form must update this student, not create a duplicate.
        editingId.value = created.id
        editingStudentClasses.value = [...(created.classes ?? [])]
        editingStudentPrimaryClassId.value = created.classes?.[0]?.id ?? null
      }
      if (studentId) await saveStudentClass(studentId, classId)
    } else if (tab.value === 'classes') {
      const payload = {
        code: String(form.value.code ?? '').trim(),
        name: String(form.value.name ?? '').trim(),
        grade: Number(form.value.grade),
        academic_year: String(form.value.academic_year ?? '').trim(),
      }
      if (editingId.value) {
        await updateClass(editingId.value, { ...payload, is_active: Boolean(form.value.is_active) })
      } else {
        await createClass(payload)
      }
    } else {
      const payload = {
        code: String(form.value.code ?? '').trim(),
        name: String(form.value.name ?? '').trim(),
        location: String(form.value.location ?? '').trim() || null,
      }
      if (editingId.value) {
        const updated = await updateLaboratory(editingId.value, {
          ...payload,
          is_active: Boolean(form.value.is_active),
        })
        if (labDetail.value?.id === updated.id) labDetail.value = updated
      } else {
        await createLaboratory(payload)
      }
    }
    isFormOpen.value = false
    successMessage.value = 'Data berhasil disimpan.'
    await loadRows()
    if (classDetail.value) await openClassDetail(classDetail.value.id)
  } catch (error) {
    formError.value = formatError(error)
  }
}

function clearImportPreview(): void {
  importRequestVersion += 1
  validatedImportFile = null
  importPreview.value = null
  importError.value = null
  isImportLoading.value = false
}

function openImport(): void {
  if (!canManageStudentRecords.value || isImportCommitting.value || importCheckNotice.value) return
  clearImportPreview()
  importFile.value = null
  importOutcomeUnknown.value = false
  successMessage.value = null
  isImportOpen.value = true
}

function closeImport(): void {
  if (isImportCommitting.value) return
  isImportOpen.value = false
  importFile.value = null
  importOutcomeUnknown.value = false
  clearImportPreview()
}

async function viewStudentsAfterUncertainImport(): Promise<void> {
  if (!importOutcomeUnknown.value || isImportCommitting.value) return
  closeImport()
  if (tab.value !== 'students' || route.name !== 'master-data-students') {
    await router.push(tabPaths.students)
  } else {
    clearListFilters()
    await loadRows()
  }
}

function reportUncertainImport(): void {
  clearImportPreview()
  importFile.value = null
  importOutcomeUnknown.value = true
  importCheckNotice.value = true
}

onBeforeUnmount(() => {
  classOptionsVersion += 1
  rowsLoadVersion += 1
  resetDetailForNavigation()
  isImportOpen.value = false
  importFile.value = null
  clearImportPreview()
})

function handleImportFileChange(event: Event): void {
  if (isImportCommitting.value || importOutcomeUnknown.value) return
  const input = event.target
  clearImportPreview()
  importFile.value = input instanceof HTMLInputElement ? (input.files?.[0] ?? null) : null
}

async function downloadTemplate(): Promise<void> {
  if (isDownloadingTemplate.value) return
  isDownloadingTemplate.value = true
  importError.value = null
  try {
    const { blob, filename } = await downloadStudentImportTemplate()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (error) {
    importError.value = formatError(error)
  } finally {
    isDownloadingTemplate.value = false
  }
}

async function previewImport(event: MouseEvent): Promise<void> {
  const trigger = event.currentTarget
  if (
    !isImportOpen.value ||
    isImportLoading.value ||
    isImportCommitting.value ||
    importOutcomeUnknown.value
  )
    return
  if (!canManageStudentRecords.value) {
    importError.value = 'Buat kelas aktif terlebih dahulu sebelum mengimpor data siswa.'
    return
  }
  const file = importFile.value
  if (!file) {
    importError.value = 'Pilih file CSV atau XLSX terlebih dahulu.'
    return
  }
  clearImportPreview()
  const version = importRequestVersion
  const isCurrent = () =>
    version === importRequestVersion && isImportOpen.value && importFile.value === file
  isImportLoading.value = true
  try {
    const preview = await previewStudentImport(file, importMapping.value)
    if (!isCurrent()) return
    const keepKeyboardContext = document.activeElement === trigger
    validatedImportFile = file
    importPreview.value = preview
    importPreviewPage.value = 1
    await nextTick()
    if (
      keepKeyboardContext &&
      isCurrent() &&
      (document.activeElement === trigger || document.activeElement === document.body)
    ) {
      importPreviewSummary.value?.focus()
    }
  } catch (error) {
    if (isCurrent()) importError.value = formatError(error)
  } finally {
    if (isCurrent()) isImportLoading.value = false
  }
}

async function commitImport(): Promise<void> {
  if (
    !isImportOpen.value ||
    isImportLoading.value ||
    isImportCommitting.value ||
    importOutcomeUnknown.value
  )
    return
  if (!canManageStudentRecords.value) {
    importError.value = 'Buat kelas aktif terlebih dahulu sebelum mengimpor data siswa.'
    return
  }
  const file = importFile.value
  const preview = importPreview.value
  if (!file || validatedImportFile !== file || !preview?.can_commit) return
  const expectedCount = preview.total_rows
  if (!Number.isSafeInteger(expectedCount) || expectedCount < 1) return
  const version = importRequestVersion
  const isCurrent = () => version === importRequestVersion && isImportOpen.value
  isImportCommitting.value = true
  importError.value = null
  try {
    const result = await commitStudentImport(file, importMapping.value)
    if (!isCurrent()) return
    if (
      result?.imported_count !== expectedCount ||
      result.class_memberships_created !== expectedCount
    ) {
      reportUncertainImport()
      return
    }
    successMessage.value = `${expectedCount} siswa berhasil diimpor bersama relasi kelasnya.`
    isImportOpen.value = false
    importFile.value = null
    clearImportPreview()
    await loadRows()
  } catch (error) {
    if (!isCurrent()) return
    // A broken response can arrive after the transaction committed. Only an
    // explicit rejection from the API is safe to present as a failed write.
    if (
      !(error instanceof ApiError) ||
      error.status < 400 ||
      error.status === 408 ||
      error.status >= 500
    ) {
      reportUncertainImport()
      return
    }
    clearImportPreview()
    const details = formatError(error)
    importError.value =
      'Validasi ulang berkas sebelum mencoba lagi. ' +
      error.message +
      (details !== error.message ? ' ' + details : '')
  } finally {
    isImportCommitting.value = false
  }
}

async function openStudentDetail(row: Student): Promise<void> {
  studentDetail.value = null
  isStudentDrawerOpen.value = true
  try {
    studentDetail.value = await getStudent(row.id)
  } catch (error) {
    errorMessage.value = formatError(error)
  }
}

function onClassDetailRoute(classId: string): boolean {
  return route.name === 'master-data-class-detail' && route.params.id === classId
}

function onLabDetailRoute(labId: string): boolean {
  return route.name === 'master-data-laboratory-detail' && route.params.id === labId
}

async function loadStudentOptions(classId: string): Promise<void> {
  const version = ++studentOptionsVersion
  const isCurrent = () =>
    version === studentOptionsVersion &&
    onClassDetailRoute(classId) &&
    classDetail.value?.id === classId
  studentOptionsLoadState.value = 'loading'
  studentToEnroll.value = ''
  detailStudents.value = []
  try {
    const options = await readOptions(
      (offset) => listStudents({ limit: OPTIONS_PAGE_SIZE, offset, is_active: true }),
      isCurrent,
    )
    if (!options || !isCurrent() || !classDetail.value) return
    const enrolled = new Set(classDetail.value.students.map((student) => student.id))
    detailStudents.value = options.filter((student) => !enrolled.has(student.id))
    studentOptionsLoadState.value = 'loaded'
  } catch {
    if (isCurrent()) studentOptionsLoadState.value = 'error'
  }
}

async function openClassDetail(classId: string): Promise<void> {
  if (!onClassDetailRoute(classId)) return
  const version = ++detailVersion
  const isCurrent = () => version === detailVersion && onClassDetailRoute(classId)
  studentOptionsVersion += 1
  studentOptionsLoadState.value = 'loading'
  detailStudents.value = []
  studentToEnroll.value = ''
  isDetailLoading.value = true
  errorMessage.value = null
  try {
    const [details, teachers] = await Promise.all([
      getClass(classId),
      listClassTeachers(classId).catch(() => ({ items: [] as typeof classTeachers.value })),
    ])
    if (!isCurrent()) return
    classDetail.value = details
    classTeachers.value = teachers.items
    if (canManage.value) await loadStudentOptions(classId)
  } catch (error) {
    if (isCurrent()) errorMessage.value = formatError(error)
  } finally {
    if (isCurrent()) isDetailLoading.value = false
  }
}

function resetLabPanels(): void {
  labPanelReads.devices?.abort()
  labPanelReads.staff?.abort()
  delete labPanelReads.devices
  delete labPanelReads.staff
  labPanelState.value = { devices: 'loading', staff: 'loading' }
  labDevices.value = []
  labStaff.value = []
}

async function loadLabPanel(labId: string, panel: LabPanel): Promise<void> {
  if (!onLabDetailRoute(labId) || labPanelReads[panel]) return
  const controller = new AbortController()
  labPanelReads[panel] = controller
  const isCurrent = () =>
    !controller.signal.aborted && labPanelReads[panel] === controller && onLabDetailRoute(labId)
  labPanelState.value[panel] = 'loading'
  try {
    if (panel === 'staff') {
      const result = await listLabLaborants(labId, controller.signal)
      if (!isCurrent()) return
      labStaff.value = result.items
    } else {
      const devices = await readOptions(async (offset) => {
        const result = await listDevices(
          {
            limit: OPTIONS_PAGE_SIZE,
            offset,
            laboratory_id: labId,
          },
          controller.signal,
        )
        // This detail is for one lab. Do not substitute devices from another lab.
        if (result.items.some((device) => device.laboratory_id !== labId)) {
          throw new Error('Daftar perangkat tidak sesuai dengan laboratorium.')
        }
        return {
          items: result.items.map((device) => ({ id: device.device_id, device })),
          pagination: result.pagination,
        }
      }, isCurrent)
      if (!isCurrent() || devices === null) return
      labDevices.value = devices.map(({ device }) => device)
    }
    labPanelState.value[panel] = 'loaded'
  } catch {
    if (isCurrent()) labPanelState.value[panel] = 'error'
  } finally {
    if (labPanelReads[panel] === controller) delete labPanelReads[panel]
  }
}

async function openLabDetail(labId: string): Promise<void> {
  if (!onLabDetailRoute(labId)) return
  const version = ++detailVersion
  const isCurrent = () => version === detailVersion && onLabDetailRoute(labId)
  isDetailLoading.value = true
  labDetail.value = null
  labDetailReadError.value = null
  resetLabPanels()
  try {
    const lab = await getLaboratory(labId)
    if (!isCurrent()) return
    labDetail.value = lab
    void loadLabPanel(labId, 'devices')
    void loadLabPanel(labId, 'staff')
    void refreshLabClassMapping(labId)
  } catch (error) {
    if (isCurrent()) labDetailReadError.value = formatError(error)
  } finally {
    if (isCurrent()) isDetailLoading.value = false
  }
}

function retryLabDetail(): void {
  const labId = route.params.id
  if (typeof labId === 'string' && labDetailReadError.value && !isDetailLoading.value) {
    void openLabDetail(labId)
  }
}

async function refreshLabClassMapping(labId: string): Promise<void> {
  if (!onLabDetailRoute(labId)) return
  const version = ++labMappingVersion
  const isCurrent = () => version === labMappingVersion && onLabDetailRoute(labId)
  labMappingLoadState.value = 'loading'
  try {
    const mapping = await listClassLaboratories()
    if (!isCurrent()) return
    labMappedClassIds.value = new Set(
      mapping.items.filter((item) => item.laboratory_id === labId).map((item) => item.class_id),
    )
    labMappingLoadState.value = 'loaded'
  } catch {
    if (isCurrent()) labMappingLoadState.value = 'error'
  }
}

async function retryLabClassOptions(labId: string): Promise<void> {
  await Promise.all([
    classOptionsLoadState.value === 'error' ? loadClassOptions() : Promise.resolve(),
    labMappingLoadState.value === 'error' ? refreshLabClassMapping(labId) : Promise.resolve(),
  ])
}

async function addLabClassMapping(): Promise<void> {
  const labId = labDetail.value?.id
  const classId = selectedLabClassId.value
  if (!labId || !classId || !onLabDetailRoute(labId) || !labOptionsReady.value) return
  if (!classOptionsForLab.value.some((option) => option.id === classId)) return
  const scope = detailScope
  const isCurrent = () => scope === detailScope && onLabDetailRoute(labId)
  labMappingError.value = null
  labMappingMessage.value = null
  try {
    await addClassLaboratory(classId, labId)
    if (!isCurrent()) return
    if (selectedLabClassId.value === classId) selectedLabClassId.value = ''
    labMappingMessage.value = 'Relasi kelas-lab diperbarui.'
    await refreshLabClassMapping(labId)
  } catch (error) {
    if (isCurrent()) labMappingError.value = formatError(error)
  }
}

async function removeLabClassMapping(classId: string): Promise<void> {
  const labId = labDetail.value?.id
  if (!labId || !onLabDetailRoute(labId) || !labOptionsReady.value) return
  const scope = detailScope
  const isCurrent = () => scope === detailScope && onLabDetailRoute(labId)
  labMappingError.value = null
  labMappingMessage.value = null
  try {
    await removeClassLaboratory(classId, labId)
    if (!isCurrent()) return
    labMappingMessage.value = 'Relasi kelas-lab diperbarui.'
    await refreshLabClassMapping(labId)
  } catch (error) {
    if (isCurrent()) labMappingError.value = formatError(error)
  }
}

async function enrollSelectedStudent(): Promise<void> {
  const studentId = studentToEnroll.value
  const classId = classDetail.value?.id
  if (
    !classId ||
    !studentId ||
    !onClassDetailRoute(classId) ||
    studentOptionsLoadState.value !== 'loaded'
  )
    return
  if (!detailStudents.value.some((option) => option.id === studentId)) return
  const scope = detailScope
  const isCurrent = () => scope === detailScope && onClassDetailRoute(classId)
  try {
    await enrollStudent(classId, studentId)
    if (!isCurrent()) return
    await openClassDetail(classId)
    if (isCurrent()) await loadRows()
  } catch (error) {
    if (isCurrent()) errorMessage.value = formatError(error)
  }
}

async function removeStudent(studentId: string): Promise<void> {
  const classId = classDetail.value?.id
  if (!classId || !onClassDetailRoute(classId)) return
  const scope = detailScope
  const isCurrent = () => scope === detailScope && onClassDetailRoute(classId)
  try {
    await removeStudentFromClass(classId, studentId)
    if (isCurrent()) await openClassDetail(classId)
  } catch (error) {
    if (isCurrent()) errorMessage.value = formatError(error)
  }
}

function submitSearch(): void {
  page.value = 1
  search.value = searchText.value.trim()
  void loadRows()
}

function onClassFilterChange(value: string): void {
  classFilter.value = value
  submitSearch()
}

function onStatusFilterChange(value: string): void {
  statusFilter.value = value
  submitSearch()
}

function resetFilters(): void {
  clearListFilters()
  void loadRows()
}

function goToPage(nextPage: number): void {
  if (nextPage < 1 || nextPage > totalPages.value || nextPage === page.value) return
  page.value = nextPage
  void loadRows()
}

watch(
  () => route.fullPath,
  () => {
    resetDetailForNavigation()
    const previousTab = tab.value
    syncTabFromRoute()
    if (previousTab !== tab.value) {
      clearListFilters()
      // The same component is reused by tab clicks, sidebar links and back/forward.
      // Never render rows from the previous table or reuse its filters.
      rows.value = []
      total.value = 0
    }
    void refreshAll()
  },
)

onMounted(() => {
  syncTabFromRoute()
  void refreshAll()
})

function selectClass(classId: string): void {
  void router.push(`/app/master-data/classes/${classId}`)
}

function selectLab(labId: string): void {
  void router.push(`/app/master-data/laboratories/${labId}`)
}

function backToList(): void {
  classDetail.value = null
  labDetail.value = null
  void router.push(tabPaths[tab.value])
}

function closeStudentDrawer(): void {
  isStudentDrawerOpen.value = false
  studentDetail.value = null
}

function classNamesOf(student: Student): string {
  return student.classes?.map((c) => c.code).join(', ') || '-'
}

function labStatusTone(lab: Laboratory): 'present' | 'neutral' {
  return lab.is_active ? 'present' : 'neutral'
}
</script>

<template>
  <div class="st-page">
    <UiTabs :tabs="tabs" :model-value="tab" @update:model-value="setTab" />

    <p v-if="successMessage" class="st-alert st-alert--success" role="status">
      {{ successMessage }}
    </p>
    <p v-if="errorMessage" class="st-alert st-alert--error" role="alert">{{ errorMessage }}</p>

    <!-- ============ TAB SISWA (B02-01) ============ -->
    <section v-if="tab === 'students' && !classDetail && !labDetail">
      <UiPageHeader
        title="Siswa"
        description="Kelola data induk siswa, penetapan kelas, dan status keaktifan akademik"
      >
        <template #actions>
          <UiButton
            v-if="canManage"
            variant="secondary"
            :disabled="!canManageStudentRecords || importCheckNotice"
            :title="!canManageStudentRecords ? 'Buat kelas aktif terlebih dahulu.' : undefined"
            data-testid="import-students-button"
            @click="openImport"
          >
            Impor Siswa
          </UiButton>
          <UiButton
            v-if="canManage"
            variant="primary"
            :disabled="!canManageStudentRecords"
            :title="!canManageStudentRecords ? 'Buat kelas aktif terlebih dahulu.' : undefined"
            data-testid="add-student-button"
            @click="openCreate"
          >
            + Tambah Siswa
          </UiButton>
        </template>
      </UiPageHeader>

      <div
        v-if="importCheckNotice && !isImportOpen"
        class="st-alert st-alert--warning"
        data-testid="import-check-notice"
      >
        <p role="status">
          Status impor sebelumnya belum dapat dipastikan. Cari nomor siswa (NIS) dan periksa relasi
          kelas pada daftar ini sebelum memulai impor baru.
        </p>
        <UiButton variant="secondary" type="button" @click="importCheckNotice = false">
          Saya sudah memeriksa
        </UiButton>
      </div>

      <p
        v-if="canManage && classOptionsLoadState === 'loaded' && !activeClassOptions.length"
        class="st-alert st-alert--warning"
        role="status"
        data-testid="no-active-classes"
      >
        Belum ada kelas aktif. Tambahkan kelas terlebih dahulu sebelum menambah, mengubah, atau
        mengimpor data siswa.
        <RouterLink
          class="st-btnlink"
          to="/app/master-data/classes"
          data-testid="create-class-link"
        >
          Buka Data Master → Kelas
        </RouterLink>
      </p>
      <p
        v-else-if="canManage && classOptionsLoadState === 'error'"
        class="st-alert st-alert--error"
        role="alert"
      >
        Daftar kelas belum dapat dimuat, sehingga tambah, edit, dan impor siswa dinonaktifkan.
        <button type="button" class="st-link" @click="loadClassOptions">Coba lagi</button>
      </p>

      <form class="st-toolbar st-data-toolbar" role="search" @submit.prevent="submitSearch">
        <UiSearchInput
          v-model="searchText"
          placeholder="Cari nomor siswa atau nama…"
          aria-label="Cari siswa"
        />
        <UiSelect
          :model-value="classFilter"
          aria-label="Filter kelas"
          :disabled="classOptionsLoadState !== 'loaded'"
          @update:model-value="onClassFilterChange"
        >
          <option value="">Semua Kelas</option>
          <option v-for="cls in classOptions" :key="cls.id" :value="cls.id">
            {{ cls.code }} - {{ cls.name }}
          </option>
        </UiSelect>
        <UiSelect
          :model-value="statusFilter"
          aria-label="Filter status"
          @update:model-value="onStatusFilterChange"
        >
          <option value="">Semua Status</option>
          <option value="active">Aktif</option>
          <option value="inactive">Nonaktif</option>
        </UiSelect>
        <UiButton variant="secondary" type="submit">Cari</UiButton>
        <span class="st-toolbar__spacer" />
        <span v-if="activeFilterCount > 0" class="st-chip"
          >Filter Aktif: {{ activeFilterCount }} Kategori</span
        >
        <UiButton v-if="canResetList" variant="text" size="sm" @click="resetFilters"
          >Reset</UiButton
        >
      </form>

      <div class="st-card">
        <UiDataTable
          caption="Daftar siswa"
          :busy="isLoading"
          :mobile-scroll-hint="
            !isLoading && rows.length
              ? 'Geser tabel ke samping untuk melihat semua kolom dan tindakan.'
              : undefined
          "
        >
          <thead>
            <tr>
              <th scope="col">Nomor Siswa</th>
              <th scope="col">Nama Siswa</th>
              <th scope="col">Kelas</th>
              <th scope="col">Status</th>
              <th scope="col" class="st-table__actions">Aksi</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="isLoading">
              <td colspan="5" class="st-table__empty">
                <UiEmptyState title="Memuat data siswa…" />
              </td>
            </tr>
            <tr v-for="row in rows as Student[]" v-else :key="row.id">
              <td class="st-table__mono">{{ row.student_number }}</td>
              <td>
                <span class="st-identity">
                  <UiAvatar :name="row.full_name" />
                  <span>{{ row.full_name }}</span>
                </span>
              </td>
              <td>{{ classNamesOf(row) }}</td>
              <td>
                <UiBadge :tone="row.is_active ? 'present' : 'neutral'">{{
                  row.is_active ? 'Aktif' : 'Nonaktif'
                }}</UiBadge>
              </td>
              <td class="st-table__actions">
                <UiRowAction title="Lihat detail siswa" icon="view" @click="openStudentDetail(row)">
                  Detail
                </UiRowAction>
                <UiRowAction
                  v-if="canManage"
                  :disabled="!canManageStudentRecords"
                  :title="
                    !canManageStudentRecords ? 'Buat kelas aktif terlebih dahulu.' : 'Edit siswa'
                  "
                  :data-testid="`edit-student-${row.id}`"
                  icon="edit"
                  @click="openEditStudent(row)"
                >
                  Edit
                </UiRowAction>
                <UiRowAction
                  v-if="canManage"
                  :data-testid="`delete-student-${row.id}`"
                  title="Hapus data siswa"
                  icon="delete"
                  danger
                  @click="requestDeleteStudent(row)"
                >
                  Hapus
                </UiRowAction>
              </td>
            </tr>
            <tr v-if="!isLoading && rows.length === 0">
              <td colspan="5" class="st-table__empty">
                <UiEmptyState
                  :title="
                    search || activeFilterCount ? 'Tidak ada siswa yang cocok' : 'Belum ada siswa'
                  "
                  :description="
                    search || activeFilterCount ? 'Ubah kata kunci atau klik Reset.' : undefined
                  "
                />
              </td>
            </tr>
          </tbody>
        </UiDataTable>
        <UiPagination
          :page="page"
          :total-pages="totalPages"
          :page-size="pageSize"
          :disabled="isLoading"
          :total="total"
          label="siswa"
          @update:page="goToPage"
        />
      </div>
    </section>

    <!-- ============ TAB KELAS (B02-04) ============ -->
    <section v-if="tab === 'classes' && !classDetail">
      <UiPageHeader
        title="Kelas"
        description="Struktur rombongan belajar, penugasan guru pengampu, dan periode tahun ajaran aktif"
      >
        <template #actions>
          <UiButton v-if="canManage" variant="primary" @click="openCreate">+ Tambah Kelas</UiButton>
        </template>
      </UiPageHeader>

      <form class="st-toolbar st-data-toolbar" role="search" @submit.prevent="submitSearch">
        <UiSearchInput
          v-model="searchText"
          placeholder="Cari nama kelas…"
          aria-label="Cari kelas"
        />
        <UiButton variant="secondary" type="submit">Cari</UiButton>
        <span class="st-toolbar__spacer" />
        <UiButton v-if="canResetList" variant="text" size="sm" @click="resetFilters"
          >Reset</UiButton
        >
      </form>

      <div class="st-card">
        <UiDataTable caption="Daftar kelas" :busy="isLoading">
          <thead>
            <tr>
              <th scope="col">Nama Kelas</th>
              <th scope="col">Tingkat</th>
              <th scope="col">Tahun Ajaran</th>
              <th scope="col">Status</th>
              <th scope="col" class="st-table__actions">Aksi</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="isLoading">
              <td colspan="5" class="st-table__muted">Memuat data kelas…</td>
            </tr>
            <tr v-for="row in rows as SchoolClass[]" v-else :key="row.id">
              <td>
                <span class="st-identity">
                  <UiAvatar :name="row.name" />
                  <span
                    ><strong>{{ row.code }}</strong
                    ><br /><span class="st-table__muted">{{ row.name }}</span></span
                  >
                </span>
              </td>
              <td>Kelas {{ row.grade }}</td>
              <td>{{ row.academic_year }}</td>
              <td>
                <UiBadge :tone="row.is_active ? 'present' : 'neutral'">{{
                  row.is_active ? 'Aktif' : 'Nonaktif'
                }}</UiBadge>
              </td>
              <td class="st-table__actions">
                <UiRowAction title="Lihat detail kelas" icon="view" @click="selectClass(row.id)">
                  Detail Kelas →
                </UiRowAction>
                <UiRowAction
                  v-if="canManage"
                  title="Edit kelas"
                  icon="edit"
                  @click="openEditRow(row)"
                >
                  Edit
                </UiRowAction>
                <UiRowAction
                  v-if="canManage"
                  :data-testid="`delete-class-${row.id}`"
                  title="Hapus kelas"
                  icon="delete"
                  danger
                  @click="requestDeleteClass(row)"
                >
                  Hapus
                </UiRowAction>
              </td>
            </tr>
            <tr v-if="!isLoading && rows.length === 0">
              <td colspan="5" class="st-table__empty">
                <UiEmptyState
                  :title="search ? 'Tidak ada kelas yang cocok' : 'Belum ada kelas'"
                  :description="
                    search
                      ? 'Ubah kata kunci atau klik Reset.'
                      : 'Tambahkan kelas untuk tahun ajaran yang sesuai.'
                  "
                />
              </td>
            </tr>
          </tbody>
        </UiDataTable>
        <UiPagination
          :page="page"
          :total-pages="totalPages"
          :page-size="pageSize"
          :disabled="isLoading"
          :total="total"
          label="kelas"
          @update:page="goToPage"
        />
      </div>
    </section>

    <!-- ============ DETAIL KELAS (B02-05) ============ -->
    <section v-if="classDetail">
      <UiButton variant="text" size="sm" @click="backToList">← Kembali ke daftar kelas</UiButton>
      <UiPageHeader
        :title="classDetail.code"
        :description="`${classDetail.name} · Tahun ajaran ${classDetail.academic_year}`"
      >
        <template #actions>
          <UiButton v-if="canManage" variant="primary" @click="openEditRow(classDetail)"
            >Ubah Kelas</UiButton
          >
          <UiButton v-if="canManage" variant="danger-soft" @click="requestDeleteClass(classDetail)">
            Hapus Kelas
          </UiButton>
        </template>
      </UiPageHeader>

      <div class="st-grid3">
        <UiCard title="Tingkat">
          <p class="st-kpi">Kelas {{ classDetail.grade }}</p>
          <p class="st-table__muted">
            {{ classDetail.is_active ? 'Kelas Aktif' : 'Kelas Nonaktif' }}
          </p>
        </UiCard>
        <UiCard title="Tahun ajaran">
          <p class="st-kpi">{{ classDetail.academic_year }}</p>
        </UiCard>
        <UiCard title="Jumlah siswa">
          <p class="st-kpi">{{ classDetail.students.length }} <small>siswa terdaftar</small></p>
          <p class="st-table__muted">
            {{ classDetail.students.filter((s) => s.is_active).length }} siswa aktif
          </p>
        </UiCard>
      </div>

      <div class="st-card">
        <UiTabs
          :tabs="[
            { id: 'members', label: `Anggota Siswa (${classDetail.students.length})` },
            { id: 'teachers', label: 'Guru Penugasan & Riwayat' },
          ]"
          :model-value="classTab"
          @update:model-value="classTab = $event as 'members' | 'teachers'"
        />
        <div v-if="classTab === 'members'">
          <div v-if="canManage && studentOptionsLoadState === 'error'">
            <p class="st-alert st-alert--error" role="alert">
              Pilihan siswa aktif belum dapat dimuat. Daftar anggota tetap tersedia di bawah.
            </p>
            <UiButton
              variant="secondary"
              data-testid="retry-master-student-options"
              @click="loadStudentOptions(classDetail.id)"
            >
              Coba lagi muat pilihan siswa
            </UiButton>
          </div>
          <form v-if="canManage" class="st-toolbar" @submit.prevent="enrollSelectedStudent">
            <UiSelect
              v-model="studentToEnroll"
              aria-label="Pilih siswa untuk ditambahkan"
              :disabled="studentOptionsLoadState !== 'loaded' || !detailStudents.length"
            >
              <option value="">
                {{
                  studentOptionsLoadState === 'loading'
                    ? 'Memuat pilihan siswa…'
                    : studentOptionsLoadState === 'loaded' && !detailStudents.length
                      ? 'Tidak ada siswa aktif untuk ditambahkan'
                      : 'Pilih siswa untuk ditambahkan…'
                }}
              </option>
              <option v-for="s in detailStudents" :key="s.id" :value="s.id">
                {{ s.student_number }} - {{ s.full_name }}
              </option>
            </UiSelect>
            <UiButton
              variant="secondary"
              type="submit"
              :disabled="studentOptionsLoadState !== 'loaded' || !studentToEnroll"
              >Tambah Anggota</UiButton
            >
          </form>
          <UiDataTable caption="Anggota kelas">
            <thead>
              <tr>
                <th scope="col">Nomor Siswa</th>
                <th scope="col">Nama Lengkap</th>
                <th scope="col">Status Keanggotaan</th>
                <th v-if="canManage" scope="col" class="st-table__actions">Aksi</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="member in classDetail.students" :key="member.id">
                <td class="st-table__mono">{{ member.student_number }}</td>
                <td>
                  <span class="st-identity">
                    <UiAvatar :name="member.full_name" />
                    <span>{{ member.full_name }}</span>
                  </span>
                </td>
                <td>
                  <UiBadge :tone="member.is_active ? 'present' : 'neutral'">{{
                    member.is_active ? 'Terdaftar Aktif' : 'Nonaktif'
                  }}</UiBadge>
                </td>
                <td v-if="canManage" class="st-table__actions">
                  <UiRowAction
                    title="Keluarkan siswa dari kelas"
                    icon="remove"
                    danger
                    @click="removeStudent(member.id)"
                  >
                    Keluarkan
                  </UiRowAction>
                </td>
              </tr>
            </tbody>
          </UiDataTable>
        </div>
        <div v-else>
          <ul class="st-list">
            <li v-for="teacher in classTeachers" :key="teacher.user_id" class="st-list__item">
              <div>
                <strong>{{ teacher.full_name ?? teacher.user_id }}</strong>
                <span v-if="teacher.is_substitute" class="st-chip">Pengganti</span>
                <br />
                <span class="st-table__muted"
                  >{{ teacher.starts_on ?? '-' }} s.d. {{ teacher.ends_on ?? '-' }}</span
                >
              </div>
            </li>
            <li v-if="classTeachers.length === 0" class="st-list__item st-table__muted">
              Belum ada guru yang ditugaskan ke kelas ini.
            </li>
          </ul>
        </div>
      </div>
    </section>

    <!-- ============ TAB LABORATORIUM (B02-06) ============ -->
    <section v-if="tab === 'laboratories' && !classDetail">
      <UiPageHeader
        title="Laboratorium"
        description="Manajemen laboratorium, pemetaan perangkat presensi, dan petugas laboran"
      >
        <template #actions>
          <UiButton v-if="canManage" variant="primary" @click="openCreate"
            >+ Tambah Laboratorium</UiButton
          >
        </template>
      </UiPageHeader>

      <div class="st-split">
        <div class="st-card">
          <h2 class="st-card__title">Daftar Laboratorium</h2>
          <p v-if="isLoading" class="st-table__muted">Memuat…</p>
          <ul class="st-list">
            <li v-for="row in rows as Laboratory[]" :key="row.id">
              <button
                type="button"
                class="st-list__item st-list__item--button"
                :class="{ 'st-list__item--active': labDetail?.id === row.id }"
                @click="selectLab(row.id)"
              >
                <span class="st-identity">
                  <UiAvatar :name="row.name" />
                  <span
                    ><strong>{{ row.name }}</strong
                    ><br /><span class="st-table__muted">{{ row.code }}</span></span
                  >
                </span>
                <UiBadge :tone="labStatusTone(row)">{{
                  row.is_active ? 'Siap Operasional' : 'Nonaktif'
                }}</UiBadge>
              </button>
            </li>
          </ul>
          <UiPagination
            :page="page"
            :total-pages="totalPages"
            :page-size="pageSize"
            :disabled="isLoading"
            :total="total"
            label="laboratorium"
            @update:page="goToPage"
          />
        </div>

        <div class="st-card">
          <div v-if="isDetailLoading">
            <p class="st-table__muted" role="status">Memuat detail laboratorium…</p>
          </div>
          <div v-else-if="labDetailReadError" class="st-alert st-alert--error">
            <p role="alert" data-testid="lab-detail-read-error">
              Detail laboratorium belum dapat dimuat. {{ labDetailReadError }}
            </p>
            <UiButton
              variant="secondary"
              type="button"
              data-testid="retry-lab-detail"
              @click="retryLabDetail"
            >
              Muat ulang detail laboratorium
            </UiButton>
          </div>
          <div v-else-if="labDetail">
            <div class="st-detailhead">
              <h2 class="st-card__title">Detail {{ labDetail.name }}</h2>
              <UiButton
                v-if="canManage"
                variant="secondary"
                size="sm"
                @click="openEditRow(labDetail)"
                >Edit Identitas Lab</UiButton
              >
            </div>
            <h3 class="st-section">1. Identitas &amp; Status</h3>
            <dl class="st-def">
              <div>
                <dt>Nama Laboratorium</dt>
                <dd>{{ labDetail.name }}</dd>
              </div>
              <div>
                <dt>Kode Ruang</dt>
                <dd>{{ labDetail.code }}</dd>
              </div>
              <div>
                <dt>Lokasi</dt>
                <dd>{{ labDetail.location ?? '-' }}</dd>
              </div>
              <div>
                <dt>Status Operasi</dt>
                <dd>{{ labDetail.is_active ? 'Aktif & Siap Digunakan' : 'Nonaktif' }}</dd>
              </div>
            </dl>
            <h3 class="st-section">2. Perangkat Terhubung</h3>
            <p v-if="labPanelState.devices === 'loading'" class="st-table__muted" role="status">
              Memuat daftar perangkat…
            </p>
            <div v-else-if="labPanelState.devices === 'error'">
              <p class="st-alert st-alert--error" role="alert" data-testid="lab-devices-error">
                Daftar perangkat belum dapat dimuat.
              </p>
              <UiButton
                variant="secondary"
                data-testid="retry-lab-devices"
                @click="loadLabPanel(labDetail.id, 'devices')"
              >
                Coba lagi muat perangkat
              </UiButton>
            </div>
            <ul v-else class="st-list">
              <li v-for="device in labDevices" :key="device.device_id" class="st-list__item">
                <div>
                  <strong>{{ device.name }}</strong
                  ><br />
                  <span class="st-table__muted"
                    >Status kamera: {{ deviceHealthLabel(device.camera_status) }} · Kesehatan:
                    {{ deviceHealthLabel(device.health_status) }}</span
                  >
                </div>
              </li>
              <li v-if="labDevices.length === 0" class="st-list__item st-table__muted">
                Belum ada perangkat terhubung.
              </li>
            </ul>
            <h3 class="st-section">3. Kelas yang Dilayani</h3>
            <p class="st-table__muted">
              Laboran hanya dapat melihat pendaftaran wajah siswa dari kelas yang dilayani
              laboratorium penugasannya.
            </p>
            <p v-if="labMappingMessage" class="st-alert st-alert--success" role="status">
              {{ labMappingMessage }}
            </p>
            <p v-if="labMappingError" class="st-alert st-alert--error" role="alert">
              {{ labMappingError }}
            </p>
            <div v-if="classOptionsLoadState === 'error' || labMappingLoadState === 'error'">
              <p class="st-alert st-alert--error" role="alert">
                Daftar kelas dan relasinya belum dapat dimuat.
              </p>
              <UiButton variant="secondary" @click="retryLabClassOptions(labDetail.id)">
                Coba lagi muat pilihan kelas
              </UiButton>
            </div>
            <p v-else-if="!labOptionsReady" class="st-table__muted" role="status">
              Memuat kelas dan relasinya…
            </p>
            <ul v-if="labOptionsReady" class="st-chips">
              <li v-for="cls in labClasses" :key="cls.id" class="st-chip">
                {{ cls.code }}
                <button
                  v-if="canManage"
                  type="button"
                  class="st-link st-link--danger"
                  :aria-label="`Lepas relasi ${cls.code}`"
                  @click="removeLabClassMapping(cls.id)"
                >
                  Lepas
                </button>
              </li>
              <li v-if="labClasses.length === 0" class="st-table__muted">
                Belum ada pemetaan kelas.
              </li>
            </ul>
            <form v-if="canManage" class="st-toolbar" @submit.prevent="addLabClassMapping">
              <UiSelect
                v-model="selectedLabClassId"
                aria-label="Pilih kelas untuk dilayani lab ini"
                :disabled="!labOptionsReady"
              >
                <option value="">Pilih kelas…</option>
                <option v-for="cls in classOptionsForLab" :key="cls.id" :value="cls.id">
                  {{ cls.code }} - {{ cls.name }}
                </option>
              </UiSelect>
              <UiButton
                variant="secondary"
                type="submit"
                :disabled="!labOptionsReady || !selectedLabClassId"
              >
                Tautkan
              </UiButton>
            </form>
            <h3 class="st-section">4. Petugas Laboran</h3>
            <p v-if="labPanelState.staff === 'loading'" class="st-table__muted" role="status">
              Memuat penugasan laboran…
            </p>
            <div v-else-if="labPanelState.staff === 'error'">
              <p class="st-alert st-alert--error" role="alert" data-testid="lab-staff-error">
                Penugasan laboran belum dapat dimuat.
              </p>
              <UiButton
                variant="secondary"
                data-testid="retry-lab-staff"
                @click="loadLabPanel(labDetail.id, 'staff')"
              >
                Coba lagi muat laboran
              </UiButton>
            </div>
            <ul v-else class="st-list">
              <li v-for="staff in labStaff" :key="staff.user_id" class="st-list__item">
                <div>
                  <strong>{{ staff.full_name ?? staff.user_id }}</strong
                  ><br />
                  <span class="st-table__muted">{{ staff.email ?? '' }}</span>
                </div>
              </li>
              <li v-if="labStaff.length === 0" class="st-list__item st-table__muted">
                Belum ada laboran ditugaskan.
              </li>
            </ul>
          </div>
          <UiEmptyState
            v-else
            title="Pilih laboratorium"
            description="Pilih salah satu laboratorium untuk melihat identitas, perangkat, kelas yang dilayani, dan petugas."
          />
        </div>
      </div>
    </section>

    <UiModal
      v-if="pendingDelete"
      alert
      :title="pendingDelete.kind === 'student' ? 'Hapus data siswa?' : 'Hapus kelas?'"
      @close="!isDeleting && (pendingDelete = null)"
    >
      <p v-if="pendingDelete.kind === 'student'">
        Data <strong>{{ pendingDelete.item.full_name }}</strong> akan diperiksa keterkaitannya. Jika
        memiliki kelas, template wajah, atau riwayat, siswa diarsipkan agar data tetap utuh dan
        acuan wajah aktif dicabut. Jika belum pernah digunakan, data dihapus permanen. Tutup sesi
        presensi aktif terlebih dahulu.
      </p>
      <p v-else>
        Kelas <strong>{{ pendingDelete.item.code }} · {{ pendingDelete.item.name }}</strong> akan
        diperiksa keterkaitannya. Jika memiliki anggota, jadwal, atau penugasan, kelas beserta
        jadwal aktifnya diarsipkan agar riwayat tetap utuh. Jika belum pernah digunakan, data
        dihapus permanen. Tutup sesi presensi aktif terlebih dahulu.
      </p>
      <p v-if="deleteError" class="st-alert st-alert--error" role="alert">{{ deleteError }}</p>
      <template #footer>
        <UiButton variant="secondary" :disabled="isDeleting" @click="pendingDelete = null">
          Batal
        </UiButton>
        <UiButton
          variant="danger"
          :disabled="isDeleting"
          data-testid="confirm-delete-master-data"
          @click="confirmDelete"
        >
          {{ isDeleting ? 'Memproses…' : 'Lanjutkan' }}
        </UiButton>
      </template>
    </UiModal>

    <!-- ============ DRAWER FORMULIR MASTER (B02-02) ============ -->
    <UiDrawer
      v-if="isFormOpen"
      :title="
        editingId
          ? 'Ubah Data'
          : tab === 'students'
            ? 'Tambah Siswa Baru'
            : tab === 'classes'
              ? 'Tambah Kelas'
              : 'Tambah Laboratorium'
      "
      subtitle="Isi data yang diperlukan, lalu simpan."
      @close="isFormOpen = false"
    >
      <p v-if="formError" class="st-alert st-alert--error" role="alert">{{ formError }}</p>
      <form @submit.prevent="submitForm">
        <template v-if="tab === 'students'">
          <UiField
            label="Nomor Siswa (NIS/NISN)"
            required
            :error="
              nisAvailability === 'taken'
                ? 'Nomor ini sudah terdaftar pada data yang dimuat.'
                : null
            "
          >
            <template #label-action>
              <span v-if="nisAvailability === 'ok'" class="st-field__ok">Valid &amp; Tersedia</span>
              <span v-else-if="nisAvailability === 'taken'" class="st-field__bad"
                >Sudah terdaftar</span
              >
            </template>
            <UiInput
              :model-value="String(form.student_number ?? '')"
              name="student_number"
              required
              @update:model-value="form.student_number = $event"
            />
            <p class="st-field__hintbox">Gunakan nomor siswa yang belum terdaftar di sistem.</p>
          </UiField>
          <UiField label="Nama Lengkap Siswa" required>
            <UiInput
              :model-value="String(form.full_name ?? '')"
              name="full_name"
              required
              @update:model-value="form.full_name = $event"
            />
            <p class="st-table__muted">Nama ini akan ditampilkan di layar presensi laboratorium.</p>
          </UiField>
          <UiField label="Rombongan Belajar (Kelas)">
            <UiSelect
              :model-value="String(form.class_id ?? '')"
              aria-label="Rombongan Belajar (Kelas)"
              :disabled="classOptionsLoadState !== 'loaded'"
              @update:model-value="form.class_id = $event"
            >
              <option value="">- Tanpa kelas -</option>
              <option v-for="cls in studentClassOptions" :key="cls.id" :value="cls.id">
                {{ cls.code }} - {{ cls.name }}
              </option>
            </UiSelect>
            <p v-if="editingId" class="st-table__muted">
              Kelas tahun ajaran terbaru dipilih otomatis. Perubahan kelas tidak menghapus relasi
              tahun ajaran sebelumnya.
            </p>
          </UiField>
          <UiField v-if="editingId" label="Status Akademik Siswa" required>
            <div class="st-radio-cards">
              <label class="st-radio-card" :class="{ 'st-radio-card--active': form.is_active }">
                <input v-model="form.is_active" type="radio" :value="true" name="is_active" />
                <span><strong>Aktif</strong><small>Tercatat sebagai siswa aktif</small></span>
              </label>
              <label class="st-radio-card" :class="{ 'st-radio-card--active': !form.is_active }">
                <input v-model="form.is_active" type="radio" :value="false" name="is_active" />
                <span><strong>Nonaktif</strong><small>Tercatat sebagai siswa nonaktif</small></span>
              </label>
            </div>
          </UiField>
        </template>
        <template v-else-if="tab === 'classes'">
          <UiField label="Kode Kelas" required>
            <UiInput
              :model-value="String(form.code ?? '')"
              name="code"
              required
              @update:model-value="form.code = $event"
            />
          </UiField>
          <UiField label="Nama Kelas" required>
            <UiInput
              :model-value="String(form.name ?? '')"
              name="name"
              required
              @update:model-value="form.name = $event"
            />
          </UiField>
          <UiField label="Tingkat" required>
            <UiSelect
              :model-value="String(form.grade ?? 10)"
              name="grade"
              aria-label="Tingkat kelas"
              @update:model-value="form.grade = Number($event)"
            >
              <option v-for="grade in 12" :key="grade" :value="String(grade)">
                Kelas {{ grade }}
              </option>
            </UiSelect>
          </UiField>
          <UiField label="Tahun Ajaran" required>
            <UiInput
              :model-value="String(form.academic_year ?? '')"
              name="academic_year"
              required
              @update:model-value="form.academic_year = $event"
            />
          </UiField>
          <UiField v-if="editingId" label="Status" required>
            <div class="st-radio-cards">
              <label class="st-radio-card" :class="{ 'st-radio-card--active': form.is_active }">
                <input v-model="form.is_active" type="radio" :value="true" name="is_active" /> Aktif
              </label>
              <label class="st-radio-card" :class="{ 'st-radio-card--active': !form.is_active }">
                <input v-model="form.is_active" type="radio" :value="false" name="is_active" />
                Nonaktif
              </label>
            </div>
          </UiField>
        </template>
        <template v-else>
          <UiField label="Kode Laboratorium" required>
            <UiInput
              :model-value="String(form.code ?? '')"
              name="code"
              required
              @update:model-value="form.code = $event"
            />
          </UiField>
          <UiField label="Nama Laboratorium" required>
            <UiInput
              :model-value="String(form.name ?? '')"
              name="name"
              required
              @update:model-value="form.name = $event"
            />
          </UiField>
          <UiField label="Lokasi">
            <UiInput
              :model-value="String(form.location ?? '')"
              name="location"
              @update:model-value="form.location = $event"
            />
          </UiField>
          <UiField v-if="editingId" label="Status" required>
            <div class="st-radio-cards">
              <label class="st-radio-card" :class="{ 'st-radio-card--active': form.is_active }">
                <input v-model="form.is_active" type="radio" :value="true" name="is_active" /> Aktif
              </label>
              <label class="st-radio-card" :class="{ 'st-radio-card--active': !form.is_active }">
                <input v-model="form.is_active" type="radio" :value="false" name="is_active" />
                Nonaktif
              </label>
            </div>
          </UiField>
        </template>
        <p v-if="!editingId" class="st-table__muted">
          Data baru dibuat dengan status Aktif. Ubah status melalui menu Edit setelah disimpan.
        </p>
      </form>
      <template #footer>
        <UiButton variant="secondary" @click="isFormOpen = false">Batal</UiButton>
        <UiButton variant="primary" @click="submitForm">Simpan</UiButton>
      </template>
    </UiDrawer>

    <!-- ============ MODAL DETAIL SISWA ============ -->
    <UiModal
      v-if="isStudentDrawerOpen"
      :title="studentDetail?.full_name ?? 'Detail Siswa'"
      @close="closeStudentDrawer"
    >
      <div v-if="studentDetail">
        <p class="st-table__muted">Profil siswa dan status keanggotaan kelas.</p>
        <dl class="st-def">
          <div>
            <dt>Nomor Siswa</dt>
            <dd class="st-table__mono">{{ studentDetail.student_number }}</dd>
          </div>
          <div>
            <dt>Nama Lengkap</dt>
            <dd>{{ studentDetail.full_name }}</dd>
          </div>
          <div>
            <dt>Status</dt>
            <dd>
              <UiBadge :tone="studentDetail.is_active ? 'present' : 'neutral'">{{
                studentDetail.is_active ? 'Aktif' : 'Nonaktif'
              }}</UiBadge>
            </dd>
          </div>
        </dl>
        <h3 class="st-section">Kelas</h3>
        <ul class="st-chips">
          <li v-for="cls in studentDetail.classes" :key="cls.id" class="st-chip">
            {{ cls.code }} - {{ cls.name }}
          </li>
          <li v-if="studentDetail.classes.length === 0" class="st-table__muted">
            Belum terdaftar di kelas mana pun.
          </li>
        </ul>
        <h3 class="st-section">Catatan Data</h3>
        <p class="st-table__muted">
          Terdaftar {{ displayShortDate(studentDetail.created_at) }} · Diperbarui
          {{ displayShortDate(studentDetail.updated_at) }}
        </p>
        <p v-if="canManage">
          <UiButton
            variant="secondary"
            :disabled="!canManageStudentRecords"
            :title="!canManageStudentRecords ? 'Buat kelas aktif terlebih dahulu.' : undefined"
            @click="editStudentFromDetail"
          >
            Ubah Data Siswa
          </UiButton>
        </p>
      </div>
      <p v-else class="st-table__muted">Memuat detail siswa…</p>
    </UiModal>

    <!-- ============ MODAL IMPOR SISWA (B02-03) ============ -->
    <UiModal v-if="isImportOpen" title="Impor Data Siswa" wide @close="closeImport">
      <p class="st-table__muted">
        Unggah dan validasi berkas CSV atau XLSX untuk penambahan data siswa secara massal. Unduh
        template bila belum punya format kolom yang benar. Template CSV memakai pemisah titik koma
        agar setiap data terbuka pada kolomnya di Excel.
      </p>
      <p class="st-table__muted" data-testid="student-import-number-guidance">
        Atur kolom NIS/NISN sebagai teks supaya nol di depan tidak hilang. Jika membuka CSV di
        Excel, gunakan Data → Dari Teks/CSV dan pilih tipe data Teks untuk kolom nomor siswa.
        Bandingkan nomor pada pratinjau dengan data asli sebelum Konfirmasi Impor.
      </p>
      <div class="master-data__form-actions" style="justify-content: flex-start">
        <UiButton
          variant="secondary"
          :disabled="isDownloadingTemplate"
          data-testid="download-import-template"
          @click="downloadTemplate"
        >
          {{ isDownloadingTemplate ? 'Mengunduh…' : 'Unduh Template CSV' }}
        </UiButton>
      </div>
      <p v-if="importError" class="st-alert st-alert--error" role="alert">{{ importError }}</p>
      <p
        v-if="importOutcomeUnknown"
        class="st-alert st-alert--warning"
        role="alert"
        data-testid="import-unknown-result"
      >
        Status impor belum dapat dipastikan. Data mungkin sudah tersimpan. Jangan kirim ulang;
        periksa nomor siswa dan relasi kelas pada daftar siswa terlebih dahulu.
      </p>
      <UiField v-if="!importOutcomeUnknown" label="Berkas CSV / XLSX" required>
        <input
          class="st-file"
          type="file"
          accept=".csv,.xlsx"
          :disabled="isImportCommitting"
          @change="handleImportFileChange"
        />
      </UiField>
      <h3
        v-if="importPreview"
        ref="importPreviewSummary"
        class="st-section"
        tabindex="0"
        data-testid="import-preview-summary"
      >
        Hasil validasi: {{ importPreview.valid_rows }} baris valid,
        {{ importPreview.invalid_rows }} baris perlu diperbaiki.
      </h3>
      <div class="st-grid2">
        <UiCard
          v-if="importPreview"
          title="Baris Valid"
          :subtitle="`${importPreview.valid_rows} baris siap dimasukkan`"
        >
          <p class="st-kpi">{{ importPreview.valid_rows }}</p>
        </UiCard>
        <UiCard
          v-if="importPreview"
          title="Baris Bermasalah"
          :subtitle="`${importPreview.invalid_rows} baris perlu koreksi`"
        >
          <p class="st-kpi">{{ importPreview.invalid_rows }}</p>
        </UiCard>
      </div>
      <p v-if="importPreview?.invalid_rows" class="st-table__muted">
        Baris yang perlu koreksi ditampilkan terlebih dahulu. Nomor baris mengikuti berkas asli.
      </p>
      <UiDataTable v-if="importPreview" caption="Pratinjau impor siswa">
        <thead>
          <tr>
            <th scope="col">Baris</th>
            <th scope="col">Nomor Siswa</th>
            <th scope="col">Nama Siswa</th>
            <th scope="col">Kelas</th>
            <th scope="col">Status Validasi</th>
            <th scope="col">Keterangan</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in visibleImportRows" :key="row.row_number">
            <td>{{ row.row_number }}</td>
            <td class="st-table__mono">{{ row.student_number }}</td>
            <td>{{ row.full_name }}</td>
            <td>{{ row.class_code }}</td>
            <td>
              <UiBadge :tone="row.valid ? 'present' : 'absent'">{{
                row.valid ? 'Valid' : 'Error'
              }}</UiBadge>
            </td>
            <td class="st-table__muted">{{ row.errors.join('; ') || 'Format lengkap' }}</td>
          </tr>
        </tbody>
      </UiDataTable>
      <UiPagination
        v-if="importPreview"
        v-model:page="importPreviewPage"
        :total-pages="Math.max(1, Math.ceil(importPreviewRows.length / importPreviewPageSize))"
        :page-size="importPreviewPageSize"
        :total="importPreviewRows.length"
        label="baris pratinjau impor"
      />
      <template #footer>
        <UiButton
          v-if="importOutcomeUnknown"
          variant="primary"
          data-testid="verify-uncertain-import"
          @click="viewStudentsAfterUncertainImport"
        >
          Periksa daftar siswa
        </UiButton>
        <template v-else>
          <UiButton variant="secondary" :disabled="isImportCommitting" @click="closeImport">
            Batal
          </UiButton>
          <UiButton
            v-if="!importPreview"
            variant="primary"
            :disabled="!importFile"
            :aria-disabled="isImportLoading || undefined"
            :aria-busy="isImportLoading"
            @click="previewImport"
          >
            {{ isImportLoading ? 'Memvalidasi…' : 'Validasi Format' }}
          </UiButton>
          <UiButton
            v-else
            variant="primary"
            :disabled="!importPreview.can_commit || isImportCommitting"
            @click="commitImport"
          >
            {{ isImportCommitting ? 'Mengimpor…' : 'Konfirmasi Impor' }}
          </UiButton>
        </template>
      </template>
    </UiModal>
  </div>
</template>
