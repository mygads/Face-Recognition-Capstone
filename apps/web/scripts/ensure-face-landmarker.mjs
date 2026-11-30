import { createHash } from 'node:crypto'
import { mkdir, mkdtemp, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const modelUrl =
  'https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task'
const expectedSize = 3_758_596
const expectedSha256 = '64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff'
const scriptDirectory = dirname(fileURLToPath(import.meta.url))
const targetPath = resolve(scriptDirectory, '../public/models/face_landmarker.task')
const allowMissingDevModel = process.argv.includes('--allow-missing') && !process.env.CI

function isExpectedModel(bytes) {
  return (
    bytes.byteLength === expectedSize &&
    createHash('sha256').update(bytes).digest('hex') === expectedSha256
  )
}

let existing
try {
  existing = await readFile(targetPath)
} catch (error) {
  // Only absence is an acceptable dev fallback, not unreadable/corrupt assets.
  if (error.code !== 'ENOENT') throw error
}
if (existing && isExpectedModel(existing)) {
  console.log('Face Landmarker model sudah tersedia secara lokal.')
  process.exit(0)
}

console.log('Mengunduh model Face Landmarker 478 titik dari Google AI Edge…')
let model
try {
  const downloadTimeoutMs = allowMissingDevModel && existing === undefined ? 10_000 : 90_000
  const response = await fetch(modelUrl, { signal: AbortSignal.timeout(downloadTimeoutMs) })
  if (!response.ok) {
    throw new Error('Model Face Landmarker tidak dapat diunduh (HTTP ' + response.status + ').')
  }
  model = Buffer.from(await response.arrayBuffer())
} catch (error) {
  if (!allowMissingDevModel || existing !== undefined) throw error
  console.warn('Model Face Landmarker belum tersedia; Vite berjalan tanpa overlay mesh wajah.')
  process.exit(0)
}
if (!isExpectedModel(model)) {
  throw new Error('Ukuran atau checksum model Face Landmarker tidak sesuai.')
}

await mkdir(dirname(targetPath), { recursive: true })
// npm dev/build can start together on a clean checkout. Use separate staging
// paths and only publish the completed, checksum-verified asset.
const temporaryDirectory = await mkdtemp(resolve(dirname(targetPath), '.face-model-'))
try {
  const temporaryPath = resolve(temporaryDirectory, 'face_landmarker.task')
  await writeFile(temporaryPath, model)
  await rename(temporaryPath, targetPath)
} finally {
  await rm(temporaryDirectory, { recursive: true, force: true })
}
console.log('Model Face Landmarker siap (' + model.byteLength.toLocaleString() + ' byte).')
