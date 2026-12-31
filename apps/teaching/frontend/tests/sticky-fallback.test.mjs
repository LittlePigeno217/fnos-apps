import assert from 'node:assert/strict'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const src = resolve(here, '../src')
const STICKY_CLASSES = new Set(['sticky-bar', 'section-nav', 'mng-batch-bar', 'filters'])

function walk(dir) {
  const out = []
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) out.push(...walk(p))
    else if (p.endsWith('.vue')) out.push(p)
  }
  return out
}

test('公共吸顶兜底模块已安装到 main.js', () => {
  const main = readFileSync(join(src, 'main.js'), 'utf8')
  assert.match(main, /installStickyFallback/)
  assert.match(main, /use\(installStickyFallback\)/)
})

test('全站裸 sticky 位点均挂 v-sticky-fallback', () => {
  let anchored = 0
  for (const file of walk(src)) {
    const text = readFileSync(file, 'utf8')
    const re = /<([a-z][\w-]*)([^>]*?)>/g
    let m
    while ((m = re.exec(text))) {
      const attrs = m[2]
      const cls = attrs.match(/\bclass="([^"]*)"/)
      const tokens = new Set((cls?.[1] || '').split(/\s+/))
      const isSticky = [...STICKY_CLASSES].some((c) => tokens.has(c)) || attrs.includes('data-savebar')
      if (!isSticky) continue
      const line = text.slice(0, m.index).split('\n').length
      assert.ok(attrs.includes('v-sticky-fallback'), `${file}:${line} 吸顶元素缺少 v-sticky-fallback: <${m[1]}>`)
      anchored++
    }
  }
  assert.ok(anchored >= 12, `覆盖位点过少：${anchored}`)
})
