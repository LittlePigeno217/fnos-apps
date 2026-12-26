import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { parse } from '@vue/compiler-sfc'

const { descriptor } = parse(
  readFileSync(new URL('../src/components/CatPopover.vue', import.meta.url), 'utf8'),
)
const src = descriptor.script.content.replace('export function computePopoverPosition', 'function computePopoverPosition')
const computePopoverPosition = new Function(`${src}\nreturn computePopoverPosition`)()

test('360 窄屏左右钳制在 8px 边距内，宽度不超过视口减两边距', () => {
  const right = computePopoverPosition({
    rect: { left: 320, top: 100, bottom: 132, right: 380 },
    vw: 360,
    vh: 640,
  })
  assert.equal(right.width, 344)
  assert.equal(right.left, 8)

  const left = computePopoverPosition({
    rect: { left: -30, top: 100, bottom: 132, right: 30 },
    vw: 360,
    vh: 640,
  })
  assert.equal(left.left, 8)

  const mid = computePopoverPosition({
    rect: { left: 40, top: 100, bottom: 132, right: 100 },
    vw: 480,
    vh: 640,
  })
  assert.equal(mid.left, 40)
  assert.equal(mid.width, 420)
  assert.equal(mid.placement, 'below')
})

test('下方空间不足时上翻，且不越过底部页签安全距', () => {
  const pos = computePopoverPosition({
    rect: { left: 100, top: 610, bottom: 644, right: 180 },
    vw: 390,
    vh: 768,
    tabbarH: 56,
    safeB: 0,
  })
  assert.equal(pos.placement, 'above')
  assert.ok(pos.top < 610)
  assert.ok(pos.top >= 8)
  assert.ok(pos.top + pos.maxHeight <= pos.bottomLimit)
  assert.equal(pos.bottomLimit, 768 - 56 - 0 - 8)
})

test('上翻后按实际高度贴按钮上方，不超出顶部安全距', () => {
  const pos = computePopoverPosition({
    rect: { left: 100, top: 350, bottom: 382, right: 180 },
    vw: 390,
    vh: 420,
    tabbarH: 56,
    safeB: 0,
    measuredHeight: 120,
  })
  assert.equal(pos.placement, 'above')
  assert.equal(pos.top, 350 - 6 - 120)
  assert.ok(pos.top >= 8)
})

test('底部页签与安全区预留：下方不足且无法上翻时高度被底部边界截断', () => {
  const pos = computePopoverPosition({
    rect: { left: 10, top: 100, bottom: 120, right: 80 },
    vw: 360,
    vh: 360,
    tabbarH: 56,
    safeB: 20,
  })
  const bottomLimit = 360 - 56 - 20 - 8
  assert.equal(pos.bottomLimit, bottomLimit)
  assert.equal(pos.placement, 'below')
  assert.ok(pos.top + pos.maxHeight <= bottomLimit)
  assert.ok(pos.maxHeight >= 0)
})

test('宽屏默认 12px 边距且宽度封顶 420', () => {
  const pos = computePopoverPosition({
    rect: { left: 2000, top: 100, bottom: 132, right: 2100 },
    vw: 1920,
    vh: 1080,
  })
  assert.equal(pos.width, 420)
  assert.equal(pos.left, 1920 - 420 - 12)
})
