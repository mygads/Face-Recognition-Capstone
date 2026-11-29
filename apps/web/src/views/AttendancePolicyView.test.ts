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

  it('matches EWS API limits and explains what a zero lateness threshold does', async () => {
    const w = mount(AttendancePolicyView)
    try {
      await flushPromises()
      const riskForm = w.findAll('form')[1]
      const windowDays = riskForm.get<HTMLInputElement>('input[min="1"]')
      const lateCount = riskForm.get<HTMLInputElement>('[data-testid="policy-ews-late"]')
      expect(windowDays.attributes('max')).toBe('180')
      expect(lateCount.attributes('min')).toBe('0')
      expect(lateCount.attributes('max')).toBe('30')
      expect(lateCount.attributes('aria-describedby')).toBe('policy-ews-late-hint')
      expect(w.get('#policy-ews-late-hint').text()).toContain('semua siswa yang memiliki sesi')

      await windowDays.setValue('181')
      await lateCount.setValue('31')
      expect(windowDays.element.validity.rangeOverflow).toBe(true)
      expect(lateCount.element.validity.rangeOverflow).toBe(true)
      await windowDays.setValue('180')
      await lateCount.setValue('0')
      expect(riskForm.element.checkValidity()).toBe(true)
      await riskForm.trigger('submit')
      expect(api.updateAtRiskPolicy).toHaveBeenCalledWith({
        ...risk,
        window_days: 180,
        late_count_threshold: 0,
      })
    } finally {
      w.unmount()
    }
  })

  it('keeps an API-valid decimal absence threshold when saving another EWS field', async () => {
    api.getAtRiskPolicy.mockResolvedValueOnce({ ...risk, absence_pct_threshold: 20.05 })
    const w = mount(AttendancePolicyView)
    try {
      await flushPromises()
      const absence = w.get<HTMLInputElement>('[data-testid="policy-ews-absent"]')
      expect(absence.element.value).toBe('20.05')
      expect(absence.element.checkValidity()).toBe(true)
      await w.get('[data-testid="policy-ews-late"]').setValue('4')
      await w.findAll('form')[1].trigger('submit')
      expect(api.updateAtRiskPolicy).toHaveBeenCalledWith({
        ...risk,
        absence_pct_threshold: 20.05,
        late_count_threshold: 4,
      })
    } finally {
      w.unmount()
    }
  })

  it('separates automatic opening, manual opening and grace; warns without blocking 0/0', async () => {
    const w = mount(AttendancePolicyView)
    try {
      await flushPromises()
      const example = w.get('[data-testid="policy-example"]')
      expect(example.text()).toContain('jendela buka otomatis 12.58–13.08')
      expect(example.text()).toContain('batas tepat waktu 13.04')
      expect(example.text()).toContain('ditutup pukul 14.00')
      expect(w.text()).toContain('untuk sesi manual, sejak sesi dibuka')
      expect(w.text()).toContain('berstatus “Manual di luar batas otomatis”')
      expect(w.find('[data-testid="policy-zero-window"]').exists()).toBe(false)

      await w.get('[data-testid="policy-before"]').setValue('0')
      expect(w.find('[data-testid="policy-zero-window"]').exists()).toBe(false)
      await w.get('[data-testid="policy-after"]').setValue('0')
      expect(w.get('[data-testid="policy-zero-window"]').text()).toContain(
        'Pemeriksaan berkala bisa melewatkan saat itu',
      )
      expect(w.findAll('form')[0].element.checkValidity()).toBe(true)
      await w.findAll('form')[0].trigger('submit')
      expect(api.saveSessionOpeningPolicy).toHaveBeenCalledWith({
        ...session,
        auto_open_minutes_before: 0,
        auto_open_minutes_after: 0,
      })
    } finally {
      w.unmount()
    }
  })
})
