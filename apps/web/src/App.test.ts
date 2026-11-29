import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { afterEach, describe, expect, it } from 'vitest'
import { createMemoryHistory } from 'vue-router'
import App from './App.vue'
import { createAppRouter } from './router'

async function mountAt(path: string) {
  const router = createAppRouter(createMemoryHistory())
  await router.push(path)
  const wrapper = mount(App, { global: { plugins: [createPinia(), router] } })
  await router.isReady()
  await flushPromises()
  return wrapper
}

afterEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('data-theme')
})

describe('application shell', () => {
  it('opens the authenticated layout with its navigation and page header', async () => {
    const wrapper = await mountAt('/app/dashboard')

    expect(wrapper.find('[data-testid="app-shell"]').exists()).toBe(true)
    expect(wrapper.find('[aria-label="Navigasi utama"]').exists()).toBe(true)
    expect(wrapper.find('.app-topbar__breadcrumb-item--current').exists()).toBe(true)
    expect(wrapper.find('[data-testid="dashboard-page"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('opens the auth layout on the login route', async () => {
    const wrapper = await mountAt('/auth/login')

    expect(wrapper.find('[data-testid="auth-layout"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('Portal Khusus Staf')
    wrapper.unmount()
  })

  it('ignores an old dark preference and shows no theme control', async () => {
    localStorage.setItem('presensi.theme', 'dark')
    const wrapper = await mountAt('/app/dashboard')

    expect(wrapper.find('[data-testid="theme-toggle"]').exists()).toBe(false)
    expect(document.documentElement.dataset.theme).not.toBe('dark')
    wrapper.unmount()
  })
})
