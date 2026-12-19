#!/usr/bin/env node
/**
 * 把 vite 构建产物压成单文件 index.html。
 *
 * 背景：飞牛内置浏览器（手机端 WebView）在网关下加载外链 assets 经常失败，
 * 页面只剩页脚版本号。这里把 CSS / JS 全部内联，并删掉 assets 目录与
 * momo-tokens.css，让 www 下只保留一个 index.html。
 *
 * 用法（工作目录 = apps/p115assistant/frontend）：
 *   vite build && node scripts/inline-build.mjs
 */
import { readFileSync, writeFileSync, rmSync, existsSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const frontendDir = resolve(here, '..')
const outDir = resolve(frontendDir, '../fnos/app/ui')
const indexPath = join(outDir, 'index.html')

function fail(msg) {
  console.error(`[inline-build] 失败：${msg}`)
  process.exit(1)
}

if (!existsSync(indexPath)) {
  fail(`找不到构建入口文件 ${indexPath}（请先执行 vite build）`)
}

/** 解析标签里的属性（只处理双引号/单引号/无引号值）。 */
function parseAttrs(tag) {
  const attrs = {}
  const re = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g
  let m
  while ((m = re.exec(tag))) {
    const name = m[1].toLowerCase()
    if (name === 'link' || name === 'script') continue
    attrs[name] = m[2] ?? m[3] ?? m[4] ?? ''
  }
  return attrs
}

/** 读取相对 outDir 的产物文件；缺失直接报错。 */
function readAsset(href, kind) {
  const clean = href.replace(/^\.\//, '').replace(/^\//, '').split('?')[0].split('#')[0]
  const p = resolve(outDir, clean)
  if (!p.startsWith(outDir)) fail(`${kind} 路径越界：${href}`)
  if (!existsSync(p)) fail(`${kind} 文件不存在：${href}（期望 ${p}）`)
  return readFileSync(p, 'utf8')
}

function escapeCss(css) {
  return css.replace(/<\/style/gi, '<\\/style')
}

function escapeJs(js) {
  return js.replace(/<\/script/gi, '<\\/script')
}

let html = readFileSync(indexPath, 'utf8')
let cssCount = 0
let jsCount = 0

// 1) 内联所有 <link rel="stylesheet" href="...">（保持出现顺序）
html = html.replace(/<link\b[^>]*>/gi, (tag) => {
  const attrs = parseAttrs(tag)
  const rel = (attrs.rel || '').toLowerCase()
  if (rel === 'stylesheet' && attrs.href) {
    const css = readAsset(attrs.href, 'CSS')
    cssCount += 1
    return `<style>\n${escapeCss(css)}\n</style>`
  }
  // modulepreload 指向外链 chunk，单文件模式下直接丢弃
  if (rel === 'modulepreload') return ''
  return tag
})

// 2) 内联所有带 src 的 <script>（去掉 type=module / crossorigin），并挪到 body 末尾
// 经典脚本在 head 里会先于 <div id="app"> 执行，导致 mount 找不到节点、页面只剩版本号。
let inlineScript = ''
html = html.replace(/<script\b[^>]*>\s*<\/script>/gi, (tag) => {
  const attrs = parseAttrs(tag)
  if (!attrs.src) return tag
  const js = readAsset(attrs.src, 'JS')
  jsCount += 1
  inlineScript = `<script>\n${escapeJs(js)}\n</script>`
  return ''
})

// 3) 兜底：还有外链 script 说明写法超出预期，直接失败
const leftoverScript = html.match(/<script\b[^>]*\bsrc\s*=/i)
if (leftoverScript) fail(`仍有未内联的 script 外链：${leftoverScript[0]}`)

if (jsCount === 0) fail('没有找到入口 JS（<script src="./assets/index-*.js">），构建产物异常')
// Rollup iife 输出下 Vite 会把 CSS 以 style 注入代码打进 JS，产物不一定带独立 CSS 文件；
// 因此 cssCount === 0 是正常情况，不应视为构建失败。

// 内联脚本必须等 DOM 就绪后再执行
if (!inlineScript) fail('内联 JS 为空，构建产物异常')
if (html.includes('</body>')) {
  // 必须用函数式 replacer：inlineScript 里压缩代码可能含 `$&` / `$'`，
  // 作为替换字符串会被 String.replace 展开成匹配文本 `</body>`，直接写坏 JS。
  html = html.replace('</body>', () => `${inlineScript}\n  </body>`)
} else {
  html += `\n${inlineScript}\n`
}
if (!html.includes(inlineScript)) fail('内联脚本注入内容被破坏（疑似 $ 替换展开）')

// 4) 删除 assets 目录与 momo-tokens.css，www 只留单文件
for (const p of [join(outDir, 'assets'), join(outDir, 'momo-tokens.css')]) {
  if (existsSync(p)) rmSync(p, { recursive: true, force: true })
}

writeFileSync(indexPath, html, 'utf8')
console.log(
  `[inline-build] 完成：内联 ${cssCount} 个 CSS、${jsCount} 个 JS → ${indexPath}`
)
