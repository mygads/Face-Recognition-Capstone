<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import Sidebar from './Sidebar.vue'
import Topbar from './Topbar.vue'

const sidebarCollapsed = ref(false)
const mobileDrawerOpen = ref(false)
const shell = ref<HTMLElement | null>(null)
const mobileFocusable = 'a[href], button, input:not([type="hidden"]), select, textarea, [tabindex]'
const mobileViewportQuery = window.matchMedia?.('(max-width: 900px)')
const isMobileViewport = ref(mobileViewportQuery?.matches ?? window.innerWidth <= 900)

function syncViewport(query?: MediaQueryListEvent) {
  const wasMobile = isMobileViewport.value
  isMobileViewport.value =
    query?.matches ?? mobileViewportQuery?.matches ?? window.innerWidth <= 900
  if (!isMobileViewport.value) {
    mobileDrawerOpen.value = false
  } else if (!wasMobile && sidebar()?.contains(document.activeElement)) {
    void nextTick(focusMenuToggle)
  }
}

onMounted(() => mobileViewportQuery?.addEventListener('change', syncViewport))
onBeforeUnmount(() => mobileViewportQuery?.removeEventListener('change', syncViewport))

const sidebarExpanded = computed(() => {
  return isMobileViewport.value ? mobileDrawerOpen.value : !sidebarCollapsed.value
})

function sidebar(): HTMLElement | null {
  return shell.value?.querySelector<HTMLElement>('#app-sidebar') ?? null
}

function focusMenuToggle(): void {
  shell.value?.querySelector<HTMLElement>('.app-topbar__icon-button')?.focus()
}

async function toggleSidebar() {
  if (isMobileViewport.value) {
    if (mobileDrawerOpen.value) {
      await dismissMobileDrawer()
    } else {
      mobileDrawerOpen.value = true
      await nextTick()
      sidebar()?.querySelector<HTMLElement>('.app-sidebar__brand')?.focus()
    }
    return
  }

  sidebarCollapsed.value = !sidebarCollapsed.value
}

async function onMobileNavigation(): Promise<void> {
  if (!mobileDrawerOpen.value) return
  mobileDrawerOpen.value = false
  // The workspace is inert until Vue applies the closed state.
  await nextTick()
  shell.value?.querySelector<HTMLElement>('#main-content')?.focus()
}

async function dismissMobileDrawer(): Promise<void> {
  if (!mobileDrawerOpen.value) return
  mobileDrawerOpen.value = false
  await nextTick()
  focusMenuToggle()
}

function handleDrawerKeyboard(event: KeyboardEvent): void {
  if (!mobileDrawerOpen.value || event.defaultPrevented) return
  if (event.key === 'Escape') {
    event.preventDefault()
    void dismissMobileDrawer()
    return
  }
  if (event.key !== 'Tab') return

  const focusable = [...(sidebar()?.querySelectorAll<HTMLElement>(mobileFocusable) ?? [])].filter(
    (el) =>
      el.tabIndex >= 0 &&
      !el.matches(':disabled') &&
      !el.closest('[inert], [hidden], [aria-hidden="true"]') &&
      el.getClientRects().length > 0 &&
      getComputedStyle(el).visibility !== 'hidden',
  )
  const first = focusable[0]
  const last = focusable.at(-1)
  const active = document.activeElement
  if (!first || !last) {
    event.preventDefault()
    sidebar()?.focus()
  } else if (
    !focusable.includes(active as HTMLElement) ||
    (event.shiftKey ? active === first : active === last)
  ) {
    event.preventDefault()
    ;(event.shiftKey ? last : first).focus()
  }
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
    @keydown="handleDrawerKeyboard"
  >
    <Sidebar
      :collapsed="sidebarCollapsed && !isMobileViewport"
      :mobile-open="mobileDrawerOpen"
      :inert="isMobileViewport && !mobileDrawerOpen"
      :role="mobileDrawerOpen ? 'dialog' : undefined"
      :aria-modal="mobileDrawerOpen ? true : undefined"
      :aria-label="mobileDrawerOpen ? 'Menu navigasi' : undefined"
      :tabindex="mobileDrawerOpen ? -1 : undefined"
      @expand="sidebarCollapsed = false"
      @navigate="onMobileNavigation"
    />

    <button
      v-if="mobileDrawerOpen"
      class="app-shell__backdrop"
      type="button"
      aria-label="Tutup navigasi"
      tabindex="-1"
      @click="dismissMobileDrawer"
    />

    <div class="app-shell__workspace" :inert="mobileDrawerOpen">
      <Topbar :sidebar-expanded="sidebarExpanded" @toggle-sidebar="toggleSidebar" />

      <main id="main-content" class="app-shell__main" tabindex="-1">
        <RouterView />
      </main>
    </div>
  </div>
</template>
