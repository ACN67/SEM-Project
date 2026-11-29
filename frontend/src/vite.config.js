import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const proxy = {
  '/api/v1': { target: process.env.SEM_API_TARGET || 'http://127.0.0.1:8000', changeOrigin: true },
}

export default defineConfig({
  plugins: [vue()],
  server: { proxy },
  preview: { proxy },
})
