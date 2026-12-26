import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { pathToFileURL } from 'node:url'

globalThis.localStorage = {getItem: () => null, setItem(){}, removeItem(){}}
const result = await build({
  stdin: {contents: 'export { api, ApiError } from "./src/api.js"; export {riskState, riskMessage, updateRisk} from "./src/composables/riskState.js"', resolveDir:new URL('..', import.meta.url).pathname},
  bundle:true, format:'esm', platform:'node', write:false, logLevel:'silent',
  plugins:[{name:'runtime-vue',setup(b){
    b.onResolve({filter:/^vue$/},()=>({path:new URL('../node_modules/vue/index.mjs',import.meta.url).pathname,external:true}))
  }}],
})
const dir = mkdtempSync(tmpdir() + '/teaching-api-')
let mod
try {
  writeFileSync(dir + '/api.mjs', result.outputFiles[0].text)
  mod = await import(pathToFileURL(dir + '/api.mjs'))
} finally {rmSync(dir,{recursive:true})}

test('真实 API 客户端展示全部拒绝信封，零秒不被改成一分钟', async () => {
  for (const reason of ['serial_busy','prefetch_disabled','warmup','banned','rate_limited','quota_min','quota_hour','quota_day']) {
    globalThis.fetch = async () => ({status:429, text:async()=>JSON.stringify({success:false,message:'正常字号提示',data:{reason,left_sec:0}})})
    await assert.rejects(mod.api.catalogCli(), error => {
      assert.equal(error.code, reason)
      assert.equal(error.status, 429)
      assert.equal(error.data.left_sec, 0)
      return true
    })
    assert.equal(mod.riskState.left_sec,0)
    assert.match(mod.riskMessage(), /正常字号提示/)
    if (['serial_busy','prefetch_disabled','warmup'].includes(reason)) assert.equal(mod.riskState.blocked,false)
  }
})
test('排队提示倒计时只本地清除，成功后不遗留队列拒绝', async () => {
  let fetches = 0
  globalThis.fetch = async () => {fetches++;return {status:200,text:async()=>JSON.stringify({success:true,data:{available:true}})}}
  mod.updateRisk({blocked:false,reason:'serial_busy',reason_text:'排队中',left_sec:0,scope:'request'})
  const data = await mod.api.catalogCli()
  assert.equal(data.available,true)
  assert.equal(mod.riskMessage(),'')
  assert.equal(fetches,1)
})
test('低优先级子额度拒绝不冻结用户点击', async () => {
  globalThis.fetch = async () => ({status:429,text:async()=>JSON.stringify({success:false,message:'子额度用完',data:{reason:'quota_hour',scope:'priority',left_sec:12}})})
  await assert.rejects(mod.api.catalogCli())
  assert.equal(mod.riskState.blocked,false)
  assert.equal(mod.riskState.left_sec,12)
  assert.match(mod.riskMessage(),/子额度用完/)
})
