import type { Page } from '@playwright/test'

export const blinkWorker = `let tick=0;
function sampleFace(){
  const pts=Array.from({length:478},(_,i)=>[.4+(i%13)/100,.4+(i%17)/100])
  const h=(++tick%6===0)?0.004:0.03
  for(const [a,b,u,l] of [[33,133,159,145],[362,263,386,374]]) {
    pts[a]=[.4,.4];pts[b]=[.5,.4];pts[u]=[.45,.4];pts[l]=[.45,.4+h]
  }
  return {x:.25,y:.25,width:.5,height:.5,acceptable:true,landmarks:pts}
}`
export async function webkitBlink(page: Page) {
  // Windows WebKit has no MediaStream or canvas.captureStream. Supply the
  // same moving synthetic source as the worker test, on the DOM path.
  await page.addInitScript(() => {
    if (typeof MediaStream !== 'undefined') return
    const track = { stop() {}, addEventListener() {}, getSettings: () => ({}) }
    const stream = { getTracks: () => [track], getVideoTracks: () => [track] }
    Object.defineProperty(navigator, 'mediaDevices', {
      value: { getUserMedia: async () => stream, enumerateDevices: async () => [] },
    })
    Object.defineProperties(HTMLVideoElement.prototype, {
      srcObject: { writable: true, value: null },
      videoWidth: { get: () => 640 },
      videoHeight: { get: () => 480 },
      readyState: { get: () => 4 },
      currentTime: { get: () => performance.now() / 1000 },
      play: { value: async () => undefined },
    })
    const draw = CanvasRenderingContext2D.prototype.drawImage
    CanvasRenderingContext2D.prototype.drawImage = function (
      this: CanvasRenderingContext2D,
      ...args: unknown[]
    ) {
      if (!(args[0] instanceof HTMLVideoElement)) return Reflect.apply(draw, this, args)
      this.fillStyle = 'hsl(' + (Math.floor(performance.now() / 5) % 360) + ',80%,50%)'
      this.fillRect(0, 0, this.canvas.width, this.canvas.height)
    }
  })
  await page.route(/\/domFaceLandmarker(?:-[\w-]+\.js|\.ts.*)$/, (route) =>
    route.fulfill({
      contentType: 'application/javascript',
      body: `${blinkWorker}
 export async function createDomFaceLandmarker() {
          await new Promise(r=>setTimeout(r,850));return { close(){}, detect(){return {faces:[sampleFace()],width:640,height:480}} }
        }`,
    }),
  )
}
