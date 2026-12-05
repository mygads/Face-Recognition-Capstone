<script setup lang="ts">
import UiDataTable from '../components/ui/UiDataTable.vue'
import UiRowAction from '../components/ui/UiRowAction.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  ApiError,
  createKiosk,
  getPublicDisplayProfile,
  listDevices,
  listKiosks,
  listLaboratories,
  resetKioskPin,
  revokeLaboratoryDisplayPin,
  revokeKiosk,
  setLaboratoryDisplayPin,
  updateKiosk,
  type Device,
  type Kiosk,
  type Laboratory,
} from '../api/client'
import { useAuthStore } from '../stores/auth'
import UiBadge from '../components/ui/UiBadge.vue'
import UiButton from '../components/ui/UiButton.vue'
import UiCard from '../components/ui/UiCard.vue'
import UiEmptyState from '../components/ui/UiEmptyState.vue'
import UiInput from '../components/ui/UiInput.vue'
import UiModal from '../components/ui/UiModal.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'
import UiSelect from '../components/ui/UiSelect.vue'

const auth = useAuthStore()
const isAdmin = computed(() => auth.account?.roles.includes('ADMIN') ?? false)
const profile = ref<'AI_EDGE' | 'AI_CENTRAL' | 'AI_WEB_CENTRAL' | null>(null)
const webCentral = computed(() => profile.value === 'AI_WEB_CENTRAL')
const nativeRegistry = computed(() => profile.value === 'AI_EDGE' || profile.value === 'AI_CENTRAL')
const kiosks = ref<Kiosk[]>([])
const devices = ref<Device[]>([])
const labs = ref<Laboratory[]>([])
const displayPinDrafts = ref<Record<string, string>>({})
const displayPinMessage = ref<string | null>(null)
const displayPinError = ref<string | null>(null)
const editingDisplayPinLabId = ref<string | null>(null)
const editingDisplayPinLab = computed(
  () => labs.value.find((lab) => lab.id === editingDisplayPinLabId.value) ?? null,
)
const isSavingDisplayPin = ref(false)
const isRegisterDialogOpen = ref(false)
const isCreatingKiosk = ref(false)
const registrationError = ref<string | null>(null)
const editingKioskId = ref<string | null>(null)
const kioskEditError = ref<string | null>(null)
const isSavingKioskEdit = ref(false)
const previousKioskEditError = ref<string | null>(null)
let kioskEditGeneration = 0
const editingKiosk = computed(
  () => kiosks.value.find((kiosk) => kiosk.id === editingKioskId.value) ?? null,
)
const kioskEditForm = ref({ display_name: '', camera_label: '', token_ttl_hours: '' })
const deletingDisplayPinLabId = ref<string | null>(null)
const deletingDisplayPinLab = computed(
  () => labs.value.find((lab) => lab.id === deletingDisplayPinLabId.value) ?? null,
)
const isDeletingDisplayPin = ref(false)
const kioskPendingRevoke = ref<Kiosk | null>(null)
const isRevoking = ref(false)
const revokeError = ref<string | null>(null)
const isLoading = ref(false)
const hasLoadedRegistry = ref(false)
const error = ref<string | null>(null)
const message = ref<string | null>(null)
const pinIssuingKioskId = ref<string | null>(null)
const issuedPin = ref<{ kioskId: string; displayName: string; value: string } | null>(null)
const pinError = ref<string | null>(null)
const registryRoot = ref<HTMLElement | null>(null)
const pinReceipt = ref<HTMLElement | null>(null)
const pinReceiptHeading = ref<HTMLElement | null>(null)
let pinReceiptTrigger: HTMLButtonElement | null = null
let loadGeneration = 0
let disposed = false
const form = ref({
  device_id: '',
  display_name: '',
  camera_label: '',
  token_ttl_hours: '' as string,
})
const selectedDevice = computed(
  () => devices.value.find((device) => device.device_id === form.value.device_id) ?? null,
)

function kioskDeviceName(kiosk: Kiosk): string {
  return (
    devices.value.find((device) => device.device_id === kiosk.device_id)?.name ??
    'Perangkat tidak tersedia'
  )
}

function kioskLaboratory(kiosk: Kiosk): Laboratory | undefined {
  return labs.value.find((laboratory) => laboratory.id === kiosk.laboratory_id)
}

function formatError(err: unknown): string {
  if (err instanceof ApiError) return err.message
  return 'Data layar presensi belum dapat dimuat.'
}

const REGISTRY_PAGE_SIZE = 100
const REGISTRY_MAX_PAGES = 100

async function readRegistryPages<T>(
  readPage: (query: { limit: number; offset: number }) => Promise<{
    items: T[]
    pagination: { total: number }
  }>,
  keyOf: (item: T) => string,
  isCurrent: () => boolean,
): Promise<T[]> {
  const rows = new Map<string, T>()
  let offset = 0
  let expectedTotal: number | undefined
  // Never publish or act on the first slice as if it were a complete registry.
  for (let pageNumber = 0; pageNumber < REGISTRY_MAX_PAGES; pageNumber += 1) {
    if (!isCurrent()) return []
    const page = await readPage({ limit: REGISTRY_PAGE_SIZE, offset })
    if (!isCurrent()) return []
    const total = page.pagination.total
    if (
      !Number.isSafeInteger(total) ||
      total < 0 ||
      (expectedTotal !== undefined && expectedTotal !== total) ||
      page.items.length > REGISTRY_PAGE_SIZE ||
      offset + page.items.length > total
    ) {
      throw new Error('Inventaris berubah saat dimuat.')
    }
    expectedTotal = total
    for (const row of page.items) {
      const key = keyOf(row)
      if (!key || rows.has(key)) throw new Error('Inventaris berubah saat dimuat.')
      rows.set(key, row)
    }
    offset += page.items.length
    if (offset === total) return [...rows.values()]
    if (!page.items.length) throw new Error('Inventaris belum lengkap.')
  }
  throw new Error('Inventaris melebihi batas halaman.')
}

async function load(): Promise<void> {
  if (disposed) return
  const generation = ++loadGeneration
  const isCurrent = () => !disposed && generation === loadGeneration
  let reading = true
  const canRead = () => reading && isCurrent()
  isLoading.value = true
  error.value = null
  try {
    const result = await getPublicDisplayProfile()
    if (!isCurrent()) return
    if (!['AI_EDGE', 'AI_CENTRAL', 'AI_WEB_CENTRAL'].includes(result.deployment_profile))
      throw new Error('Profil AI tidak dikenal.')
    profile.value = result.deployment_profile
    const [k, d, l] = await Promise.all([
      webCentral.value
        ? Promise.resolve([] as Kiosk[])
        : readRegistryPages<Kiosk>(listKiosks, (item) => item.id, canRead),
      webCentral.value
        ? Promise.resolve([] as Device[])
        : readRegistryPages<Device>(listDevices, (item) => item.device_id, canRead),
      readRegistryPages<Laboratory>(listLaboratories, (item) => item.id, canRead),
    ])
    if (!isCurrent()) return
    kiosks.value = k
    devices.value = d
    labs.value = l
    hasLoadedRegistry.value = true
    if (!d.some((item) => item.device_id === form.value.device_id)) {
      form.value.device_id = d[0]?.device_id ?? ''
    }
  } catch (err) {
    reading = false
    if (isCurrent()) error.value = formatError(err)
  } finally {
    if (isCurrent()) isLoading.value = false
  }
}

async function submit(): Promise<void> {
  const device = selectedDevice.value
  if (!nativeRegistry.value || isCreatingKiosk.value || isLoading.value || error.value || !device)
    return
  message.value = null
  registrationError.value = null
  isCreatingKiosk.value = true
  try {
    await createKiosk({
      device_id: form.value.device_id,
      laboratory_id: device.laboratory_id,
      display_name: form.value.display_name.trim(),
      camera_label: form.value.camera_label.trim() || null,
      token_ttl_hours:
        form.value.token_ttl_hours === '' ? null : Number(form.value.token_ttl_hours),
    })
    form.value.display_name = ''
    form.value.camera_label = ''
    form.value.token_ttl_hours = ''
    isRegisterDialogOpen.value = false
    message.value = 'Layar terdaftar. Buat PIN lalu aktifkan di komputer lab (/presensi).'
    await load()
  } catch (err) {
    registrationError.value = formatError(err)
  } finally {
    isCreatingKiosk.value = false
  }
}

function closeRegistrationDialog(): void {
  if (isCreatingKiosk.value) return
  isRegisterDialogOpen.value = false
  registrationError.value = null
}

function openKioskEdit(kiosk: Kiosk): void {
  kioskEditGeneration += 1
  editingKioskId.value = kiosk.id
  kioskEditForm.value = {
    display_name: kiosk.display_name,
    camera_label: kiosk.camera_label ?? '',
    token_ttl_hours: kiosk.token_ttl_hours === null ? '' : String(kiosk.token_ttl_hours),
  }
  kioskEditError.value = null
}

function closeKioskEdit(): void {
  kioskEditGeneration += 1
  editingKioskId.value = null
  kioskEditError.value = null
}

async function saveKioskEdit(): Promise<void> {
  const kiosk = editingKiosk.value
  if (!kiosk || isSavingKioskEdit.value || disposed) return
  const generation = kioskEditGeneration
  const submitted = {
    display_name: kioskEditForm.value.display_name.trim(),
    camera_label: kioskEditForm.value.camera_label.trim() || null,
    token_ttl_hours:
      kioskEditForm.value.token_ttl_hours === ''
        ? null
        : Number(kioskEditForm.value.token_ttl_hours),
  }
  isSavingKioskEdit.value = true
  kioskEditError.value = null
  previousKioskEditError.value = null
  try {
    await updateKiosk(kiosk.id, submitted)
    if (disposed) return
    message.value = `Pengaturan layar "${submitted.display_name}" diperbarui.`
    if (generation === kioskEditGeneration) closeKioskEdit()
    void load()
  } catch (err) {
    if (disposed) return
    const detail = err instanceof ApiError ? ` ${err.message}` : ''
    const failure = `Pengaturan layar "${submitted.display_name}" belum terkonfirmasi tersimpan.${detail}`
    if (generation === kioskEditGeneration) kioskEditError.value = failure
    else previousKioskEditError.value = failure
  } finally {
    isSavingKioskEdit.value = false
  }
}

function pinControlStillOwnsFocus(trigger: Element | null): boolean {
  return document.activeElement === trigger || document.activeElement === document.body
}

function restorePinControl(trigger: HTMLButtonElement | null): void {
  if (trigger?.isConnected && !trigger.disabled) {
    trigger.focus()
    return
  }
  const reload = registryRoot.value?.querySelector<HTMLButtonElement>(
    '[data-testid="reload-kiosk-registry"]',
  )
  if (reload && !reload.disabled) reload.focus()
  else registryRoot.value?.focus()
}

async function dismissIssuedPin(): Promise<void> {
  const trigger = pinReceiptTrigger
  const active = document.activeElement
  const hadFocus = pinReceipt.value?.contains(active)
  pinReceiptTrigger = null
  issuedPin.value = null
  await nextTick()
  if (!disposed && hadFocus && pinControlStillOwnsFocus(active)) {
    restorePinControl(trigger)
  }
}

async function makePin(k: Kiosk, event: MouseEvent): Promise<void> {
  if (!isAdmin.value || disposed || pinIssuingKioskId.value || isRevoking.value) return
  const trigger = event.currentTarget instanceof HTMLButtonElement ? event.currentTarget : null
  pinIssuingKioskId.value = k.id
  pinReceiptTrigger = null
  issuedPin.value = null
  pinError.value = null
  try {
    const result = await resetKioskPin(k.id)
    if (disposed || !isAdmin.value) return
    if (result.id !== k.id || !result.temporary_pin) {
      throw new Error('Respons PIN tidak cocok dengan layar.')
    }
    issuedPin.value = {
      kioskId: k.id,
      displayName: k.display_name,
      value: result.temporary_pin,
    }
    pinReceiptTrigger = trigger
    await nextTick()
    // Focus only the safe heading, never announce the PIN in a live region.
    if (!disposed && isAdmin.value && pinControlStillOwnsFocus(trigger)) {
      pinReceiptHeading.value?.focus()
    }
    await load()
  } catch {
    if (!disposed && isAdmin.value) {
      pinError.value = `PIN untuk “${k.display_name}” belum bisa ditampilkan. Muat ulang status layar sebelum mencoba lagi.`
    }
  } finally {
    if (!disposed) {
      pinIssuingKioskId.value = null
      if (pinError.value) {
        await nextTick()
        if (!disposed && isAdmin.value && pinControlStillOwnsFocus(trigger)) {
          restorePinControl(trigger)
        }
      }
    }
  }
}

async function toggle(k: Kiosk): Promise<void> {
  if (pinIssuingKioskId.value === k.id) return
  try {
    await updateKiosk(k.id, { is_active: !k.is_active })
    await load()
  } catch (err) {
    error.value = formatError(err)
  }
}

function requestRevoke(kiosk: Kiosk): void {
  if (pinIssuingKioskId.value === kiosk.id) return
  revokeError.value = null
  kioskPendingRevoke.value = kiosk
}

function closeRevoke(): void {
  if (!isRevoking.value) kioskPendingRevoke.value = null
}

async function confirmRevoke(): Promise<void> {
  const kiosk = kioskPendingRevoke.value
  if (!kiosk || isRevoking.value || pinIssuingKioskId.value === kiosk.id) return
  isRevoking.value = true
  try {
    await revokeKiosk(kiosk.id)
    if (issuedPin.value?.kioskId === kiosk.id) issuedPin.value = null
    message.value = `Akses layar "${kiosk.display_name}" dicabut.`
    kioskPendingRevoke.value = null
    await load()
  } catch (err) {
    revokeError.value = formatError(err)
  } finally {
    isRevoking.value = false
  }
}

function editDisplayPin(labId: string): void {
  editingDisplayPinLabId.value = labId
  displayPinDrafts.value[labId] = ''
  displayPinError.value = null
  displayPinMessage.value = null
}

function setDisplayPinDraft(labId: string, event: Event): void {
  const input = event.currentTarget as HTMLInputElement
  const raw = input.value
  const draft = raw.replace(/[^0-9]/g, '').slice(0, 32)
  // The model alone cannot restore the DOM when normalization leaves the draft unchanged.
  if (raw !== draft) {
    const cursor = raw.slice(0, input.selectionStart ?? raw.length).replace(/[^0-9]/g, '').length
    input.value = draft
    input.setSelectionRange(cursor, cursor)
  }
  displayPinDrafts.value[labId] = draft
  displayPinError.value = null
}

function cancelDisplayPinEdit(): void {
  const labId = editingDisplayPinLabId.value
  if (labId) displayPinDrafts.value[labId] = ''
  editingDisplayPinLabId.value = null
  displayPinError.value = null
}

function closeDeleteDisplayPin(): void {
  if (isDeletingDisplayPin.value) return
  deletingDisplayPinLabId.value = null
  displayPinError.value = null
}

async function deleteDisplayPin(labId: string): Promise<void> {
  if (isDeletingDisplayPin.value) return
  isDeletingDisplayPin.value = true
  displayPinError.value = null
  try {
    await revokeLaboratoryDisplayPin(labId)
    labs.value = labs.value.map((lab) =>
      lab.id === labId ? { ...lab, has_display_pin: false } : lab,
    )
    const lab = labs.value.find((item) => item.id === labId)
    displayPinMessage.value = `PIN publik ${lab?.code ?? ''} dihapus. Sesi layar publik yang aktif dicabut.`
    deletingDisplayPinLabId.value = null
  } catch (err) {
    displayPinError.value = formatError(err)
  } finally {
    isDeletingDisplayPin.value = false
  }
}

async function saveDisplayPin(labId: string): Promise<void> {
  if (isSavingDisplayPin.value) return
  const pin = displayPinDrafts.value[labId] ?? ''
  if (!/^[0-9]{4,32}$/.test(pin)) {
    displayPinError.value = 'PIN harus berisi 4–32 angka.'
    return
  }
  isSavingDisplayPin.value = true
  displayPinError.value = null
  displayPinMessage.value = null
  try {
    await setLaboratoryDisplayPin(labId, pin)
    labs.value = labs.value.map((lab) =>
      lab.id === labId ? { ...lab, has_display_pin: true } : lab,
    )
    const lab = labs.value.find((item) => item.id === labId)
    displayPinMessage.value = `PIN publik untuk ${lab?.code ?? labId} diperbarui.`
    displayPinDrafts.value[labId] = ''
    editingDisplayPinLabId.value = null
  } catch (err) {
    displayPinError.value = err instanceof Error ? err.message : 'Gagal menyimpan PIN.'
  } finally {
    isSavingDisplayPin.value = false
  }
}

onMounted(() => void load())
onBeforeUnmount(() => {
  disposed = true
  pinReceiptTrigger = null
  issuedPin.value = null
})
</script>

<template>
  <div ref="registryRoot" class="st-page" aria-label="Layar presensi" tabindex="-1">
    <UiPageHeader
      eyebrow="Infrastruktur · kiosk siswa"
      title="Layar Presensi"
      :description="
        webCentral
          ? isAdmin
            ? 'Kelola PIN laboratorium dan buka layar presensi.'
            : 'Buka layar presensi untuk laboratorium penugasan Anda.'
          : isAdmin
            ? 'Kelola layar kiosk, PIN, dan durasi akses layar.'
            : 'Pantau status layar kiosk di laboratorium penugasan Anda.'
      "
    >
      <template #actions>
        <UiButton
          v-if="isAdmin && nativeRegistry"
          variant="primary"
          type="button"
          data-testid="open-kiosk-registration"
          :disabled="isLoading || !!error"
          @click="isRegisterDialogOpen = true"
        >
          <span class="st-material-icon" aria-hidden="true">add</span>
          Daftarkan layar
        </UiButton>
        <a
          class="st-btn st-btn--secondary"
          href="/presensi"
          target="_blank"
          rel="noopener noreferrer"
          data-testid="open-kiosk-new-tab"
        >
          <span class="st-material-icon" aria-hidden="true">open_in_new</span>
          Buka kiosk di tab baru
        </a>
        <UiButton
          variant="secondary"
          type="button"
          data-testid="reload-kiosk-registry"
          :disabled="isLoading"
          @click="load"
        >
          Muat ulang
        </UiButton>
      </template>
    </UiPageHeader>
    <p v-if="isLoading" class="st-table__muted">Memuat…</p>
    <p v-if="error" class="st-alert st-alert--error" role="alert">
      {{ error }}
      <span v-if="hasLoadedRegistry">Menampilkan hasil pemuatan sebelumnya.</span>
    </p>
    <p v-if="previousKioskEditError" class="st-alert st-alert--error" role="alert">
      {{ previousKioskEditError }}
    </p>
    <p v-if="message" class="st-alert st-alert--success" role="status">{{ message }}</p>
    <p
      v-if="pinError && isAdmin"
      class="st-alert st-alert--error"
      role="alert"
      data-testid="kiosk-pin-error"
    >
      {{ pinError }}
    </p>
    <div
      v-if="issuedPin && isAdmin"
      ref="pinReceipt"
      class="st-alert st-alert--success"
      data-testid="kiosk-pin-once"
    >
      <h2 ref="pinReceiptHeading" class="kiosks-view__pin-heading" tabindex="-1">
        PIN sementara siap ditampilkan
      </h2>
      <p>
        PIN sementara “{{ issuedPin.displayName }}” (sekali tampil):
        <strong>{{ issuedPin.value }}</strong>
      </p>
      <UiButton
        variant="secondary"
        type="button"
        data-testid="dismiss-kiosk-pin"
        @click="dismissIssuedPin"
      >
        Sembunyikan PIN
      </UiButton>
    </div>
    <UiCard
      v-if="isAdmin || webCentral"
      :title="isAdmin ? 'PIN publik per laboratorium' : 'Laboratorium penugasan'"
      :subtitle="
        isAdmin
          ? 'PIN digunakan untuk memulai layar presensi.'
          : 'Gunakan PIN dari administrator untuk memulai presensi.'
      "
    >
      <p v-if="nativeRegistry" class="st-table__muted kiosks-view__section-note">
        Layar kiosk terdaftar memakai PIN kiosk sendiri di tabel Layar terdaftar.
      </p>
      <p v-if="displayPinMessage" class="st-alert st-alert--success" role="status">
        {{ displayPinMessage }}
      </p>
      <UiDataTable
        caption="PIN layar menurut laboratorium"
        table-test-id="laboratory-display-pin-table"
      >
        <thead>
          <tr>
            <th scope="col">Laboratorium</th>
            <th scope="col">Status PIN</th>
            <th v-if="isAdmin" scope="col" class="st-table__actions">Aksi</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="lab in labs" :key="lab.id">
            <td>
              <div class="kiosks-view__lab-cell">
                <strong>{{ lab.name }}</strong>
                <small>{{ lab.code }}</small>
              </div>
            </td>
            <td>
              <UiBadge :tone="lab.has_display_pin ? 'present' : 'neutral'">
                {{ lab.has_display_pin ? 'Sudah diatur' : 'Belum diatur' }}
              </UiBadge>
            </td>
            <td v-if="isAdmin" class="st-table__actions">
              <UiRowAction
                :aria-label="`${lab.has_display_pin ? 'Ubah' : 'Atur'} PIN untuk ${lab.name}`"
                :data-testid="`edit-public-pin-${lab.id}`"
                title="Atur PIN laboratorium"
                icon="edit"
                @click="editDisplayPin(lab.id)"
              >
                {{ lab.has_display_pin ? 'Ubah PIN' : 'Atur PIN' }}
              </UiRowAction>
              <UiRowAction
                v-if="lab.has_display_pin"
                :aria-label="`Hapus PIN untuk ${lab.name}`"
                :data-testid="`delete-public-pin-${lab.id}`"
                title="Hapus PIN laboratorium"
                icon="delete"
                danger
                @click="deletingDisplayPinLabId = lab.id"
              >
                Hapus
              </UiRowAction>
            </td>
          </tr>
          <tr v-if="!labs.length">
            <td :colspan="isAdmin ? 3 : 2" class="master-data__empty st-table__empty">
              {{
                isLoading
                  ? 'Memuat laboratorium…'
                  : error
                    ? 'Daftar laboratorium belum tersedia.'
                    : 'Belum ada laboratorium.'
              }}
            </td>
          </tr>
        </tbody>
      </UiDataTable>
    </UiCard>
    <UiCard
      v-if="nativeRegistry && kiosks.length"
      title="Layar terdaftar"
      :subtitle="`${kiosks.length} layar`"
    >
      <UiDataTable
        caption="Daftar layar presensi terdaftar"
        table-class="kiosks-view__registered-table"
        style="--st-data-table-min: 48rem"
      >
        <thead>
          <tr>
            <th scope="col">Layar</th>
            <th scope="col">Perangkat & laboratorium</th>
            <th scope="col">Kamera</th>
            <th scope="col">PIN kiosk</th>
            <th scope="col">Masa berlaku token</th>
            <th scope="col">Status</th>
            <th v-if="isAdmin" scope="col" class="st-table__actions">Aksi</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="k in kiosks" :key="k.id" data-testid="kiosk-row">
            <td>
              <strong>{{ k.display_name }}</strong>
            </td>
            <td>
              <div class="kiosks-view__lab-cell">
                <strong>{{ kioskDeviceName(k) }}</strong>
                <small>
                  {{ kioskLaboratory(k)?.code ?? 'Laboratorium' }} ·
                  {{ kioskLaboratory(k)?.name ?? 'tidak tersedia' }}
                </small>
              </div>
            </td>
            <td>{{ k.camera_label ?? 'Tanpa label' }}</td>
            <td>
              <UiBadge :tone="k.has_pin ? 'present' : 'neutral'">{{
                k.has_pin ? 'Terpasang' : 'Belum dibuat'
              }}</UiBadge>
            </td>
            <td>
              {{ k.token_ttl_hours == null ? 'Pengaturan server' : `${k.token_ttl_hours} jam` }}
            </td>
            <td>
              <UiBadge :tone="k.is_active ? 'present' : 'neutral'">{{
                k.is_active ? 'Aktif' : 'Nonaktif'
              }}</UiBadge>
            </td>
            <td v-if="isAdmin" class="st-table__actions">
              <UiRowAction
                :data-testid="`edit-kiosk-${k.id}`"
                title="Ubah layar kiosk"
                icon="edit"
                @click="openKioskEdit(k)"
              >
                Ubah
              </UiRowAction>
              <UiRowAction
                :data-testid="`kiosk-pin-action-${k.id}`"
                title="Buat atau reset PIN kiosk"
                icon="key"
                :disabled="pinIssuingKioskId !== null || isRevoking"
                :aria-busy="pinIssuingKioskId === k.id"
                @click="makePin(k, $event)"
              >
                {{
                  pinIssuingKioskId === k.id
                    ? 'Memproses PIN…'
                    : k.has_pin
                      ? 'Reset PIN'
                      : 'Buat PIN'
                }}
              </UiRowAction>
              <UiRowAction
                title="Ubah status layar kiosk"
                icon="toggle"
                :disabled="pinIssuingKioskId === k.id"
                @click="toggle(k)"
              >
                {{ k.is_active ? 'Nonaktifkan' : 'Aktifkan' }}
              </UiRowAction>
              <UiRowAction
                :data-testid="`revoke-kiosk-${k.id}`"
                title="Cabut akses layar kiosk"
                icon="remove"
                danger
                :disabled="pinIssuingKioskId === k.id"
                @click="requestRevoke(k)"
              >
                Cabut
              </UiRowAction>
            </td>
          </tr>
        </tbody>
      </UiDataTable>
    </UiCard>
    <UiCard v-else-if="nativeRegistry && !isLoading && !error">
      <UiEmptyState
        title="Belum ada layar terdaftar"
        :description="
          isAdmin
            ? 'Gunakan Daftarkan layar untuk menambahkan layar dari perangkat yang sudah terdaftar.'
            : 'Belum ada layar di laboratorium penugasan Anda. Hubungi admin jika layar perlu ditambahkan.'
        "
      />
    </UiCard>

    <UiModal
      v-if="isRegisterDialogOpen && nativeRegistry"
      title="Daftarkan layar kiosk"
      data-testid="kiosk-registration-dialog"
      @close="closeRegistrationDialog"
    >
      <p class="st-table__muted kiosks-view__section-note">
        Pilih perangkat dan beri nama layar. Laboratorium mengikuti perangkat yang dipilih.
      </p>
      <form id="kiosk-registration-form" class="kiosks-view__form" @submit.prevent="submit">
        <label class="st-field">
          <span>Perangkat</span>
          <UiSelect v-model="form.device_id" data-testid="kiosk-device" required>
            <option v-for="device in devices" :key="device.device_id" :value="device.device_id">
              {{ device.name }} · {{ device.laboratory_name }}
            </option>
          </UiSelect>
        </label>
        <div class="st-field">
          <span>Laboratorium perangkat</span>
          <div class="kiosks-view__readonly-value" data-testid="selected-kiosk-lab">
            {{ selectedDevice?.laboratory_name ?? 'Pilih perangkat terlebih dahulu' }}
          </div>
        </div>
        <label class="st-field">
          <span>Nama layar</span>
          <UiInput v-model="form.display_name" data-testid="kiosk-name" maxlength="120" required />
        </label>
        <label class="st-field">
          <span>Label kamera <small>Opsional</small></span>
          <UiInput v-model="form.camera_label" data-testid="kiosk-camera" maxlength="120" />
        </label>
        <label class="st-field">
          <span>Masa berlaku token</span>
          <UiSelect v-model="form.token_ttl_hours" data-testid="kiosk-ttl">
            <option value="">Ikuti pengaturan server</option>
            <option value="1">1 jam</option>
            <option value="2">2 jam</option>
            <option value="4">4 jam</option>
            <option value="8">8 jam</option>
            <option value="12">12 jam</option>
          </UiSelect>
        </label>
        <p class="st-table__muted kiosks-view__ttl-help">
          TTL menentukan lama satu token akses berlaku. Layar mencoba memperbaruinya otomatis
          sebelum habis. Jika pembaruan gagal atau akses dicabut, PIN perlu dimasukkan lagi.
        </p>
        <p v-if="registrationError" class="st-alert st-alert--error" role="alert">
          {{ registrationError }}
        </p>
      </form>
      <template #footer>
        <UiButton
          variant="secondary"
          type="button"
          :disabled="isCreatingKiosk"
          @click="closeRegistrationDialog"
        >
          Batal
        </UiButton>
        <UiButton
          variant="primary"
          type="submit"
          form="kiosk-registration-form"
          data-testid="kiosk-create"
          :disabled="isCreatingKiosk || isLoading || !!error || !selectedDevice"
        >
          {{ isCreatingKiosk ? 'Mendaftarkan…' : 'Daftarkan layar' }}
        </UiButton>
      </template>
    </UiModal>

    <UiModal
      v-if="editingKiosk"
      title="Edit layar kiosk"
      data-testid="kiosk-edit-dialog"
      @close="closeKioskEdit"
    >
      <p class="st-table__muted kiosks-view__section-note">
        {{ kioskDeviceName(editingKiosk) }} ·
        {{ kioskLaboratory(editingKiosk)?.name ?? 'Laboratorium' }}
      </p>
      <form id="kiosk-edit-form" class="kiosks-view__form" @submit.prevent="saveKioskEdit">
        <label class="st-field">
          <span>Nama layar</span>
          <UiInput v-model="kioskEditForm.display_name" maxlength="120" required />
        </label>
        <label class="st-field">
          <span>Label kamera</span>
          <UiInput v-model="kioskEditForm.camera_label" maxlength="120" />
        </label>
        <label class="st-field">
          <span>Masa berlaku token</span>
          <UiSelect v-model="kioskEditForm.token_ttl_hours" data-testid="edit-kiosk-ttl">
            <option value="">Ikuti pengaturan server</option>
            <option value="1">1 jam</option>
            <option value="2">2 jam</option>
            <option value="4">4 jam</option>
            <option value="8">8 jam</option>
            <option value="12">12 jam</option>
          </UiSelect>
        </label>
        <p class="st-table__muted kiosks-view__ttl-help">
          Lama satu token akses kiosk berlaku. Sistem mencoba memperbaruinya otomatis sebelum habis.
        </p>
        <p v-if="kioskEditError" class="st-alert st-alert--error" role="alert">
          {{ kioskEditError }}
        </p>
      </form>
      <template #footer>
        <UiButton variant="secondary" type="button" @click="closeKioskEdit">Batal</UiButton>
        <UiButton
          variant="primary"
          type="submit"
          form="kiosk-edit-form"
          :disabled="isSavingKioskEdit"
          data-testid="save-kiosk-edit"
        >
          {{ isSavingKioskEdit ? 'Menyimpan…' : 'Simpan perubahan' }}
        </UiButton>
      </template>
    </UiModal>

    <UiModal
      v-if="editingDisplayPinLab"
      :title="`${editingDisplayPinLab.has_display_pin ? 'Ubah' : 'Atur'} PIN publik · ${editingDisplayPinLab.code}`"
      data-testid="laboratory-display-pin-dialog"
      @close="cancelDisplayPinEdit"
    >
      <p class="st-table__muted">
        PIN lama tidak dapat dilihat kembali. Masukkan PIN baru berisi 4–32 angka.
      </p>
      <form
        id="laboratory-display-pin-form"
        class="kiosks-view__pin-form"
        @submit.prevent="saveDisplayPin(editingDisplayPinLab.id)"
      >
        <label for="laboratory-display-pin-input">PIN baru</label>
        <UiInput
          id="laboratory-display-pin-input"
          :model-value="displayPinDrafts[editingDisplayPinLab.id] ?? ''"
          type="password"
          inputmode="numeric"
          pattern="[0-9]{4,32}"
          minlength="4"
          maxlength="32"
          autocomplete="off"
          :invalid="Boolean(displayPinError)"
          required
          data-testid="laboratory-display-pin-input"
          @input="setDisplayPinDraft(editingDisplayPinLab.id, $event)"
        />
        <p v-if="displayPinError" class="st-alert st-alert--error" role="alert">
          {{ displayPinError }}
        </p>
      </form>
      <template #footer>
        <UiButton
          variant="secondary"
          type="button"
          :disabled="isSavingDisplayPin"
          @click="cancelDisplayPinEdit"
        >
          Batal
        </UiButton>
        <UiButton
          variant="primary"
          type="button"
          :disabled="isSavingDisplayPin"
          form="laboratory-display-pin-form"
          data-testid="save-laboratory-display-pin"
          @click="saveDisplayPin(editingDisplayPinLab.id)"
        >
          {{ isSavingDisplayPin ? 'Menyimpan…' : 'Simpan PIN' }}
        </UiButton>
      </template>
    </UiModal>

    <UiModal
      v-if="kioskPendingRevoke"
      :title="`Cabut akses ${kioskPendingRevoke.display_name}?`"
      alert
      aria-describedby="kiosk-revoke-description"
      data-testid="kiosk-revoke-dialog"
      @close="closeRevoke"
    >
      <p id="kiosk-revoke-description">
        Kredensial layar dicabut dan sesi layar yang sedang aktif berhenti.
      </p>
      <p v-if="revokeError" class="st-alert st-alert--error" role="alert">{{ revokeError }}</p>
      <template #footer>
        <UiButton variant="secondary" :disabled="isRevoking" @click="closeRevoke">Batal</UiButton>
        <UiButton
          variant="danger"
          :disabled="isRevoking"
          data-testid="confirm-revoke-kiosk"
          @click="confirmRevoke"
        >
          {{ isRevoking ? 'Mencabut…' : 'Cabut akses' }}
        </UiButton>
      </template>
    </UiModal>

    <UiModal
      v-if="deletingDisplayPinLab"
      alert
      :title="`Hapus PIN publik · ${deletingDisplayPinLab.name}`"
      data-testid="delete-public-pin-dialog"
      @close="closeDeleteDisplayPin"
    >
      <p>
        Pengguna tidak dapat membuka sesi laboratorium di <strong>/display</strong> sampai PIN baru
        diatur. Sesi layar publik yang sedang aktif juga akan dicabut.
      </p>
      <p v-if="displayPinError" class="st-alert st-alert--error" role="alert">
        {{ displayPinError }}
      </p>
      <template #footer>
        <UiButton
          variant="secondary"
          type="button"
          :disabled="isDeletingDisplayPin"
          @click="closeDeleteDisplayPin"
        >
          Batal
        </UiButton>
        <UiButton
          variant="danger"
          type="button"
          :disabled="isDeletingDisplayPin"
          data-testid="confirm-delete-public-pin"
          @click="deleteDisplayPin(deletingDisplayPinLab.id)"
        >
          {{ isDeletingDisplayPin ? 'Menghapus…' : 'Hapus PIN' }}
        </UiButton>
      </template>
    </UiModal>
  </div>
</template>

<style scoped>
.kiosks-view__pin-heading {
  margin: 0;
  font-size: 1rem;
}

.kiosks-view__form {
  display: grid;
  gap: 16px;
}

.kiosks-view__section-note {
  margin-top: 0;
  margin-bottom: 16px;
}

.kiosks-view__readonly-value {
  min-height: 44px;
  display: flex;
  align-items: center;
  padding: 0 12px;
  border: 1px solid var(--border-color-light);
  border-radius: var(--radius-sm);
  color: var(--text);
  background: var(--bg-surface-secondary);
}

.kiosks-view__ttl-help {
  margin: -8px 0 0;
}

.kiosks-view__lab-cell {
  display: grid;
  gap: 4px;
}

.kiosks-view__lab-cell small {
  color: var(--text-muted);
  font-size: 0.78rem;
}

.kiosks-view__pin-form {
  display: grid;
  gap: 16px;
}
</style>
