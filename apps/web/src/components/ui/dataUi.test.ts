import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import UiDataTable from './UiDataTable.vue'
import UiDrawer from './UiDrawer.vue'
import UiModal from './UiModal.vue'
import UiPagination from './UiPagination.vue'
import UiRowAction from './UiRowAction.vue'

describe('shared data UI', () => {
  it('preserves native table semantics and labels the keyboard-scroll region', () => {
    const wrapper = mount(UiDataTable, {
      props: { caption: 'Daftar siswa', busy: true, tableTestId: 'siswa' },
      slots: {
        default:
          '<thead><tr><th scope="col">Nama</th></tr></thead><tbody><tr><td>Siswa Contoh</td></tr></tbody>',
      },
    })
    expect(wrapper.attributes('role')).toBe('region')
    expect(wrapper.attributes('tabindex')).toBe('0')
    expect(wrapper.attributes('aria-busy')).toBe('true')
    expect(wrapper.get('table[data-testid="siswa"] caption').text()).toBe('Daftar siswa')
    expect(wrapper.get('th[scope="col"]').text()).toBe('Nama')
    expect(wrapper.get('td').text()).toBe('Siswa Contoh')
  })

  it('renders the mobile scroll hint only for tables that opt into it', async () => {
    const wrapper = mount(UiDataTable, { props: { caption: 'Daftar siswa' } })
    expect(wrapper.find('.st-datatable__mobile-hint').exists()).toBe(false)
    const mobileScrollHint = 'Geser tabel ke samping.'
    await wrapper.setProps({ mobileScrollHint })
    expect(wrapper.get('.st-datatable__mobile-hint').text()).toBe(mobileScrollHint)
    expect(wrapper.attributes('aria-label')).toBe('Daftar siswa')
    expect(wrapper.get('caption').text()).toBe('Daftar siswa')
  })

  it('paginates with a visible range, accessible current page and real boundary guards', async () => {
    const wrapper = mount(UiPagination, {
      props: { page: 3, totalPages: 3, total: 47, pageSize: 20, label: 'siswa' },
    })
    expect(wrapper.get('[role="status"]').text()).toContain('41–47 dari 47 siswa')
    expect(wrapper.get('[aria-current="page"]').text()).toBe('3')
    const next = wrapper.findAll('button').find((button) => button.text() === 'Berikutnya')
    expect(next?.attributes('disabled')).toBeDefined()
    await wrapper.get('[aria-current="page"]').trigger('click')
    expect(wrapper.emitted('update:page')).toBeUndefined()
    await wrapper.get('[aria-label="Halaman 2"]').trigger('click')
    expect(wrapper.emitted('update:page')).toEqual([[2]])
    await wrapper.setProps({ total: 0, totalPages: 1, page: 1 })
    expect(wrapper.text()).toContain('0 siswa')
    expect(wrapper.find('button').exists()).toBe(false)
  })

  it('uses a decorative SVG with a visible text label and matching title', async () => {
    const wrapper = mount(UiRowAction, {
      props: { icon: 'delete', title: 'Hapus data siswa', danger: true },
      slots: { default: 'Hapus' },
    })
    expect(wrapper.get('button').text()).toBe('Hapus')
    expect(wrapper.get('button').attributes('title')).toBe('Hapus data siswa')
    expect(wrapper.get('svg').attributes('aria-hidden')).toBe('true')
    await wrapper.setProps({ disabled: true })
    expect(wrapper.get('button').attributes('disabled')).toBeDefined()
  })

  it('gives an alert dialog a name, takes focus, and restores focus on dismissal', () => {
    const trigger = document.createElement('button')
    document.body.append(trigger)
    trigger.focus()
    const wrapper = mount(UiModal, {
      attachTo: document.body,
      props: { title: 'Hapus data?', alert: true },
      slots: { default: 'Tindakan memerlukan konfirmasi.' },
    })
    try {
      expect(wrapper.attributes('role')).toBe('alertdialog')
      expect(wrapper.get('h2').attributes('id')).toBe(wrapper.attributes('aria-labelledby'))
      expect(document.activeElement).toBe(wrapper.get('.st-modal__box').element)
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
      expect(wrapper.emitted('close')).toHaveLength(1)
    } finally {
      wrapper.unmount()
      expect(document.activeElement).toBe(trigger)
      trigger.remove()
    }
  })

  it('keeps Tab in the drawer, closes only the top dialog, and restores the triggering controls', () => {
    const opener = document.createElement('button')
    document.body.append(opener)
    opener.focus()
    const drawer = mount(UiDrawer, {
      attachTo: document.body,
      props: { title: 'Kelola akun', subtitle: 'Nama staf' },
      slots: { default: '<button type="button" id="open-confirmation">Lanjutkan</button>' },
    })
    const drawerPanel = drawer.get('.st-drawer__panel').element
    const first = drawer.get<HTMLButtonElement>('.st-drawer__close').element
    const last = drawer.get<HTMLButtonElement>('#open-confirmation').element
    for (const control of [first, last]) {
      vi.spyOn(control, 'getClientRects').mockReturnValue([new DOMRect()] as unknown as DOMRectList)
    }
    try {
      expect(drawer.attributes('aria-describedby')).toBe(
        drawer.get('.st-drawer__subtitle').attributes('id'),
      )
      expect(document.activeElement).toBe(drawerPanel)
      const press = (key: string, shiftKey = false) =>
        window.dispatchEvent(new KeyboardEvent('keydown', { key, shiftKey, cancelable: true }))
      press('Tab')
      expect(document.activeElement).toBe(first)
      press('Tab', true)
      expect(document.activeElement).toBe(last)
      opener.focus()
      expect(document.activeElement).toBe(drawerPanel)
      last.focus()
      const confirmation = mount(UiModal, {
        attachTo: document.body,
        props: { title: 'Lanjutkan?', alert: true },
      })
      try {
        press('Escape')
        expect(confirmation.emitted('close')).toHaveLength(1)
        expect(drawer.emitted('close')).toBeUndefined()
      } finally {
        confirmation.unmount()
      }
      expect(document.activeElement).toBe(last)
      press('Escape')
      expect(drawer.emitted('close')).toHaveLength(1)
    } finally {
      drawer.unmount()
      expect(document.activeElement).toBe(opener)
      opener.remove()
    }
  })
})
