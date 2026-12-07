"use strict";

/**
 * 重设计第三批：设置页 + 查重页
 *   S1 设置页危险项一律描边 danger，且有输入确认短语入口
 *   S2 查重页三段区块存在且标题正确（可处理 / 仅供参考 / 已排除）
 *   S3 只读档组内零可操作控件（无 checkbox、无删除按钮）
 *   S4 T5b 组带区别说明与动态反向删除提示
 *   S5 「建议保留」项勾选框 disabled
 *
 * 运行：node --test tests/redesign-batch3.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function fnSourceFor(src, name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(src);
  assert.ok(m, "找不到函数 " + name);
  const open = src.indexOf("{", m.index);
  let depth = 0;
  for (let i = open; i < src.length; i += 1) {
    if (src[i] === "{") depth += 1;
    else if (src[i] === "}") {
      depth -= 1;
      if (depth === 0) return src.slice(m.index, i + 1);
    }
  }
  throw new Error("函数不闭合：" + name);
}

function sliceBetween(src, a, b) {
  const i = src.indexOf(a);
  assert.ok(i >= 0, "找不到起点 " + a);
  const j = src.indexOf(b, i + a.length);
  assert.ok(j > i, "找不到终点 " + b);
  return src.slice(i, j);
}

test("S1 设置页危险项均为描边 danger，且含输入确认短语", () => {
  const settings = sliceBetween(html, 'id="tab-settings"', "</section>");
  assert.ok(settings.includes("settings-group danger-zone"), "危险区应独立成卡");
  const btns = settings.split("\n").filter((l) => l.includes("<button") && (l.includes("clearLogs()") || l.includes("runDupPurge()")));
  assert.equal(btns.length, 1, "设置页只保留清空日志一个危险操作入口");
  assert.match(btns[0], /id="clearLogsBtn"[^\n]*clearLogs\(\)/, "设置页保留清空按钮和绑定");
  const records = sliceBetween(html, 'id="tab-records"', "</section>");
  assert.doesNotMatch(records, /clearLogsBtn|clearLogs\(\)/, "日志页不得保留重复清空按钮");
  assert.doesNotMatch(settings, /runDupPurge\(\)/, "设置页只指向查重回收区，不再直接处理");
  const dup = sliceBetween(html, 'id="tab-dup"', "</section>");
  assert.match(dup,/id="dupAuditBox"/);
  assert.doesNotMatch(dup,/runDupPurge|restoreDupItem/);
  for (const b of btns) {
    assert.match(b, /class="btn btn-danger"/, "危险项必须是描边 danger 变体：" + b);
    assert.ok(!/class="btn danger"/.test(b), "旧 danger 类名已并入 btn-danger：" + b);
  }
  assert.ok(!/class="btn danger"/.test(settings), "设置页不得再出现旧 danger 类名");

  const clear = fnSourceFor(html, "clearLogs");
  assert.match(clear, /openPhraseDialog\(\{/, "清空日志需弹确认框");
  assert.match(clear, /phrase:\s*"清空日志"/, "清空日志确认短语必须校验");
  assert.match(clear, /call\("records_clear", "POST", \{ scope: "log" \}\)/, "保留原提交调用");


});

const begin = html.indexOf('function fmtDupSize('), end = html.indexOf('/* 加载更早：', begin);
const source = html.slice(begin,end);
const file = (name, hasCoords = false) => ({path:`/tmp/v2/${name}.strm`,size:1024,mtime:Date.now(),hasCoords});
const group = (groupKey, files) => ({groupKey, files, note:'这些文件可能重复', totalBytes:files.reduce((s,f)=>s+f.size,0)});
const report = (groups, scannedFiles = 12) => ({schemaVersion:2, scannedFiles, groups});
const esc = text => String(text).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;');
function dupFakeClock(){
  let now=Date.now(), id=0; const tasks=new Map();
  const add=(fn,ms,period)=>{ const key=++id; tasks.set(key,{fn,at:now+ms,period});return key; };
  const clear=i=>tasks.delete(i);
  return {
    Date:class extends Date {static now(){return now;}},
    setInterval:(fn,ms)=>add(fn,ms,ms),setTimeout:(fn,ms)=>add(fn,ms,0),clear,
    size:()=>tasks.size,
    async advance(ms){
      const end=now+ms;
      while(true){
        const next=[...tasks.entries()].sort((a,b)=>a[1].at-b[1].at)[0];
        if(!next || next[1].at>end)break;
        const [key,t]=next; now=t.at;
        if(t.period)t.at+=t.period;else tasks.delete(key);
        t.fn();await Promise.resolve();await Promise.resolve();
      }
      now=end;
    },
  };
}
function harness({call=async()=>({success:false}), confirm=async()=>true, nodes=[], statuses=[]}={}){
  const clock=dupFakeClock(), els=Object.create(null), doc={activeElement:null};
  const el=id=>els[id] ||= {innerHTML:'',textContent:'',isConnected:true,hidden:id==='dupDetailDialog',dataset:{},inert:false,events:{},
    addEventListener(name,fn){this.events[name]=fn;},focus(){doc.activeElement=this;},contains:()=>false,
    querySelectorAll:sel=>sel==='.dup-card[data-group]'?nodes:sel==='[data-cloud-path]'?statuses:[],getAttribute:()=>null};
  const init=new Function('call','el','document','esc','escAttr','openPhraseDialog','Date','setInterval','setTimeout','clearInterval','clearTimeout',
    'function showToast(){} function showErrorBar(){} function hideErrorBar(){} function friendlyError(r){return r?.message||"网络错误";} function matchMedia(){return {matches:false}} function getComputedStyle(){return {getPropertyValue:()=>"160ms"}}\n' +
    fnSourceFor(html, 'histDateKey') + '\n' + source + '\nreturn {renderDupReport,runDupScan,runDupSingleDelete,readDupReverseDelete,dupDeleteCopy,loadDupAudit,loadDupQueue,renderDupQueue,dupQueueStateText,dupQueueShouldPoll,startDupQueuePoll,stopDupQueuePoll,getDupQueueLast:()=>dupQueueLast,dupRemoveFile,dupFadeGroup,openDupGroupDialog,closeDupGroupDialog,stopDupCloudPolls, readCloud:path=>dupRowResults.get(path)?.cloud};');
  return {els,clock,doc,...init(call,el,doc,esc,esc,confirm,clock.Date,clock.setInterval,clock.setTimeout,clock.clear,clock.clear)};
}
const g = () => group('g1',[file('A',true),file('B')]);
const scan = data => ({success:true,data});
const moved = (path, cloud='n/a',reason) => ({success:true,data:{results:[{path,ok:true,local:'deleted',cloud,reason}]}});

test('V2-1 媒体名去后缀、异名带数量，note 为小字且无旧分类',()=>{
  const h=harness(); h.renderDupReport(report([g()]));const out=h.els.dupGroups.innerHTML;
  assert.match(out,/<button class="dup-card".*class="dup-card-name" title="A 等 2 个">A 等 2 个</);
  assert.match(out,/class="dup-card-note"[^>]*>这些文件可能重复<.*2 个文件/);
  assert.doesNotMatch(out,/T5b|可处理|只读|仅供参考|同号异源|dup-sec-/);
  const same=group('same',[file('Film'),{...file('Film'),path:'/tmp/other/Film.STRM'}]);
  h.renderDupReport(report([same]));assert.match(h.els.dupGroups.innerHTML,/class="dup-card-name" title="Film">Film</);
});
test('V2-2 成员四列、每行删除、坐标标记与路径 title',()=>{
  const h=harness();h.renderDupReport(report([g()]));
  h.openDupGroupDialog("g1"); const out=h.els.dupDetailRows.innerHTML;
  assert.equal((out.match(/>删除<\/button>/g)||[]).length,2);
  assert.match(out,/云端状态<\/span> ✓/);assert.match(out,/云端状态<\/span> —/);
  assert.match(out,/title="\/tmp\/v2\/A.strm"/);
  assert.match(html,/grid-template-columns: minmax\(0,1fr\) 88px 96px 96px/);
});
test('V2-3 开关两态各显示一次无口令确认，取消不执行',async()=>{
  for(const enabled of [true,false]){
    const dialogs=[],routes=[];
    const h=harness({call:async name=>{routes.push(name);return scan({strm_reverse_delete:enabled});},confirm:async o=>{dialogs.push(o);return false;}});
    h.renderDupReport(report([g()]));await h.runDupSingleDelete('/tmp/v2/A.strm','g1');
    assert.deepEqual(routes,['get_config']);assert.equal(dialogs.length,1);assert.equal(dialogs[0].phrase,undefined);
    assert.match(dialogs[0].desc,/直接删除，不可还原/);
    assert.match(dialogs[0].desc,enabled ? /云端对应文件也会删除（可从 115 回收站找回）/ : /仅删除本地 1 个，云端文件保留/);
  }
});
test('V2-4 pending 显示已删除及待删除，不提供本地还原',async()=>{
  const f=file('A',true),calls=[];
  const h=harness({call:async (name,method,payload)=>{
    calls.push({name,method,payload}); if(name==='get_config')return scan({strm_reverse_delete:true});
    if(name==='dup_execute')return moved(f.path,'pending');
    return scan({items:[{path:f.path,ok:true,action:'execute',groupKey:'g1',at:new Date().toISOString(),trashPath:'/tmp/trash/A.strm'}]});
  }});
  h.renderDupReport(report([group('g1',[f,file('B'),file('C')])]));h.openDupGroupDialog('g1');await h.runDupSingleDelete(f.path,'g1');
  assert.deepEqual(calls.find(c=>c.name==='dup_execute'),{name:'dup_execute',method:'POST',payload:{items:[{path:f.path,groupKey:'g1'}]}});
  assert.match(h.els.dupDetailRows.innerHTML,/已删除.*云端处理中…/s);
  assert.doesNotMatch(h.els.dupDetailRows.innerHTML,/data-trash|>还原</);
});
test('V2-5 skipped 显示缺坐标且云端未触发，n/a 不显示云端反馈',async()=>{
  for(const cloud of ['skipped','n/a']){
    const h=harness({call:async name=>name==='get_config'?scan({strm_reverse_delete:true}):name==='dup_execute'?moved('/tmp/v2/B.strm',cloud):scan({items:[]})});
    h.renderDupReport(report([g()]));await h.runDupSingleDelete('/tmp/v2/B.strm','g1');
    assert.match(h.els.dupRecent.innerHTML,/已删除/);
    if(cloud==='skipped')assert.match(h.els.dupRecent.innerHTML,/未记录云端位置，云端文件不动/);
    else assert.doesNotMatch(h.els.dupRecent.innerHTML,/云端待删除|未记录云端位置/);
  }
});
test('V2-6 2→1 先淡出，再移除当组、保留其他组',async()=>{
  const anim=[];const node={dataset:{group:'g1'},style:{},getBoundingClientRect:()=>({height:90}),animate:(a)=>{anim.push(a);return {finished:Promise.resolve()};}};
  const h=harness({nodes:[node],call:async name=>name==='get_config'?scan({strm_reverse_delete:false}):name==='dup_execute'?moved('/tmp/v2/A.strm'):scan({items:[]})});
  h.renderDupReport(report([g(),group('g2',[file('C'),file('D')])]));h.openDupGroupDialog('g1');await h.runDupSingleDelete('/tmp/v2/A.strm','g1');
  assert.equal(anim.length,1);assert.equal(anim[0][1].opacity,0);assert.equal(h.els.dupDetailDialog.hidden,true);
  assert.doesNotMatch(h.els.dupGroups.innerHTML,/data-group="g1"/);assert.match(h.els.dupGroups.innerHTML,/data-group="g2"/);
});
test('V2-7 整组删空或 V2 仅剩一个成员，不画组并报检查量',()=>{
  const h=harness(), src=report([group('solo',[file('A')])]);
  const next=h.dupRemoveFile(src,'solo','/tmp/v2/A.strm');assert.deepEqual(next.groups,[]);
  for (const data of [src,next]) {h.renderDupReport(data);assert.doesNotMatch(h.els.dupGroups.innerHTML,/class="dup-card"/);assert.match(h.els.dupGroups.innerHTML,/没有发现重复的播放文件（共检查 12 个）/);}
});
test('V2-8 处理队列可读历史和新删除事件，但无还原或清理入口',async()=>{
  const h=harness({call:async()=>scan({active:false,items:[],history:[
    {path:'/tmp/old.strm',ok:true,state:'done_local',text:'完成（仅删本地）',at:Date.now()},
    {path:'/tmp/new.strm',ok:true,state:'done_both',text:'完成（本地+云端已删）',at:Date.now()}]})});
  await h.loadDupQueue();const out=h.els.dupAuditList.innerHTML;
  assert.match(out,/完成（仅删本地）/);assert.match(out,/完成（本地\+云端已删）/);assert.doesNotMatch(out,/data-trash|<button|还原/);
  assert.match(h.els.dupQueueMeta.textContent,/已停止自动刷新/);
});
test('V2-9 失败原因转义并就地提供重试，列表不消失',async()=>{
  const h=harness({call:async name=>name==='get_config'?scan({strm_reverse_delete:false}):scan({results:[{path:'/tmp/v2/A.strm',ok:false,reason:'<unsafe>'}]})});
  h.renderDupReport(report([g()]));h.openDupGroupDialog('g1');await h.runDupSingleDelete('/tmp/v2/A.strm','g1');
  const out=h.els.dupDetailRows.innerHTML;
  assert.match(out,/>重试<\/button>/);assert.match(out,/失败：&lt;unsafe>/);assert.doesNotMatch(out,/<unsafe>/);assert.match(h.els.dupDetailMetric.textContent,/2 个文件/);
});
test('V2-10 未知开关有后果警示，无坐标明确说只删本地',()=>{
  const h=harness();assert.match(h.dupDeleteCopy(null,true),/无法确认云端是否保留，可能一并删除/);assert.match(h.dupDeleteCopy(true,false),/未记录云端位置/);
});
test('V2-11 旧 schema 不能展示成可执行组',async()=>{
  const routes=[];const h=harness({call:async name=>{routes.push(name);return scan({});}});
  h.renderDupReport({schemaVersion:1,groups:[g()]});await h.runDupSingleDelete('/tmp/v2/A.strm','g1');
  assert.doesNotMatch(h.els.dupGroups.innerHTML,/>删除/);assert.deepEqual(routes,[]);
});
test('V2-12 历史区无还原入口，失败记录仍可查看',async()=>{
  const path='/tmp/v2/A.strm';const h=harness({call:async()=>scan({active:false,items:[],history:[
    {path,ok:true,state:'done_local',text:'完成（仅删本地）',at:Date.now()},
    {path:'/tmp/v2/B.strm',ok:false,state:'failed',text:'失败：移动失败',reason:'移动失败',at:Date.now()}]})});
  await h.loadDupQueue();assert.doesNotMatch(h.els.dupAuditList.innerHTML,/data-trash=/);assert.match(h.els.dupAuditList.innerHTML,/移动失败/);
});
test('V2-13 路径和后端 note 都作为纯文本渲染',()=>{
  const h=harness();const f=file('<bad"');h.renderDupReport(report([{...g(),note:'<tag>',files:[f,file('C')]}]));
  const out=h.els.dupGroups.innerHTML;assert.match(out,/&lt;tag>/);assert.match(out,/&lt;bad&quot;/);assert.doesNotMatch(out,/<tag>|<bad/);
});
test('V2-14 没有旧入口，原审计保留，清理入口取消',()=>{
  const p=sliceBetween(html,'id="tab-dup"','</section>');assert.doesNotMatch(p,/T5b|可处理|只读|仅供参考|同号异源|dupPreview|dupSelectAll/);
  assert.match(p,/dupScanBtn/);assert.match(p,/dupAuditBox/);assert.doesNotMatch(p,/runDupPurge|restoreDupItem/);
});


test('V2-15 列表紧凑数值走已有间距令牌，删除按钮等高',()=>{
  assert.match(html,/\.dup-body \{[^}]*gap: var\(--sp-2\)/);
  assert.match(html,/\.dup-card \{[^}]*padding: var\(--sp-1\) var\(--sp-2\)/);
  assert.match(html,/\.dup-file-row \{[^}]*padding-block: calc\(var\(--sp-1\) \/ 2\)/);
  assert.match(html,/\.dup-file-actions \.btn \{ height: 24px/);
});

test('卡片点击打开 Dialog：完整成员，默认关闭焦点，Tab 环绕和 Esc 回焦',()=>{
  const h=harness();h.renderDupReport(report([g()]));
  const htmlOf=h.els.dupGroups.innerHTML;
  assert.match(htmlOf,/tabindex="0" aria-haspopup="dialog".*onclick="openDupGroupDialog/);
  assert.doesNotMatch(htmlOf,/<details|>删除<\/button>/);
  h.openDupGroupDialog('g1');const overlay=h.els.dupDetailDialog, close=h.els.dupDetailClose;
  assert.equal(overlay.hidden,false);assert.equal(h.doc.activeElement,close);
  assert.equal(h.els.dupDetailTitle.textContent,'A 等 2 个');
  assert.match(h.els.dupDetailMetric.textContent,/2 个文件/);
  assert.equal((h.els.dupDetailRows.innerHTML.match(/>删除<\/button>/g)||[]).length,2);
  assert.match(h.els.dupDetailRows.innerHTML,/云端状态<\/span> ✓/);assert.match(h.els.dupDetailRows.innerHTML,/云端状态<\/span> —/);
  const first={focus(){h.doc.activeElement=this;}};overlay.querySelectorAll=()=>[first,close];
  let prevented=0;
  overlay.events.keydown({key:'Tab',preventDefault:()=>prevented++});assert.equal(h.doc.activeElement,first);
  overlay.events.keydown({key:'Tab',shiftKey:true,preventDefault:()=>prevented++});assert.equal(h.doc.activeElement,close);
  overlay.events.keydown({key:'Escape',preventDefault:()=>prevented++});
  assert.equal(prevented,3);assert.equal(overlay.hidden,true);assert.equal(h.doc.activeElement,h.els.dupScanBtn);
});

test('云端 UI 3：卡片累计已删数量',async()=>{
  const h=harness({call:async(name,_method,p)=>name==='get_config'?scan({strm_reverse_delete:false}):name==='dup_execute'?moved(p.items[0].path):scan({items:[]})});
  h.renderDupReport(report([group('four',['A','B','C','D'].map(n=>file(n)))]));
  await h.runDupSingleDelete('/tmp/v2/A.strm','four'); await h.runDupSingleDelete('/tmp/v2/B.strm','four');
  assert.doesNotMatch(h.els.dupGroups.innerHTML,/<details/);
  assert.match(h.els.dupGroups.innerHTML,/<button class="dup-card".*已删 2<\/small>/s);
});

function cloudHarness(get, withStatus=true){
  const path='/tmp/v2/A.strm', statuses=withStatus?[{dataset:{cloudPath:path},textContent:''}]:[];
  let hits=0,lastSignal;
  const h=harness({statuses,call:async(name,_method,p,signal)=>{
    if(name==='get_config')return scan({strm_reverse_delete:true});
    if(name==='dup_execute')return moved(path,'pending');
    if(name==='dup_cloud_status'){
      assert.deepEqual(p,{paths:[path]});++hits;lastSignal=signal;
      return get(hits,path);
    }
    return scan({items:[]});
  }});
  h.renderDupReport(report([g()]));
  return {...h,path,status:statuses[0],hits:()=>hits,signal:()=>lastSignal};
}
const cloudReply=(path,cloud,reason)=>scan({items:[{path,cloud,reason}]});

test('云端 UI 4：pending 开始，1 秒后 done 停止，只改反馈且终态保留',async()=>{
  const h=cloudHarness((count,path)=>cloudReply(path,count===1?'pending':'done'));
  await h.runDupSingleDelete(h.path,'g1');
  assert.equal(h.hits(),1);assert.match(h.els.dupRecent.innerHTML,/云端处理中/);
  const rendered=h.els.dupGroups.innerHTML;
  await h.clock.advance(1000);assert.equal(h.hits(),2);assert.equal(h.clock.size(),0);
  assert.match(h.status.textContent,/云端已删除/);assert.equal(h.els.dupGroups.innerHTML,rendered);
  await h.clock.advance(10000);assert.equal(h.hits(),2);
  h.renderDupReport(report([]));assert.match(h.els.dupRecent.innerHTML,/云端已删除/);
});

test('云端 UI 5：failed 停止并保留服务端原因',async()=>{
  const h=cloudHarness((_count,path)=>cloudReply(path,'failed','目录不可用'));
  await h.runDupSingleDelete(h.path,'g1');await h.clock.advance(0);
  assert.equal(h.clock.size(),0);assert.match(h.status.textContent,/本地已删除，云端仍在：目录不可用/);
});

test('云端 UI 6：超时最多六次，未知结果停止；挂起请求也被截止取消',async()=>{
  const pending=cloudHarness((_count,path)=>cloudReply(path,'pending'));
  await pending.runDupSingleDelete(pending.path,'g1');await pending.clock.advance(6000);
  assert.equal(pending.hits(),6);assert.equal(pending.clock.size(),0);assert.match(pending.status.textContent,/云端状态未知，请稍后刷新本页查看/);
  const missing=cloudHarness((_count,path)=>cloudReply(path,'unknown'));
  await missing.runDupSingleDelete(missing.path,'g1');await missing.clock.advance(6000);
  assert.equal(missing.hits(),1);assert.equal(missing.clock.size(),0);
  const stalled=cloudHarness(()=>new Promise(()=>{}));
  await stalled.runDupSingleDelete(stalled.path,'g1');await stalled.clock.advance(6000);
  assert.equal(stalled.hits(),1);assert.equal(stalled.signal().aborted,true);assert.equal(stalled.clock.size(),0);
});

test('云端 UI 7：组删空从列表消失，切页取消轮询并防止晚到响应覆盖',async()=>{
  let release;
  const h=cloudHarness(()=>new Promise(resolve=>{release=resolve;}));
  await h.runDupSingleDelete(h.path,'g1');
  const all=h.dupRemoveFile(report([group('solo',[file('A')])]),'solo',h.path);h.renderDupReport(all);
  assert.doesNotMatch(h.els.dupGroups.innerHTML,/class="dup-card"/);assert.match(h.els.dupGroups.innerHTML,/没有发现重复/);
  h.stopDupCloudPolls();assert.equal(h.signal().aborted,true);assert.equal(h.clock.size(),0);
  release(cloudReply(h.path,'done'));await h.clock.advance(6000);
  assert.equal(h.hits(),1);assert.equal(h.readCloud(h.path),'unknown');
  assert.match(html,/else \{ stopDupQueuePoll\(\); stopDupCloudPolls\(\); closeDupGroupDialog/);assert.match(html,/addEventListener\("pagehide", stopDupCloudPolls\)/);
});

test('查重工具栏仅保留扫描按钮，扫描后组头仍显示文件数', async () => {
  const page = sliceBetween(html, '<section id="tab-dup"', '</section>');
  const toolbar = sliceBetween(page, '<div class="seg seg-actions">', '<div class="ui-errorbar"');
  assert.match(toolbar, /id="dupScanBtn" onclick="withBusy\(this,\(\)=>runDupScan\(\)\)">开始扫描<\/button>/);
  assert.doesNotMatch(toolbar, /dupCounts|dupStatus|组数|文件数|共扫描|\b\d+\s*(组|个文件)|class="grow"/);
  const calls=[];
  const h=harness({call:async (...args)=>{calls.push(args);return scan(report([g()]));}});
  await h.runDupScan();
  assert.deepEqual(calls, [['dup_scan','POST',{force:true}]]);
  assert.match(h.els.dupGroups.innerHTML, /class="dup-metric">2 个文件/);
  assert.doesNotMatch(fnSourceFor(html,'renderDupReport'), /dupCounts|dupStatus/);
});

test('卡片三档列数、等高、无折叠状态变量',()=>{
  assert.match(html,/\.dup-body \{[^}]*display: grid; grid-template-columns: minmax\(0,1fr\)[^}]*align-items: stretch/);
  assert.match(html,/@media \(min-width: 768px\) \{ \.dup-body \{ grid-template-columns: repeat\(3,minmax\(0,1fr\)\)/);
  assert.match(html,/@media \(min-width: 1280px\) \{ \.dup-body \{ grid-template-columns: repeat\(4,minmax\(0,1fr\)\)/);
  assert.match(html,/\.dup-card:hover \{/);assert.match(html,/\.dup-card:focus-visible \{/);
  assert.doesNotMatch(html,/dupExpandedGroups|dupRememberGroup/);
});

test('列表替换为空时弹窗自动关闭、去掉卡片并显示空态',()=>{
  const h=harness(); h.renderDupReport(report([g()]));h.openDupGroupDialog('g1');
  assert.equal(h.els.dupDetailDialog.hidden,false);
  h.renderDupReport(report([]));
  assert.equal(h.els.dupDetailDialog.hidden,true);assert.equal(h.doc.activeElement,h.els.dupScanBtn);
  assert.doesNotMatch(h.els.dupGroups.innerHTML,/class="dup-card"/);assert.match(h.els.dupGroups.innerHTML,/没有发现重复/);
});

test('行按钮复用同一确认层与单条删除，底层暂停焦点',async()=>{
  let h;const seen=[];
  h=harness({confirm:async opts=>{seen.push(opts);assert.equal(h.els.dupDetailDialog.inert,true);return false;},
    call:async name=>{assert.equal(name,'get_config');return scan({strm_reverse_delete:false});}});
  h.renderDupReport(report([g()]));h.openDupGroupDialog('g1');
  const rows=h.els.dupDetailRows.innerHTML;
  assert.match(rows,/withBusy\(this,\(\)=>runDupSingleDelete/);
  await h.runDupSingleDelete('/tmp/v2/A.strm','g1');
  assert.equal(seen.length,1);assert.match(seen[0].desc,/不可还原/);assert.equal(h.els.dupDetailDialog.inert,false);
  assert.equal(h.els.dupDetailDialog.hidden,false);assert.equal(h.doc.activeElement,h.els.dupDetailClose);
  assert.ok(html.indexOf('id="dupDetailDialog"')<html.indexOf('id="uiDialog"'), '确认位于同层级 DOM 后方');
});

function floatingFixture(){
  const card={dataset:{group:'g1'},focus(){h.doc.activeElement=this;}};
  const h=harness({nodes:[card]});
  h.renderDupReport(report([g()]));h.openDupGroupDialog('g1');
  return {...h,card,backdrop:h.els.dupDetailDialog,panel:h.els.dupDetailRows};
}
function pointerClick(backdrop, down, up, target){
  backdrop.events.pointerdown({target:down});
  backdrop.events.pointerup({target:up});
  backdrop.events.click({target});
}
test('悬浮 1：原遮罩固定覆盖全屏，居中且半透明',()=>{
  assert.match(html, /id="dupDetailDialog" class="qr-overlay"/);
  assert.match(html, /\.qr-overlay\s*\{[^}]*position: fixed; inset: 0;[^}]*place-items: center;[^}]*background: rgba\(0, 0, 0, \.62\)/);
});
test('悬浮 2：窗口限宽限高，内部滚动，背景锁定',()=>{
  assert.match(html, /\.qr-card\.dup-detail-dialog \{[^}]*max-width: 720px; max-height: 80vh;[^}]*overflow: auto/);
  assert.match(html, /\.dup-dialog-list \{[^}]*overflow-y: auto/);
  assert.match(html, /html:has\(#dupDetailDialog:not\(\[hidden\]\)\) \{ overflow: hidden; \}/);
});
test('悬浮 3：直接点遮罩可关',()=>{
  const {backdrop}=floatingFixture();pointerClick(backdrop,backdrop,backdrop,backdrop);assert.equal(backdrop.hidden,true);
});
test('悬浮 4：内容点击不关，从内拖到外或从外拖到内也不关',()=>{
  const {backdrop,panel}=floatingFixture();
  for(const [down,up,target] of [[panel,panel,panel],[panel,backdrop,backdrop],[backdrop,panel,backdrop]]){
    pointerClick(backdrop,down,up,target);assert.equal(backdrop.hidden,false);
  }
});
test('悬浮 5：关闭按钮可关',()=>{
  const {els,backdrop}=floatingFixture();els.dupDetailClose.events.click();assert.equal(backdrop.hidden,true);
});
test('悬浮 6：Esc 关闭并阻止默认动作',()=>{
  const {backdrop}=floatingFixture();let prevented=false;
  backdrop.events.keydown({key:'Escape',preventDefault(){prevented=true;}});
  assert.equal(prevented,true);assert.equal(backdrop.hidden,true);
});
test('悬浮 7：120ms 淡出结束才隐藏，焦点返回原卡片',async()=>{
  const {backdrop,card,doc,els}=floatingFixture();let finish, call;
  backdrop.animate=(frames,opts)=>{call={frames,opts};return {finished:new Promise(resolve=>{finish=resolve;}),cancel(){}};};
  els.dupDetailClose.events.click();
  assert.deepEqual(call.frames,[{opacity:1},{opacity:0}]);assert.equal(call.opts.duration,120);
  assert.equal(backdrop.hidden,false);assert.equal(backdrop.inert,true);assert.notEqual(doc.activeElement,card);
  finish();await Promise.resolve();assert.equal(backdrop.hidden,true);assert.equal(backdrop.inert,false);assert.equal(doc.activeElement,card);
});

test('收窄 1/4：4／3／2 列，420px 以下单列，同排拉伸等高',()=>{
  assert.match(html,/\.dup-body \{[^}]*grid-template-columns: minmax\(0,1fr\)[^}]*align-items: stretch/);
  for (const [width,count] of [[420,2],[768,3],[1280,4]]) {
    assert.ok(html.includes(`@media (min-width: ${width}px) { .dup-body { grid-template-columns: repeat(${count},minmax(0,1fr)); } }`));
  }
});
test('收窄 2/3：卡片及弹窗不渲染合计或 GB，但仍显示文件数',()=>{
  const h=harness();h.renderDupReport(report([{...g(),totalBytes:8*1024**3}]));h.openDupGroupDialog('g1');
  assert.match(h.els.dupGroups.innerHTML,/class="dup-metric">2 个文件</);
  assert.doesNotMatch(h.els.dupGroups.innerHTML,/合计|\bGB\b/);
  assert.equal(h.els.dupDetailMetric.textContent,'2 个文件');
});
test('收窄 5：媒体名最多显示两行且 title 保留完整文本',()=>{
  const media='长媒体名称'.repeat(20),h=harness();h.renderDupReport(report([group('long',[file(media),file(media)])]));
  assert.match(html,/\.dup-card-name \{[^}]*-webkit-line-clamp: 2; overflow: hidden/);
  assert.ok(h.els.dupGroups.innerHTML.includes(`title="${media}">${media}</span>`));
});

test('账本孤儿提示只在正数显示，可展开三条完整转义样本，零条或旧报告隐藏',()=>{
  const h=harness(), path='/tmp/fixture/"<film>.strm';
  h.renderDupReport({...report([g()]),orphanLedger:{count:9,samples:[path,'/tmp/b.strm','/tmp/c.strm','/tmp/d.strm']}});
  const box=h.els.dupOrphanLedger, note=h.els.dupOrphanLedgerNote, list=h.els.dupOrphanLedgerSamples;
  assert.equal(box.hidden,false);
  assert.equal(note.textContent,'另有 9 条记录对应的文件已不存在（可能已删除），不参与查重');
  assert.match(html,/<details class="dup-orphans" id="dupOrphanLedger" hidden>\s*<summary>[^\n]+查看<\/span><\/summary>\s*<ul[^>]*id="dupOrphanLedgerSamples"/);
  assert.match(html,/\.dup-orphans-samples \{ position: absolute;/);
  assert.match(list.innerHTML, /title="\/tmp\/fixture\/&quot;&lt;film>\.strm"/);
  assert.doesNotMatch(list.innerHTML, /<film>|\/tmp\/d\.strm/);
  assert.equal((list.innerHTML.match(/<li /g)||[]).length,3);
  assert.match(h.els.dupGroups.innerHTML,/class="dup-card"/);
  box.open=true;
  for (const empty of [{...report([]),orphanLedger:{count:0,samples:[path]}},report([]),null]) {
    h.renderDupReport(empty);
    assert.equal(box.hidden,true);assert.equal(box.open,false);assert.equal(note.textContent,'');assert.equal(list.innerHTML,'');
  }
});

test('清账部分失败：已删除成员仍从组中移除，失败原因留在反馈且没有重试按钮',async()=>{
  const path='/tmp/v2/A.strm';
  const h=harness({call:async name=>name==='get_config'?scan({strm_reverse_delete:true}):name==='dup_execute'
    ? scan({results:[{path,ok:false,local:'deleted',ledger:'failed',cloud:'skipped',reason:'文件已删，账本未删'}]})
    : scan({items:[]})});
  h.renderDupReport(report([g()]));h.openDupGroupDialog('g1');
  await h.runDupSingleDelete(path,'g1');
  assert.equal(h.els.dupDetailDialog.hidden,true);
  assert.match(h.els.dupGroups.innerHTML,/没有发现重复/);
  assert.match(h.els.dupRecent.innerHTML,/部分失败：文件已删，账本未删/);
  assert.doesNotMatch(h.els.dupRecent.innerHTML,/runDupSingleDelete|>重试|未记录云端位置/);
});

/* ---- 处理队列（dup_queue）：状态文案、轮询启停、失败不误报完成 ---- */
test('Q-UI1 状态文案覆盖 7 种状态且原因可读',()=>{
  const h=harness();
  assert.equal(h.dupQueueStateText('queued'),'排队中');
  assert.equal(h.dupQueueStateText('deleting_local'),'正在删除本地');
  assert.equal(h.dupQueueStateText('waiting_cloud'),'等待云端删除…');
  assert.equal(h.dupQueueStateText('done_both'),'完成（本地+云端已删）');
  assert.equal(h.dupQueueStateText('done_local'),'完成（仅删本地）');
  assert.equal(h.dupQueueStateText('failed','x'),'失败：x');
  assert.equal(h.dupQueueStateText('unknown','y'),'状态未知（y）');
});

test('Q-UI2 无活跃项不轮询；活跃项每 2 秒轮询，停止后清零',async()=>{
  const idle=harness({call:async()=>scan({active:false,items:[],history:[]})});
  await idle.loadDupQueue();
  assert.equal(idle.clock.size(),0,'active=false 不得起轮询');
  let n=0;
  const busy=harness({call:async name=>{n+=1;return scan({active:n<2,items:[{path:'/a.strm',state:'waiting_cloud',text:'等待云端删除…',at:Date.now()}],history:[]});}});
  await busy.loadDupQueue();
  assert.equal(busy.clock.size(),1,'active=true 必须起轮询');
  await busy.clock.advance(2000);
  assert.ok(n>=2,'2 秒后应再次请求 dup_queue');
  busy.stopDupQueuePoll();
  assert.equal(busy.clock.size(),0);
});

test('Q-UI3 轮询失败保留等待状态与原因，绝不显示完成',async()=>{
  let fail=false;
  const h=harness({call:async name=>{
    if(name!=='dup_queue') return scan({});
    if(fail) throw new Error('offline');
    return scan({active:true,items:[{path:'/a.strm',state:'waiting_cloud',text:'等待云端删除…',at:Date.now()}],history:[]});
  }});
  await h.loadDupQueue();
  assert.match(h.els.dupQueueActive.innerHTML,/等待云端删除/);
  const before=h.els.dupQueueActive.innerHTML;
  fail=true;
  await h.clock.advance(2000);
  assert.equal(h.els.dupQueueActive.innerHTML,before,'失败后状态必须原样保留');
  assert.match(h.els.dupQueueNote.textContent,/队列刷新失败/);
  assert.doesNotMatch(h.els.dupQueueActive.innerHTML,/完成/);
});

test('Q-UI4 历史项按台账状态渲染，完成与失败用不同样式',()=>{
  const h=harness();
  h.renderDupQueue({active:false,items:[],history:[
    {path:'/a.strm',state:'done_both',ok:true,text:'完成（本地+云端已删）',at:Date.now()},
    {path:'/b.strm',state:'failed',ok:false,text:'失败：云端仍在',at:Date.now()}]});
  const out=h.els.dupAuditList.innerHTML;
  assert.match(out,/class="dup-queue-row is-done"/);
  assert.match(out,/class="dup-queue-row is-failed"/);
  assert.match(out,/完成（本地\+云端已删）/);
  assert.match(out,/失败：云端仍在/);
});
