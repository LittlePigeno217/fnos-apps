import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  base: './',
  root: '.',
  plugins: [vue()],
  build: {
    outDir: '../fnos/app/ui',
    emptyOutDir: true,
    sourcemap: false,
    assetsDir: 'assets',
    target: 'es2015',
    cssTarget: 'es2015',
    rollupOptions: { output: { format: 'iife' } },
  },
})
