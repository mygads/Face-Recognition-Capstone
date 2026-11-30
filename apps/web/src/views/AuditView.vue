<script setup lang="ts">
import UiDataTable from '../components/ui/UiDataTable.vue'
import UiRowAction from '../components/ui/UiRowAction.vue'
import UiPagination from '../components/ui/UiPagination.vue'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ApiError, listAccounts, listAuditActivity, type AuditEntry } from '../api/client'
import { formatDateTimeLocal } from '../utils/dateFormat'
import UiButton from '../components/ui/UiButton.vue'
import UiCard from '../components/ui/UiCard.vue'
import UiEmptyState from '../components/ui/UiEmptyState.vue'
import UiInput from '../components/ui/UiInput.vue'
import UiPageHeader from '../components/ui/UiPageHeader.vue'

const expandedId = ref<string | null>(null)

const items = ref<AuditEntry[]>([])
const total = ref(0)
const pageSize = 20
const currentPage = ref(1)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const applied = ref({ action: '', entityType: '' })
type ActorDirectoryEntry = { name: string; email: string }
const actorNames = ref<Record<string, ActorDirectoryEntry>>({})

function actorDirectoryEntry(id: string | null | undefined): ActorDirectoryEntry | undefined {
  return id ? actorNames.value[id] : undefined
}

async function loadActorNames(): Promise<void> {
  try {
    const page = await listAccounts({ limit: 100, offset: 0 })
    const map: Record<string, ActorDirectoryEntry> = {}
    for (const a of page.items) map[a.id] = { name: a.full_name, email: a.email }
    actorNames.value = map
  } catch {
    actorNames.value = {}
  }
}
const action = ref('')
const entityType = ref('')
const isLoading = ref(false)
const error = ref<string | null>(null)
let auditRequest: AbortController | null = null
let requestedPage = 1
const hasCurrentResults = computed(() => !isLoading.value && !error.value)

function formatError(err: unknown): string {
  if (err instanceof ApiError) return err.message
  return 'Audit belum dapat dimuat.'
}

function cancelAuditRead(): void {
  const previous = auditRequest
  auditRequest = null
  previous?.abort()
}

async function load(nextPage = requestedPage): Promise<void> {
  cancelAuditRead()
  const controller = new AbortController()
  auditRequest = controller
  const isCurrent = () => auditRequest === controller
  requestedPage = nextPage
  isLoading.value = true
  error.value = null
  expandedId.value = null
  try {
    const page = await listAuditActivity(
      {
        action: applied.value.action || undefined,
        entity_type: applied.value.entityType || undefined,
        limit: pageSize,
        offset: (nextPage - 1) * pageSize,
      },
      controller.signal,
    )
    if (!isCurrent()) return
    items.value = page.items
    total.value = page.pagination.total
    currentPage.value = nextPage
  } catch (err) {
    if (isCurrent()) error.value = formatError(err)
  } finally {
    if (isCurrent()) {
      auditRequest = null
      isLoading.value = false
    }
  }
}

function applyFilters(): void {
  applied.value = { action: action.value.trim(), entityType: entityType.value.trim() }
  void load(1)
}

function resetFilters(): void {
  action.value = ''
  entityType.value = ''
  applyFilters()
}

onMounted(() => {
  void loadActorNames()
  void load()
})
onBeforeUnmount(cancelAuditRead)
</script>

<template>
  <div class="st-page" aria-label="Audit aktivitas">
    <UiPageHeader
      eyebrow="Administrasi"
      title="Audit Aktivitas & Integritas Sistem"
      description="Riwayat perubahan data dan tindakan terkait presensi. Informasi sensitif disamarkan."
    >
      <template #actions>
        <UiButton variant="secondary" type="button" :disabled="isLoading" @click="load()"
          >Muat ulang</UiButton
        >
      </template>
    </UiPageHeader>
    <UiCard title="Filter audit">
      <form aria-label="Filter audit" @submit.prevent="applyFilters">
        <div class="st-data-filter-grid">
          <label class="st-field"
            ><span>Aksi</span>
            <UiInput
              v-model="action"
              data-testid="audit-action"
              placeholder="Contoh: attendance.manual_updated"
            />
          </label>
          <label class="st-field"
            ><span>Jenis entitas</span>
            <UiInput
              v-model="entityType"
              data-testid="audit-entity"
              placeholder="Contoh: attendance"
            />
          </label>
        </div>
        <div class="st-data-filter-actions">
          <UiButton
            type="submit"
            variant="primary"
            data-testid="audit-filter"
            :disabled="isLoading"
          >
            Terapkan filter
          </UiButton>
          <UiButton type="button" variant="secondary" :disabled="isLoading" @click="resetFilters">
            Reset filter
          </UiButton>
        </div>
      </form>
    </UiCard>
    <p v-if="hasCurrentResults" class="st-table__muted" data-testid="audit-total">
      Total {{ total }} peristiwa
    </p>
    <UiCard title="Peristiwa">
      <p v-if="isLoading" class="st-table__muted" role="status">Memuat audit…</p>
      <div v-else-if="error" class="st-alert st-alert--error">
        <p role="alert">{{ error }}</p>
        <UiButton
          type="button"
          variant="secondary"
          size="sm"
          data-testid="retry-audit-list"
          @click="load()"
        >
          Muat ulang peristiwa audit
        </UiButton>
      </div>
      <UiDataTable v-else caption="Peristiwa audit">
        <thead>
          <tr>
            <th scope="col">Tanggal dan waktu</th>
            <th scope="col" class="st-table__actions">Aksi</th>
            <th scope="col">Entitas</th>
            <th scope="col">Dilakukan oleh</th>
            <th scope="col" class="st-table__actions">Detail</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!items.length">
            <td colspan="5" class="st-table__empty">
              <UiEmptyState
                title="Tidak ada peristiwa audit"
                description="Ubah filter atau klik Reset filter."
              />
            </td>
          </tr>
          <template v-for="a in items" :key="a.id">
            <tr data-testid="audit-row">
              <td class="st-table__mono">{{ formatDateTimeLocal(a.created_at) }}</td>
              <td>{{ a.action }}</td>
              <td>{{ a.entity_type }}</td>
              <td>
                <strong>{{
                  actorDirectoryEntry(a.actor_user_id)?.name ?? a.actor_user_id ?? '-'
                }}</strong>
                <template v-if="actorDirectoryEntry(a.actor_user_id)?.email">
                  <br />
                  <span class="st-table__muted st-table__mono">{{
                    actorDirectoryEntry(a.actor_user_id)?.email
                  }}</span>
                </template>
              </td>
              <td class="st-table__actions">
                <UiRowAction
                  v-if="a.before_state || a.after_state"
                  title="Detail peristiwa audit"
                  icon="view"
                  @click="expandedId = expandedId === a.id ? null : a.id"
                >
                  {{ expandedId === a.id ? 'Sembunyikan' : 'Lihat' }}
                </UiRowAction>
                <span v-else>-</span>
              </td>
            </tr>
            <tr v-if="expandedId === a.id">
              <td colspan="5">
                <pre v-if="a.before_state">Sebelum: {{ a.before_state }}</pre>
                <pre v-if="a.after_state">Sesudah: {{ a.after_state }}</pre>
              </td>
            </tr>
          </template>
        </tbody>
      </UiDataTable>
      <UiPagination
        v-show="hasCurrentResults"
        :page="currentPage"
        :total-pages="totalPages"
        :page-size="pageSize"
        :total="total"
        :disabled="!hasCurrentResults"
        label="peristiwa audit"
        @update:page="load"
      />
    </UiCard>
  </div>
</template>
