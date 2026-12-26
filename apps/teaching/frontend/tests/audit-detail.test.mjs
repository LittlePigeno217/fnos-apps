import test from 'node:test'
import assert from 'node:assert/strict'
import { runtime, clock, flush, deferred, persistKey } from './helpers/audit-runtime.mjs'

test('本地过期详情点击回源一次，失败和隐藏时回退旧数据', async () => {
  const time = clock()
  try {
    const {mod,fixture,doc} = await runtime()
    mod.putDetail('OLD-1', '', {title:'旧内容',magnets:[]})
    time.advance(31 * 60000)
    assert.equal((await mod.requestDetail('OLD-1')).number,'OLD-1')
    assert.equal(fixture.calls.length,1)
    mod.putDetail('OLD-2','',{title:'可用旧内容',magnets:[]})
    time.advance(31 * 60000)
    fixture.full = async () => { throw new Error('网络失败') }
    assert.equal((await mod.requestDetail('OLD-2')).stale,true)
    assert.equal(fixture.calls.length,2)
    doc.setVisible(false)
    assert.equal((await mod.requestDetail('OLD-2')).title,'可用旧内容')
    assert.equal(fixture.calls.length,2)
  } finally { time.restore() }
})
test('后端明确 stale 可直接展示，但缺磁力的 full 不能满足带磁力请求', async () => {
  const {mod,fixture} = await runtime()
  mod.putDetail('STALE-1','',{number:'STALE-1',stale:true,magnets:[]})
  assert.equal((await mod.requestDetail('STALE-1')).stale,true)
  assert.equal(fixture.calls.length,0)
  fixture.full = async (number,mid,withMagnets) => ({number,...(withMagnets ? {magnets:[]} : {})})
  await mod.requestDetail('MAG-1','',false)
  await mod.requestDetail('MAG-1','',true)
  assert.deepEqual(fixture.calls.map(c=>c[3]),[false,true])
})
test('quick 先启动时 full 等它结束，所有同键请求单飞', async () => {
  const wait = deferred()
  const {mod,fixture} = await runtime({quick:()=>wait.promise})
  const quick = mod.requestDetailQuick('FLIGHT-1')
  const full = mod.requestDetail('FLIGHT-1')
  assert.equal(mod.requestDetail('FLIGHT-1'),full)
  await flush()
  assert.deepEqual(fixture.calls.map(c=>c[0]),['quick'])
  wait.resolve({hit:false})
  await Promise.all([quick,full,mod.requestDetailQuick('FLIGHT-1')])
  assert.deepEqual(fixture.calls.map(c=>c[0]),['quick','full'])
})
test('带磁力与不带磁力使用独立键，不错误复用在途结果', async () => {
  const wait = deferred()
  const {mod,fixture} = await runtime({full:()=>wait.promise})
  const noMagnets = mod.requestDetail('KEY-1','',false)
  const magnets = mod.requestDetail('KEY-1','',true)
  await flush()
  assert.equal(fixture.calls.length,2)
  wait.resolve({magnets:[]})
  await Promise.all([noMagnets,magnets])
})
test('quick 复用失败 full 返回 miss 而非抛出未包装异常', async () => {
  const wait = deferred()
  const {mod} = await runtime({full:()=>wait.promise})
  const full = mod.requestDetail('FAIL-1')
  const failure = assert.rejects(full,/失败/)
  const quick = mod.requestDetailQuick('FAIL-1')
  wait.reject(new Error('失败'))
  assert.equal((await quick).hit,false)
  await failure
})
test('删除缓存落盘、清除点击冷却，重载模块不复活', async () => {
  const {mod,local,fixture} = await runtime()
  await mod.requestDetail('DROP-1')
  mod.dropDetail('DROP-1')
  const persisted = JSON.parse(local.getItem(persistKey))
  assert.equal(persisted.length,0)
  await mod.requestDetail('DROP-1')
  assert.equal(fixture.calls.length,2)
  const reload = await runtime({entries:persisted})
  assert.equal(reload.mod.getDetail('DROP-1'),null)
})
test('载入裁剪为 60 条，读到七天外条目即从内存和持久化删除', async () => {
  const entries = Array.from({length:90},(_,i)=>['n:LOAD-'+i,{data:{number:'LOAD-'+i},t:Date.now(),rank:1,stamp:i}])
  const {mod,local} = await runtime({entries})
  assert.equal(mod.detailCacheSize(),60)
  const time = clock()
  try {
    mod.putDetail('EXP-1','',{title:'过期'})
    const size = mod.detailCacheSize()
    time.advance(8 * 86400000)
    assert.equal(mod.getDetail('EXP-1'),null)
    assert.equal(mod.detailCacheSize(),size-1)
    assert.equal(JSON.parse(local.getItem(persistKey)).some(([key])=>key==='n:EXP-1'),false)
  } finally {time.restore()}
})
test('quick 发起后立即切后台，实际 API 不再发送', async () => {
  const {mod,fixture,doc}=await runtime()
  const quick=mod.requestDetailQuick('QUICK-HIDE')
  doc.setVisible(false)
  assert.equal((await quick).hit,false)
  assert.equal(fixture.calls.length,0)
})
test('过期 full 缓存允许较新的 quick 更新，但新鲜 full 仍不被 quick 覆盖', async () => {
  const time=clock()
  try {
    const {mod}=await runtime({quick:async()=>({hit:true,data:{title:'更新标题',magnets:[]}})})
    mod.putDetail('QUICK-UPDATE','',{title:'旧标题',magnets:[]})
    time.advance(31 * 60000)
    await mod.requestDetailQuick('QUICK-UPDATE')
    assert.equal(mod.getDetail('QUICK-UPDATE').title,'更新标题')
    mod.putDetail('QUICK-FRESH','',{title:'完整新标题',magnets:[]})
    await mod.requestDetailQuick('QUICK-FRESH')
    assert.equal(mod.getDetail('QUICK-FRESH').title,'完整新标题')
  } finally {time.restore()}
})
