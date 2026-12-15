import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  root: '.',
  plugins: [vue()],
  build: {
    outDir: '../fnos/app/ui',
    emptyOutDir: true,
    sourcemap: false,
    assetsDir: 'assets',
  },
})
