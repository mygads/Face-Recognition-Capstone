<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Sidebar from './Sidebar.vue'
import Topbar from './Topbar.vue'

type Theme = 'light' | 'dark'

const themeStorageKey = 'presensi.theme'
const sidebarCollapsed = ref(false)
const mobileDrawerOpen = ref(false)
const shell = ref<HTMLElement | null>(null)
const mobileViewportQuery = window.matchMedia?.('(max-width: 900px)')
const isMobileViewport = ref(mobileViewportQuery?.matches ?? window.innerWidth <= 900)

function syncViewport(query?: MediaQueryListEvent) {
  isMobileViewport.value =
    query?.matches ?? mobileViewportQuery?.matches ?? window.innerWidth <= 900
  if (!isMobileViewport.value) mobileDrawerOpen.value = false
}

onMounted(() => mobileViewportQuery?.addEventListener('change', syncViewport))
onBeforeUnmount(() => mobileViewportQuery?.removeEventListener('change', syncViewport))

function getInitialTheme(): Theme {
  try {
    const savedTheme = localStorage.getItem(themeStorageKey)
    if (savedTheme === 'light' || savedTheme === 'dark') return savedTheme
  } catch {
    // Storage may be unavailable in private browsing contexts.
  }

  return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

const theme = ref<Theme>(getInitialTheme())

watch(
  theme,
  (currentTheme) => {
    document.documentElement.dataset.theme = currentTheme
    try {
      localStorage.setItem(themeStorageKey, currentTheme)
    } catch {
      // Keep the current theme for this page even when storage is unavailable.
    }
  },
  { immediate: true },
)

const sidebarExpanded = computed(() => {
  return isMobileViewport.value ? mobileDrawerOpen.value : !sidebarCollapsed.value
})

async function toggleSidebar() {
  if (isMobileViewport.value) {
    if (mobileDrawerOpen.value) {
      dismissMobileDrawer()
    } else {
      mobileDrawerOpen.value = true
      await nextTick()
      shell.value?.querySelector<HTMLElement>('#app-sidebar .app-sidebar__brand')?.focus()
    }
    return
  }

  sidebarCollapsed.value = !sidebarCollapsed.value
}

function closeMobileDrawer() {
  mobileDrawerOpen.value = false
}

function dismissMobileDrawer() {
  if (!mobileDrawerOpen.value) return
  closeMobileDrawer()
  shell.value?.querySelector<HTMLElement>('.app-topbar__icon-button')?.focus()
}

function toggleTheme() {
  theme.value = theme.value === 'light' ? 'dark' : 'light'
}
</script>

<template>
  <div
    ref="shell"
    class="app-shell"
    :class="{
      'app-shell--sidebar-collapsed': sidebarCollapsed,
      'app-shell--drawer-open': mobileDrawerOpen,
    }"
    data-testid="app-shell"
    @keydown.esc="dismissMobileDrawer"
  >
    <Sidebar
      :collapsed="sidebarCollapsed && !isMobileViewport"
      :mobile-open="mobileDrawerOpen"
      :inert="isMobileViewport && !mobileDrawerOpen"
      @expand="sidebarCollapsed = false"
      @navigate="closeMobileDrawer"
    />

    <button
      v-if="mobileDrawerOpen"
      class="app-shell__backdrop"
      type="button"
      aria-label="Tutup navigasi"
      @click="dismissMobileDrawer"
    />

    <div class="app-shell__workspace">
      <Topbar
        :theme="theme"
        :sidebar-expanded="sidebarExpanded"
        @toggle-sidebar="toggleSidebar"
        @toggle-theme="toggleTheme"
      />

      <main id="main-content" class="app-shell__main" tabindex="-1">
        <RouterView />
      </main>
    </div>
  </div>
</template>
