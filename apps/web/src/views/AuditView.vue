<script setup lang="ts">
import UiDataTable from '../components/ui/UiDataTable.vue'
import UiRowAction from '../components/ui/UiRowAction.vue'
import UiPagination from '../components/ui/UiPagination.vue'
import { computed, onMounted, ref } from 'vue'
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
const actorNames = ref<Record<string, string>>({})

function actorLabel(id: string | null | undefined): string {
  if (!id) return '-'
  return actorNames.value[id] ?? id
}

async function loadActorNames(): Promise<void> {
  try {
    const page = await listAccounts({ limit: 100, offset: 0 })
    const map: Record<string, string> = {}
    for (const a of page.items) map[a.id] = `${a.full_name} · ${a.email}`
    actorNames.value = map
  } catch {
    actorNames.value = {}
  }
}
const action = ref('')
const entityType = ref('')
const isLoading = ref(false)
const error = ref<string | null>(null)

function formatError(err: unknown): string {
  if (err instanceof ApiError) return err.message
  return 'Audit belum dapat dimuat.'
}

async function load(nextPage = currentPage.value): Promise<void> {
  isLoading.value = true
  error.value = null
  try {
    const page = await listAuditActivity({
      action: applied.value.action || undefined,
      entity_type: applied.value.entityType || undefined,
      limit: pageSize,
      offset: (nextPage - 1) * pageSize,
    })
    items.value = page.items
    total.value = page.pagination.total
    currentPage.value = nextPage
    expandedId.value = null
  } catch (err) {
    error.value = formatError(err)
  } finally {
    isLoading.value = false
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
</script>

<template>
  <div class="st-page" aria-label="Audit aktivitas">
    <UiPageHeader
      eyebrow="Administrasi"
      title="Audit Aktivitas & Integritas Sistem"
      description="Riwayat perubahan data dan tindakan terkait presensi. Informasi sensitif disamarkan."
    >
      <template #actions>
        <UiButton variant="secondary" type="button" @click="load()">Muat ulang</UiButton>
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
    <p v-if="isLoading" class="st-table__muted">Memuat…</p>
    <p v-if="error" class="st-alert st-alert--error" role="alert">{{ error }}</p>
    <p class="st-table__muted" data-testid="audit-total">Total {{ total }} peristiwa</p>
    <UiCard title="Peristiwa">
      <UiDataTable caption="Peristiwa audit" :busy="isLoading">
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
                :title="
                  isLoading
                    ? 'Memuat audit…'
                    : error
                      ? 'Audit belum dapat dimuat'
                      : 'Tidak ada peristiwa audit'
                "
                :description="
                  !isLoading && !error ? 'Ubah filter atau klik Reset filter.' : undefined
                "
              />
            </td>
          </tr>
          <template v-for="a in items" :key="a.id">
            <tr data-testid="audit-row">
              <td class="st-table__mono">{{ formatDateTimeLocal(a.created_at) }}</td>
              <td>{{ a.action }}</td>
              <td>{{ a.entity_type }}</td>
              <td>
                <strong>{{ actorLabel(a.actor_user_id).split(' · ')[0] }}</strong
                ><br /><span class="st-table__muted st-table__mono">{{
                  actorLabel(a.actor_user_id).split(' · ')[1] ?? a.actor_user_id ?? '-'
                }}</span>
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
        :page="currentPage"
        :total-pages="totalPages"
        :page-size="pageSize"
        :total="total"
        :disabled="isLoading"
        label="peristiwa audit"
        @update:page="load"
      />
    </UiCard>
  </div>
</template>
