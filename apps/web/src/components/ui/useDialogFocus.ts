import { onMounted, onUnmounted, type Ref } from 'vue'

const selector =
  'button, a[href], input:not([type="hidden"]), select, textarea, summary, [tabindex], [contenteditable="true"]'
const layers: HTMLElement[] = []

export function useDialogFocus(
  layer: Ref<HTMLElement | null>,
  panel: Ref<HTMLElement | null>,
  close: () => void,
): void {
  let mountedLayer: HTMLElement | null = null
  let previousFocus: HTMLElement | null = null
  const isTop = (): boolean => mountedLayer !== null && layers.at(-1) === mountedLayer

  function onKey(event: KeyboardEvent): void {
    const container = panel.value
    if (!isTop() || !container || event.defaultPrevented) return
    if (event.key === 'Escape') {
      event.preventDefault()
      close()
      return
    }
    if (event.key !== 'Tab') return
    const focusable = [...container.querySelectorAll<HTMLElement>(selector)].filter(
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
      container.focus()
    } else if (
      !focusable.includes(active as HTMLElement) ||
      (event.shiftKey ? active === first : active === last)
    ) {
      event.preventDefault()
      ;(event.shiftKey ? last : first).focus()
    }
  }

  function onFocus(event: FocusEvent): void {
    const container = panel.value
    if (isTop() && container && event.target instanceof Node && !container.contains(event.target)) {
      container.focus()
    }
  }

  onMounted(() => {
    mountedLayer = layer.value
    if (!mountedLayer) return
    previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    layers.push(mountedLayer)
    panel.value?.focus()
    window.addEventListener('keydown', onKey)
    document.addEventListener('focusin', onFocus)
  })

  onUnmounted(() => {
    const shouldRestore = isTop()
    if (mountedLayer) {
      const index = layers.indexOf(mountedLayer)
      if (index >= 0) layers.splice(index, 1)
    }
    window.removeEventListener('keydown', onKey)
    document.removeEventListener('focusin', onFocus)
    if (!shouldRestore) return
    if (previousFocus?.isConnected) previousFocus.focus()
    else {
      const fallback =
        layers.at(-1)?.querySelector<HTMLElement>('[tabindex="-1"]:not(button)') ??
        document.getElementById('main-content')
      fallback?.focus()
    }
  })
}
