import { fileURLToPath } from 'node:url'
import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'

const configDir = fileURLToPath(new URL('.', import.meta.url))

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, configDir, 'SEM_API_TARGET')
  const target = process.env.SEM_API_TARGET || env.SEM_API_TARGET || 'http://127.0.0.1:8000'
  // Preserve the browser Host for the API's same-origin check on admin writes.
  const proxy = { '/api/v1': { target, changeOrigin: false } }

  return {
    plugins: [vue()],
    server: { proxy },
    preview: { proxy },
  }
})
