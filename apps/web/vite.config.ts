import { readFileSync } from 'node:fs'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// Opt-in local production-artifact acceptance. Use the exact policy from
// the deployed origin candidate rather than maintaining a second CSP.
const strictCsp = process.env.PRESENSI_E2E_PRODUCTION_CSP === '1'
function candidatePolicy(): string {
  const origin = readFileSync(
    new URL('../../infra/deployment/nginx/web-origin.conf', import.meta.url),
    'utf8',
  )
  const policies = [
    ...origin.matchAll(/add_header Content-Security-Policy-Report-Only "([^"]+)" always;/g),
  ]
  if (policies.length !== 1) throw new Error('Expected exactly one CSP candidate')
  return policies[0][1]
}

export default defineConfig({
  plugins: [vue()],
  preview: strictCsp
    ? {
        host: '127.0.0.1',
        strictPort: true,
        headers: { 'Content-Security-Policy': candidatePolicy() },
      }
    : undefined,
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': {
        target: process.env.API_PROXY_TARGET ?? 'http://127.0.0.1:8000',
        changeOrigin: true,
        ws: true,
      },
    },
  },
})
