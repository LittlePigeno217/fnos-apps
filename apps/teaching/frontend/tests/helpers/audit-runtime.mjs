import { build } from 'esbuild'
import { readFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import { DETAIL_CACHE_KEY } from '../../src/composables/storageKeys.js'

const root = new URL('../../', import.meta.url).pathname
export const persistKey = DETAIL_CACHE_KEY
let sequence = 0
export const storage = () => {
  const values = new Map()
  return { getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) }
}
export async function runtime({ entries = [], full, quick } = {}) {
  const doc = new EventTarget()
  doc.visibilityState = 'visible'
  doc.setVisible = visible => { doc.visibilityState = visible ? 'visible' : 'hidden'; doc.dispatchEvent(new Event('visibilitychange')) }
  globalThis.document = doc
  globalThis.localStorage = storage()
  globalThis.sessionStorage = storage()
  localStorage.setItem(persistKey, JSON.stringify(entries))
  const fixture = { calls: [], full: full || (async number => ({ number, magnets: [] })),
    quick: quick || (async () => ({ hit: false })) }
  globalThis.auditFixture = fixture
  const result = await build({
    stdin: { contents: `export * from './src/composables/detailCache.js';
      export * from './src/composables/useDetailPrefetch.js';
      export * from './src/composables/riskState.js';
      export {createRenderer,h,ref,nextTick,KeepAlive} from 'vue'; export const nonce = ${++sequence};`, resolveDir: root },
    bundle: true, write: false, format: 'esm', platform: 'node', logLevel: 'silent',
    plugins: [{ name: 'audit-runtime', setup(b) {
      b.onResolve({ filter: /^vue$/ }, () => ({ path: pathToFileURL(root + 'node_modules/@vue/runtime-core/index.js').href, external: true }))
      b.onResolve({ filter: /\/api$/ }, () => ({ path: 'api', namespace: 'fixture' }))
      b.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({ contents: `const f = globalThis.auditFixture;
        export const api = {
          detail: (...args) => { f.calls.push(['full', ...args]); return f.full(...args) },
          detailQuick: (...args) => { f.calls.push(['quick', ...args]); return f.quick(...args) }
        };`, loader: 'js' }))
    } }],
  })
  const mod = await import('data:text/javascript;base64,' + Buffer.from(result.outputFiles[0].text).toString('base64'))
  return { mod, fixture, doc, local: localStorage, session: sessionStorage }
}
export function clock() {
  const old = { now: Date.now, set: globalThis.setTimeout, clear: globalThis.clearTimeout, window: globalThis.window }
  let now = 1_800_000_000_000
  let id = 0
  const timers = new Map()
  Date.now = () => now
  globalThis.setTimeout = (fn, ms = 0) => { const token = ++id; timers.set(token, { fn, at: now + ms }); return token }
  globalThis.clearTimeout = token => timers.delete(token)
  globalThis.window = { setTimeout: globalThis.setTimeout }
  return {
    advance(ms) { now += ms; for (const [token, task] of [...timers]) if (task.at <= now) { timers.delete(token); task.fn() } },
    restore() { Date.now = old.now; globalThis.setTimeout = old.set; globalThis.clearTimeout = old.clear; globalThis.window = old.window }
  }
}
export const flush = async () => { for (let i = 0; i < 30; i++) await Promise.resolve() }
export const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => {resolve = a; reject = b}); return { promise, resolve, reject } }

export function mountCards(mod, cards) {
  const observers = []
  const oldObserver = globalThis.IntersectionObserver
  globalThis.IntersectionObserver = class {
    constructor(callback) { this.callback = callback; this.nodes = new Set(); this.observed = 0; observers.push(this) }
    observe(node) { this.nodes.add(node); this.observed++ }
    unobserve(node) { this.nodes.delete(node) }
    disconnect() { this.nodes.clear() }
    enter() { this.callback([...this.nodes].map(target => ({ target, isIntersecting: true }))) }
  }
  const node = type => ({type, children: [], parent: null, isConnected: true})
  const renderer = mod.createRenderer({
    createElement: node, createText: text => node(text), createComment: node,
    setText() {}, setElementText() {}, patchProp() {},
    insert(child, parent, anchor = null) {
      if (child.parent) { const i = child.parent.children.indexOf(child); if (i >= 0) child.parent.children.splice(i, 1) }
      child.parent = parent
      const i = anchor ? parent.children.indexOf(anchor) : -1
      if (i < 0) parent.children.push(child); else parent.children.splice(i, 0, child)
    },
    remove(child) { const i = child.parent?.children.indexOf(child); if (i >= 0) child.parent.children.splice(i, 1) },
    parentNode: child => child.parent, nextSibling: child => child.parent?.children[child.parent.children.indexOf(child) + 1] || null,
  })
  const controls = cards.map(number => ({ number: mod.ref(number), shown: mod.ref(true) }))
  const Card = { props: ['control'], setup(props) {
    const { prefetchEl } = mod.useDetailPrefetch(() => props.control.number.value)
    return () => mod.h('card', { ref: prefetchEl })
  } }
  const Empty = { render: () => mod.h('empty') }
  const App = { setup: () => () => mod.h('root', controls.map((control, i) =>
    mod.h(mod.KeepAlive, { key: i }, { default: () => control.shown.value ? mod.h(Card, { control, key: 'card' }) : mod.h(Empty, {key:'empty'}) }))) }
  const app = renderer.createApp(App)
  app.mount(node('host'))
  return { controls, observers, unmount() { app.unmount(); globalThis.IntersectionObserver = oldObserver } }
}
