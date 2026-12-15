import { mount } from '@vue/test-utils'
import { defineComponent, h, nextTick, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { getSourceFrame, preferDomFaceMesh, useFaceLandmarks } from './useFaceLandmarks'

const dom = vi.hoisted(() => ({ createDomFaceLandmarker: vi.fn() }))
vi.mock('../utils/domFaceLandmarker', () => dom)

describe('mobile mesh engine selection', () => {
  it('chooses DOM CPU for iPhone, iPad and Safari, not Chromium or Android', () => {
    expect(preferDomFaceMesh('Mozilla/5.0 (iPhone) AppleWebKit Mobile Safari', 'iPhone', 5)).toBe(
      true,
    )
    expect(preferDomFaceMesh('Mozilla/5.0 (iPhone) AppleWebKit CriOS Mobile', 'iPhone', 5)).toBe(
      true,
    )
    expect(preferDomFaceMesh('Mozilla/5.0 (Macintosh) AppleWebKit', 'MacIntel', 5)).toBe(true)
    expect(preferDomFaceMesh('Mozilla/5.0 AppleWebKit Version/26 Safari', 'MacIntel', 0)).toBe(true)
    expect(preferDomFaceMesh('Mozilla/5.0 AppleWebKit Chrome Safari', 'Win32', 0)).toBe(false)
    expect(preferDomFaceMesh('Mozilla/5.0 Android AppleWebKit Chrome Safari', 'Linux', 5)).toBe(
      false,
    )
  })
})

describe('getSourceFrame', () => {
  it('accepts decoded MJPEG image frames while the stream request is still open', () => {
    const image = {
      complete: false,
      naturalWidth: 640,
      naturalHeight: 480,
    } as HTMLImageElement

    expect(getSourceFrame(image)).toEqual({ ready: true, width: 640, height: 480 })
  })

  it('waits until an image has usable intrinsic dimensions', () => {
    const image = {
      complete: false,
      naturalWidth: 0,
      naturalHeight: 0,
    } as HTMLImageElement

    expect(getSourceFrame(image)).toEqual({ ready: false, width: 0, height: 0 })
  })
})

describe('visual worker lifecycle', () => {
  const source = () => ({ naturalWidth: 320, naturalHeight: 240 }) as HTMLImageElement
  const workers: MockWorker[] = []
  const mesh = [{ x: 0.3, y: 0.2, width: 0.4, height: 0.4 }]
  const bitmap = () => ({ close: vi.fn() }) as unknown as ImageBitmap
  const createBitmap = vi.fn()
  let cleanup: (() => void) | undefined
  let visibility = false

  class MockWorker extends EventTarget {
    postMessage = vi.fn()
    terminate = vi.fn()
    constructor() {
      super()
      workers.push(this)
    }

    ready() {
      this.dispatchEvent(new MessageEvent('message', { data: { type: 'ready', delegate: 'CPU' } }))
    }

    result() {
      this.dispatchEvent(
        new MessageEvent('message', {
          data: {
            type: 'result',
            faces: mesh,
            width: 320,
            height: 240,
            inferenceMs: 12,
            delegate: 'CPU',
          },
        }),
      )
    }
  }

  beforeEach(() => {
    vi.useFakeTimers()
    visibility = false
    vi.spyOn(document, 'hidden', 'get').mockImplementation(() => visibility)
    workers.length = 0
    dom.createDomFaceLandmarker.mockReset()
    createBitmap.mockReset().mockImplementation(async () => bitmap())
    vi.stubGlobal('createImageBitmap', createBitmap)
    vi.stubGlobal('Worker', MockWorker)
  })

  afterEach(() => {
    cleanup?.()
    cleanup = undefined
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  function setup() {
    const image = ref<HTMLImageElement | null>(source())
    const enabled = ref(true)
    let output!: ReturnType<typeof useFaceLandmarks<HTMLImageElement>>
    const wrapper = mount(
      defineComponent({
        setup() {
          output = useFaceLandmarks(image, enabled)
          return () => h('div')
        },
      }),
    )
    cleanup = () => wrapper.unmount()
    return { ...output, image, enabled }
  }

  function setHidden(hidden: boolean) {
    visibility = hidden
    document.dispatchEvent(new Event('visibilitychange'))
  }

  it('runs Apple mobile mesh without a worker or video bitmap, and cleans up on background', async () => {
    vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(
      'Mozilla/5.0 (iPhone) AppleWebKit Mobile Safari',
    )
    const runner = {
      detect: vi.fn(() => ({ faces: mesh, width: 320, height: 240 })),
      close: vi.fn(),
    }
    const nextRunner = {
      detect: vi.fn(() => ({ faces: mesh, width: 320, height: 240 })),
      close: vi.fn(),
    }
    dom.createDomFaceLandmarker.mockResolvedValueOnce(runner).mockResolvedValueOnce(nextRunner)
    const output = setup()
    await vi.dynamicImportSettled()
    expect(output.state.value).toBe('ready')
    expect(workers).toHaveLength(0)
    expect(output.delegate.value).toBe('CPU')
    await vi.advanceTimersByTimeAsync(249)
    expect(runner.detect).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(output.faces.value).toEqual(mesh)
    expect(output.frameSize.value).toEqual({ width: 320, height: 240 })
    expect(createBitmap).not.toHaveBeenCalled()
    setHidden(true)
    expect(runner.close).toHaveBeenCalledOnce()
    expect(output.faces.value).toEqual([])
    await vi.advanceTimersByTimeAsync(1000)
    expect(runner.detect).toHaveBeenCalledOnce()
    setHidden(false)
    await vi.dynamicImportSettled()
    await vi.advanceTimersByTimeAsync(250)
    expect(nextRunner.detect).toHaveBeenCalledOnce()
    output.enabled.value = false
    await nextTick()
    expect(nextRunner.close).toHaveBeenCalledOnce()
    expect(output.state.value).toBe('idle')
    await vi.advanceTimersByTimeAsync(1000)
    expect(nextRunner.detect).toHaveBeenCalledOnce()
  })

  it('closes an Apple mesh initialized after the source was stopped', async () => {
    vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('iPad AppleWebKit')
    const runner = { detect: vi.fn(), close: vi.fn() }
    let resolve!: (value: typeof runner) => void
    dom.createDomFaceLandmarker.mockImplementationOnce(
      () =>
        new Promise<typeof runner>((r) => {
          resolve = r
        }),
    )
    const output = setup()
    await vi.dynamicImportSettled()
    expect(dom.createDomFaceLandmarker).toHaveBeenCalledOnce()
    output.enabled.value = false
    await nextTick()
    expect(dom.createDomFaceLandmarker.mock.calls[0][0].aborted).toBe(true)
    resolve(runner)
    await vi.advanceTimersByTimeAsync(0)
    expect(runner.close).toHaveBeenCalledOnce()
    expect(output.state.value).toBe('idle')
    expect(runner.detect).not.toHaveBeenCalled()
  })

  it('keeps Apple camera usable when local inference fails and retries only the mesh', async () => {
    vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('iPhone AppleWebKit')
    const runner = {
      detect: vi.fn(() => {
        throw new Error('context lost')
      }),
      close: vi.fn(),
    }
    const nextRunner = {
      detect: vi.fn(() => ({ faces: mesh, width: 320, height: 240 })),
      close: vi.fn(),
    }
    dom.createDomFaceLandmarker.mockResolvedValueOnce(runner).mockResolvedValueOnce(nextRunner)
    const output = setup()
    await vi.dynamicImportSettled()
    await vi.advanceTimersByTimeAsync(250)
    expect(output.state.value).toBe('unavailable')
    expect(runner.close).toHaveBeenCalledOnce()
    expect(output.enabled.value).toBe(true)
    expect(output.faces.value).toEqual([])
    output.retry()
    await vi.dynamicImportSettled()
    await vi.advanceTimersByTimeAsync(250)
    expect(output.state.value).toBe('ready')
    expect(output.faces.value).toEqual(mesh)
    expect(workers).toHaveLength(0)
  })

  it('does not leave a worker stuck loading forever', async () => {
    const output = setup()
    expect(output.state.value).toBe('loading')
    await vi.advanceTimersByTimeAsync(31_000)
    expect(output.state.value).toBe('unavailable')
    expect(output.errorMessage.value).toMatch(/terlalu lama/)
    expect(workers[0]?.terminate).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
    expect(createBitmap).not.toHaveBeenCalled()
  })

  it('falls back once to CPU after GPU frame failure without reopening the webcam', async () => {
    const output = setup()
    await vi.dynamicImportSettled()
    workers[0]?.dispatchEvent(
      new MessageEvent('message', { data: { type: 'ready', delegate: 'GPU' } }),
    )
    await vi.advanceTimersByTimeAsync(70)
    workers[0]?.dispatchEvent(new Event('error'))
    await vi.dynamicImportSettled()
    expect(workers[0]?.terminate).toHaveBeenCalledOnce()
    expect(workers[1]?.postMessage).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'initialize', preferCpu: true }),
    )
    workers[1]?.ready()
    workers[1]?.dispatchEvent(new Event('error'))
    expect(output.state.value).toBe('unavailable')
    expect(workers).toHaveLength(2)
  })

  it('drops the last overlay and stops polling after a frame timeout', async () => {
    const output = setup()
    await vi.dynamicImportSettled()
    workers[0]?.ready()
    await vi.advanceTimersByTimeAsync(70)
    workers[0]?.result()
    expect(output.faces.value).toEqual(mesh)
    await vi.advanceTimersByTimeAsync(6_000)
    expect(output.state.value).toBe('unavailable')
    expect(output.faces.value).toEqual([])
    expect(output.delegate.value).toBeNull()
    expect(createBitmap).toHaveBeenCalledTimes(2)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('does not resurface a result from before a tab was hidden', async () => {
    const output = setup()
    await vi.dynamicImportSettled()
    workers[0]?.ready()
    await vi.advanceTimersByTimeAsync(70)
    setHidden(true)
    workers[0]?.result()
    expect(output.faces.value).toEqual([])
    await vi.advanceTimersByTimeAsync(5_000)
    expect(createBitmap).toHaveBeenCalledOnce()
    setHidden(false)
    expect(workers).toHaveLength(2)
    await vi.dynamicImportSettled()
    workers[1]?.ready()
    await vi.advanceTimersByTimeAsync(70)
    workers[1]?.result()
    expect(output.faces.value).toEqual(mesh)
  })

  it('starts no worker when mounted hidden', () => {
    setHidden(true)
    const output = setup()
    expect(workers).toHaveLength(0)
    expect(output.state.value).toBe('idle')
    setHidden(false)
    expect(workers).toHaveLength(1)
  })

  it('starts in automatic mode and retries a failed overlay once on CPU by request', async () => {
    const output = setup()
    await vi.dynamicImportSettled()
    expect(workers[0]?.postMessage).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'initialize', preferCpu: false }),
    )
    workers[0]?.dispatchEvent(new Event('error'))
    expect(output.state.value).toBe('unavailable')
    expect(workers[0]?.terminate).toHaveBeenCalledOnce()
    output.retry()
    output.retry()
    expect(workers).toHaveLength(2)
    await vi.dynamicImportSettled()
    expect(workers[1]?.postMessage).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'initialize', preferCpu: true }),
    )
    await vi.dynamicImportSettled()
    workers[1]?.ready()
    await vi.advanceTimersByTimeAsync(70)
    workers[1]?.result()
    expect(output.delegate.value).toBe('CPU')
    expect(output.faces.value).toEqual(mesh)
  })

  it('closes a rejected transfer and clears both timers and diagnostics', async () => {
    const bad = bitmap()
    createBitmap.mockResolvedValueOnce(bad)
    const output = setup()
    await vi.dynamicImportSettled()
    workers[0]?.postMessage.mockImplementationOnce(() => {
      throw new Error('transfer rejected')
    })
    workers[0]?.ready()
    await vi.advanceTimersByTimeAsync(70)
    expect(bad.close).toHaveBeenCalledOnce()
    expect(output.state.value).toBe('unavailable')
    expect(output.faces.value).toEqual([])
    expect(vi.getTimerCount()).toBe(0)
  })

  it('does not initialize a worker disabled before its model asset URLs resolve', async () => {
    const output = setup()
    output.enabled.value = false
    await nextTick()
    await vi.dynamicImportSettled()
    expect(workers[0]?.postMessage).not.toHaveBeenCalled()
    expect(workers[0]?.terminate).toHaveBeenCalledOnce()
    expect(output.state.value).toBe('idle')
  })

  it('releases a late bitmap without disturbing replacement work', async () => {
    let resolve!: (value: ImageBitmap) => void
    const late = bitmap()
    createBitmap.mockImplementationOnce(
      () =>
        new Promise<ImageBitmap>((r) => {
          resolve = r
        }),
    )
    const output = setup()
    await vi.dynamicImportSettled()
    workers[0]?.ready()
    await vi.advanceTimersByTimeAsync(70)
    output.image.value = source()
    await nextTick()
    await vi.dynamicImportSettled()
    workers[1]?.ready()
    await vi.advanceTimersByTimeAsync(70)
    resolve(late)
    await vi.advanceTimersByTimeAsync(150)
    expect(late.close).toHaveBeenCalledOnce()
    expect(createBitmap).toHaveBeenCalledTimes(2)
    expect(workers[0]?.postMessage).toHaveBeenCalledTimes(1)
    expect(workers[1]?.postMessage).toHaveBeenCalledTimes(2)
  })
})
