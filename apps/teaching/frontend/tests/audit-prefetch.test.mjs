import test from 'node:test'
import assert from 'node:assert/strict'
import { runtime, clock, flush, deferred, mountCards } from './helpers/audit-runtime.mjs'

test('过期本地详情仍探 quick 并回源，预热失败不消耗每日额度', async () => {
  const time = clock()
  try {
    const {mod,fixture,session} = await runtime({full:async()=>{throw new Error('网络失败')}})
    mod.riskState.mode = 'balanced'
    for(let i=0;i<13;i++) {
      await mod.warmDetail('FAIL-'+i)
      time.advance(5001)
    }
    assert.equal(fixture.calls.filter(c=>c[0]==='full').length,13)
    assert.equal(JSON.parse(session.getItem('teaching.detailPrefetch') || '{}').count || 0,0)
    fixture.full = async number => ({number,magnets:[]})
    mod.putDetail('OLD-WARM','',{title:'旧内容',magnets:[]})
    time.advance(31 * 60000)
    assert.equal(await mod.warmDetail('OLD-WARM'),true)
    assert.equal(fixture.calls.at(-1)[0],'full')
    assert.equal(JSON.parse(session.getItem('teaching.detailPrefetch')).count,1)
  } finally {time.restore()}
})
test('成功 full 才占每日 12 次额度，耗尽后 quick 仍可读取', async () => {
  const time = clock()
  try {
    const {mod,fixture,session} = await runtime()
    mod.riskState.mode='balanced'
    for(let i=0;i<12;i++) { assert.equal(await mod.warmDetail('OK-'+i),true); time.advance(5001) }
    assert.equal(JSON.parse(session.getItem('teaching.detailPrefetch')).count,12)
    assert.equal(await mod.warmDetail('OK-13'),false)
    assert.equal(fixture.calls.filter(c=>c[0]==='full').length,12)
    assert.equal(fixture.calls.filter(c=>c[0]==='quick').length,13)
  } finally {time.restore()}
})
test('预热 quick 等待期间进入后台，不继续 full，也不占额度', async () => {
  const wait = deferred()
  const {mod,doc,fixture,session} = await runtime({quick:()=>wait.promise})
  mod.riskState.mode='balanced'
  const task=mod.warmDetail('HIDDEN-WARM')
  await flush()
  doc.setVisible(false)
  wait.resolve({hit:false})
  assert.equal(await task,false)
  assert.equal(fixture.calls.filter(c=>c[0]==='full').length,0)
  assert.equal(JSON.parse(session.getItem('teaching.detailPrefetch') || '{}').count || 0,0)
})
test('多个卡片共用单个 visibility 监听，KeepAlive 仅取消自身队列并重新 observe', async () => {
  const time=clock()
  let mounted
  try {
    const wait=deferred()
    const {mod,doc,fixture}=await runtime({quick:number=>number==='CARD-1' ? wait.promise : Promise.resolve({hit:false})})
    let added=0,removed=0
    const add=doc.addEventListener.bind(doc), remove=doc.removeEventListener.bind(doc)
    doc.addEventListener=(name,...args)=>{if(name==='visibilitychange')added++;return add(name,...args)}
    doc.removeEventListener=(name,...args)=>{if(name==='visibilitychange')removed++;return remove(name,...args)}
    mounted=mountCards(mod,['CARD-1','CARD-2'])
    await mod.nextTick()
    assert.equal(added,1)
    mounted.observers.forEach(o=>o.enter())
    time.advance(1200)
    await flush()
    assert.deepEqual(fixture.calls.map(c=>c[1]),['CARD-1'])
    mounted.controls[0].shown.value=false
    await mod.nextTick()
    wait.resolve({hit:false})
    await flush()
    assert.deepEqual(fixture.calls.map(c=>c[1]),['CARD-1','CARD-2'])
    const count=mounted.observers[0].observed
    mounted.controls[0].shown.value=true
    await mod.nextTick()
    assert.ok(mounted.observers[0].observed>count)
    mounted.unmount();mounted=null
    assert.equal(removed,1)
  } finally {mounted?.unmount();time.restore()}
})
test('同一 DOM 复用为新番号后重新观察，隐藏恢复时也重新观察', async () => {
  const time=clock()
  let mounted
  try {
    const {mod,doc,fixture}=await runtime()
    mounted=mountCards(mod,['REUSE-1'])
    await mod.nextTick()
    const observer=mounted.observers[0]
    observer.enter();time.advance(1200);await flush()
    assert.equal(fixture.calls[0][1],'REUSE-1')
    const observed=observer.observed
    mounted.controls[0].number.value='REUSE-2'
    await mod.nextTick()
    assert.ok(observer.observed>observed)
    observer.enter();time.advance(1200);await flush()
    assert.equal(fixture.calls.at(-1)[1],'REUSE-2')
    const before=observer.observed
    doc.setVisible(false);doc.setVisible(true)
    assert.ok(observer.observed>before)
  } finally {mounted?.unmount();time.restore()}
})
