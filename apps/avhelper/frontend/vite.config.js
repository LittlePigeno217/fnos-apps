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
    // 老 WebView（飞牛内置浏览器）兼容：向下编译到 ES2015
    target: 'es2015',
    cssTarget: 'es2015',
    // 单文件内联脚本必须是经典脚本：用 IIFE 输出，杜绝产物末尾出现
    // `export default ...` 导致 `<script>` 抛 "Unexpected token 'export'" 白屏。
    rollupOptions: {
      output: {
        format: 'iife',
      },
    },
  },
})
