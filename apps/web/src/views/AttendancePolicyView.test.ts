import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AttendancePolicyView from './AttendancePolicyView.vue'

const api = vi.hoisted(() => ({
  getSessionOpeningPolicy: vi.fn(),
  getAtRiskPolicy: vi.fn(),
  saveSessionOpeningPolicy: vi.fn(),
  updateAtRiskPolicy: vi.fn(),
}))
vi.mock('../api/client', () => ({ ...api, ApiError: class extends Error {} }))

const session = {
  mode: 'manual',
  auto_open_minutes_before: 2,
  auto_open_minutes_after: 8,
  default_grace_period_minutes: 4,
}
const risk = { window_days: 30, absence_pct_threshold: 20, late_count_threshold: 3 }

beforeEach(() => {
  vi.clearAllMocks()
  api.getSessionOpeningPolicy.mockResolvedValue(session)
  api.getAtRiskPolicy.mockResolvedValue(risk)
  api.saveSessionOpeningPolicy.mockImplementation(async (v) => v)
  api.updateAtRiskPolicy.mockImplementation(async (v) => v)
})
describe('Kebijakan presensi: draf per panel', () => {
  it('setiap tombol hanya menyimpan panelnya; ringkasan tidak mengklaim draf sudah efektif', async () => {
    const w = mount(AttendancePolicyView)
    await flushPromises()
    await w.get('[data-testid="policy-before"]').setValue('10')
    await w.get('[data-testid="policy-ews-absent"]').setValue('55')
    expect(w.get('.st-kpi').text()).not.toContain('55%')
    await w.findAll('form')[0].trigger('submit')
    await flushPromises()
    expect(api.saveSessionOpeningPolicy).toHaveBeenCalledWith({
      ...session,
      auto_open_minutes_before: 10,
    })
    expect(api.updateAtRiskPolicy).not.toHaveBeenCalled()
    expect(w.get('.st-kpi').text()).toContain('10 menit')
    expect(w.get('.st-kpi').text()).not.toContain('55%')
    await w.findAll('form')[1].trigger('submit')
    await flushPromises()
    expect(api.updateAtRiskPolicy).toHaveBeenCalledWith({ ...risk, absence_pct_threshold: 55 })
    expect(api.saveSessionOpeningPolicy).toHaveBeenCalledTimes(1)
    expect(w.get('.st-kpi').text()).toContain('55%')
    w.unmount()
  })
  it('tidak menawarkan simpan nilai default ketika muat kebijakan gagal', async () => {
    api.getSessionOpeningPolicy.mockRejectedValueOnce(new Error())
    const w = mount(AttendancePolicyView)
    await flushPromises()
    expect(w.find('[role="alert"]').exists()).toBe(true)
    expect(w.find('form').exists()).toBe(false)
    w.unmount()
  })
})
