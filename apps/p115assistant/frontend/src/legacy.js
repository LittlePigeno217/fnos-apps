import QRCode from 'qrcode'
import { TrimApp } from '@trimjs/web-app'

// 还原 Vue 模板中暂存的原生 inline 事件属性（onclick / onchange / oninput / ontoggle）。
(function restoreLegacyEventAttrs() {
  const types = ['click', 'change', 'input', 'toggle'];
  types.forEach((type) => {
    const dataAttr = 'data-on' + type;
    document.querySelectorAll('[' + dataAttr + ']').forEach((node) => {
      const code = node.getAttribute(dataAttr);
      if (code != null) {
        node.setAttribute('on' + type, code);
        node.removeAttribute(dataAttr);
      }
    });
  });
})();

// fnOS 宿主 JS SDK（@trimjs/web-app）：提供用户授权的文件/文件夹选择器
window.TrimApp = TrimApp;
try {
  // 预建单例（SDK 构造时内部会做宿主握手，避免每次选择重复连接）
  window.trimApp = new TrimApp({ debug: false });
  window.dispatchEvent(new Event("trimapp-ready"));
} catch (e) {
  console.error("TrimApp 初始化失败:", e);
}

const API = "/app/p115assistant/action/";

async function call(name, method="GET", body=null, signal){
  const opt = { method, headers:{ "Accept":"application/json" } };
  if (signal) opt.signal = signal;
  if (body){ opt.headers["Content-Type"]="application/json"; opt.body=JSON.stringify(body); }
  let resp;
  try { resp = await fetch(API+name, opt); }
  catch(_e){ return { success:false, message:"网络请求失败（没连上）", __net:{ status:0, url:API+name } }; }
  let json = { success:false };
  try { json = await resp.json(); } catch(_e){}
  if (!json || typeof json !== "object") json = { success:false };
  // 自检用：带上状态码与请求地址（失败时也要有，便于区分「请求失败」和「真没数据」）
  json.__net = { status: resp.status, url: API+name };
  if (!json.success && resp.status===401){ await refreshAuth(); }
  return json;
}
function el(id){ return document.getElementById(id); }
function refreshAuth(){ /* 授权刷新由宿主选择器提供；独立页面忽略 */ }

/* ---- 交互补齐：统一错误条 / 忙碌态 / 行键盘 / 自绘确认 / 即时校验 ---- */
function friendlyError(r, fallback){
  const m = r && r.message ? String(r.message) : "";
  return m || fallback || "操作失败，请稍后重试";
}
const ERR_RETRY = {
  upload: function(){ return saveUploadCfg(); },
  uploadRetry: function(){ return retryUploadFailure(_lastRetryPath); },
  signin: function(){ return saveSigninCfg(); },
  strmSave: function(){ return saveStrmCfg(); },
  settings: function(){ return saveAppCfg(); },
  strmSync: function(){ return runStrmSync(); },
  strmOnce: function(){ return runStrmOnce(); },
  dup: function(){ return runDupScan(); },
  mappingSave: function(){ return _lastMappingSave ? saveMappingCard(_lastMappingSave) : undefined; }
};
let _lastRetryPath = "";
let _lastMappingSave = null;
function showErrorBar(host, msg, retryKey){
  const bar = el(host + "ErrorBar");
  if (!bar){ showToast(String(msg), false); return; }
  const sec = bar.closest("section");
  if (sec && sec.hidden){ showToast(String(msg), false); return; }
  sec?.querySelectorAll(".ui-errorbar").forEach(other=>{if (other!==bar) other.hidden=true;});
  const t = bar.querySelector(".ui-errorbar-msg");
  if (t) t.textContent = String(msg);
  const btn = bar.querySelector("button");
  if (btn) btn.setAttribute("data-retry", retryKey || host);
  bar.hidden = false;
}
function hideErrorBar(host){
  const bar = el(host + "ErrorBar");
  if (bar) bar.hidden = true;
}
function retryErrorBar(key){
  const fn = ERR_RETRY[key];
  hideErrorBar(key);
  if (fn) fn();
}
async function withBusy(btn, fn){
  const b = typeof btn === "string" ? el(btn) : btn;
  if (b && b.getAttribute("aria-busy") === "true") return;
  if (b) b.setAttribute("aria-busy", "true");
  try { return await fn(); }
  finally { if (b) b.removeAttribute("aria-busy"); }
}
function makeRowInteractive(tr, handler){
  tr.setAttribute("tabindex", "0");
  tr.setAttribute("role", "button");
  tr.addEventListener("keydown", function(ev){
    if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar"){
      ev.preventDefault();
      handler(ev);
    }
  });
  return tr;
}

/* 自绘确认弹窗：默认焦点在取消，Esc 取消，Tab 焦点陷阱，口令不符就地提示 */
let _dlgResolve = null;
function bindPhraseDialog(){
  const box = el("uiDialog");
  if (!box || box.dataset.bound === "1") return;
  box.dataset.bound = "1";
  el("uiDialogCancel").addEventListener("click", function(){ closePhraseDialog(false); });
  el("uiDialogOk").addEventListener("click", submitPhraseDialog);
  el("uiDialogInput").addEventListener("input", syncPhraseDialogState);
  el("uiDialogInput").addEventListener("keydown", function(ev){
    if (ev.key === "Enter"){ ev.preventDefault(); submitPhraseDialog(); }
  });
  box.addEventListener("keydown", function(ev){
    if (ev.key === "Escape"){ ev.preventDefault(); closePhraseDialog(false); return; }
    if (ev.key !== "Tab") return;
    const items = box.querySelectorAll("button:not([hidden]), input:not([hidden])");
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (ev.shiftKey && document.activeElement === first){ ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last){ ev.preventDefault(); first.focus(); }
  });
  box.addEventListener("click", function(ev){ if (ev.target === box) closePhraseDialog(false); });
}
function openPhraseDialog(opts){
  bindPhraseDialog();
  const box = el("uiDialog");
  if (!box) return Promise.resolve(false);
  if (_dlgResolve){ _dlgResolve(false); _dlgResolve = null; }
  el("uiDialogTitle").textContent = opts.title || "确认操作";
  el("uiDialogDesc").textContent = opts.desc || "";
  const needPhrase = !!opts.phrase;
  el("uiDialogLabel").hidden = !needPhrase;
  el("uiDialogInput").hidden = !needPhrase;
  el("uiDialogInput").value = "";
  el("uiDialogHint").hidden = true;
  el("uiDialogHint").textContent = "";
  setPhraseDialogPreview("none", "");
  el("uiDialogOk").textContent = opts.okText || "确认";
  const cancelBtn = el("uiDialogCancel");
  if (cancelBtn) cancelBtn.hidden = opts.hideCancel === true;
  box.dataset.phrase = needPhrase ? String(opts.phrase) : "";
  el("uiDialogOk").disabled = needPhrase;   // 需输口令时，先禁用（打对才可点）
  box.hidden = false;
  if (cancelBtn && cancelBtn.hidden) el("uiDialogOk").focus(); else el("uiDialogCancel").focus();
  return new Promise(function(resolve){ _dlgResolve = resolve; });
}
/** 预览状态：none / loading / ok / error；非 ok 时禁止提交（加载失败不许盲删） */
let _previewState = "none";
function closePhraseDialog(ok){
  const box = el("uiDialog");
  const r = _dlgResolve;
  _dlgResolve = null;
  if (box){ box.hidden = true; delete box.dataset.phrase; }
  _previewState = "none";
  const okBtn = el("uiDialogOk");
  if (okBtn) okBtn.disabled = false;
  if (r) r(!!ok);
}
/** 口令即时校验：输入与口令完全一致才启用「确认」，打错就地提示 */
function setPhraseDialogPreview(state, html) {
  _previewState = state || "none";
  const box = el("uiDialogPreview");
  if (!box) return;
  if (!html) {
    box.hidden = true;
    box.innerHTML = "";
  } else {
    box.hidden = false;
    box.innerHTML = html;
  }
  syncPhraseDialogState();
}

function syncPhraseDialogState(){
  const box = el("uiDialog");
  const okBtn = el("uiDialogOk");
  if (!box || !okBtn) return;
  const need = box.dataset.phrase || "";
  if (!need) { okBtn.disabled = false; return; }
  const got = (el("uiDialogInput").value || "").trim();
  const matched = got === need;
  const previewBlocked = (_previewState === "loading" || _previewState === "error");
  okBtn.disabled = !matched || previewBlocked;
  const hint = el("uiDialogHint");
  if (!got || matched) {
    hint.hidden = true;
    hint.textContent = "";
    return;
  }
  hint.textContent = "口令不匹配：需输入「" + need + "」";
  hint.hidden = false;
}

function submitPhraseDialog(){
  const box = el("uiDialog");
  if (!box) return;
  if (_previewState === "loading" || _previewState === "error"){
    const hint = el("uiDialogHint");
    hint.textContent = _previewState === "loading" ? "目录内容还在加载，请稍候" : "目录内容加载失败，已禁止删除";
    hint.hidden = false;
    return;
  }
  const need = box.dataset.phrase || "";
  if (need){
    const got = (el("uiDialogInput").value || "").trim();
    if (got !== need){
      const hint = el("uiDialogHint");
      hint.textContent = "口令不匹配，请按提示重新输入";
      hint.hidden = false;
      el("uiDialogInput").focus();
      return;
    }
  }
  closePhraseDialog(true);
}
/* 即时校验：失焦提示，不拦截；提交时仍按原逻辑强制校验 */
const FIELD_VALIDATORS = {
  relayPortInput: function(v){
    v = v.trim();
    if (!v) return "";
    return /^\d{2,5}$/.test(v) ? "" : "端口应为 2–5 位数字，例如 3667";
  },
  checkinTimeRange: function(v){
    v = v.trim();
    if (!v) return "";
    return /^\d{2}:\d{2}-\d{2}:\d{2}$/.test(v) ? "" : "时间范围格式应为 HH:MM-HH:MM，例如 06:00-09:00";
  },
  strmBaseUrl: function(v){
    v = v.trim();
    if (!v) return "";
    return /^https?:\/\/\S+$/i.test(v) ? "" : "请填写以 http:// 或 https:// 开头的完整地址";
  },
  feishuWebhook: function(v){
    v = v.trim();
    if (!v) return "";
    return /^https:\/\/\S+$/i.test(v) ? "" : "请填写以 https:// 开头的 Webhook 地址";
  },
  mediaExtensions: function(v){ return extListError(v, "媒体扩展名"); },
  sidecarExtensions: function(v){ return extListError(v, "附属文件扩展名"); }
};
function extListError(v, label){
  const parts = String(v || "").split(",").map(function(s){ return s.trim(); }).filter(Boolean);
  if (!parts.length) return "";
  const bad = parts.filter(function(s){ return !/^\.[A-Za-z0-9]+$/.test(s); });
  if (bad.length) return label + "需以点开头且用英文逗号分隔，例如 .mp4,.mkv";
  return "";
}
function setFieldHint(input, msg){
  if (!input) return;
  const id = input.id;
  let hint = input.parentElement ? input.parentElement.querySelector('.field-hint[data-for="' + id + '"]') : null;
  if (!hint && input.parentElement){
    hint = document.createElement("p");
    hint.className = "field-hint";
    hint.setAttribute("data-for", id);
    hint.hidden = true;
    input.parentElement.appendChild(hint);
  }
  if (!hint) return;
  hint.textContent = msg || "";
  hint.hidden = !msg;
  input.setAttribute("aria-invalid", msg ? "true" : "false");
}
function validateField(input){
  if (!input) return "";
  const fn = FIELD_VALIDATORS[input.id];
  if (!fn) return "";
  const msg = fn(input.value || "");
  setFieldHint(input, msg);
  return msg;
}
function bindLiveValidation(){
  Object.keys(FIELD_VALIDATORS).forEach(function(id){
    const input = el(id);
    if (!input || input.dataset.valBound === "1") return;
    input.dataset.valBound = "1";
    input.addEventListener("blur", function(){ validateField(input); });
  });
}

/* ---- 通用 ---- */
const TITLES = { drive:"网盘", upload:"上传", signin:"签到", link:"STRM", records:"日志", dup:"查重", settings:"设置" };

/* ---- 顶栏账号菜单（人性化交互：右上角账号 → 信息/切换/退出/清凭据） ---- */
function confirmDanger(msg, phrase){ return openPhraseDialog({title:"确认操作",desc:msg+"\n请输入「"+phrase+"」。",phrase,okText:"确定"}); }
/** 自绘「知道了」提示：替代原生 alert（单按钮，不要求输入）。 */
function showNotice(msg, title, okText){
  return openPhraseDialog({
    title: title || "提示",
    desc: String(msg == null ? "" : msg),
    okText: okText || "知道了",
    hideCancel: true,
  });
}
/* 一次确认、不要求打字；用于「可恢复或影响面小」的动作。 */
/* 清空查重历史：只清扫描结果与审计，不动排除清单与上传记录 */
async function clearDupHistory(){
  const btn = el("dupClearHistoryBtn");
  if (btn) btn.disabled = true;
  let p = null;
  try { p = await call("dup_clear_preview"); } catch (e) { p = null; }
  if (btn) btn.disabled = false;
  const d = (p && p.success && p.data) ? p.data : null;
  if (!d){ showToast((p && p.message) || "读取查重历史失败", false); return; }
  const ok = await confirmAction({
    title: "清空查重历史",
    desc: "将清空：查重结果 " + (d.groups || 0) + " 组、" + (d.files || 0) + " 个文件；审计 " + (d.audit || 0) + " 条。\n" +
      "不会动排除清单（" + (d.suppress || 0) + " 条）和上传记录；删除记录也不会被清。\n" +
      "审计记录清空后不可恢复。",
    okText: "清理",
  });
  if (!ok) return;
  const r = await call("dup_clear_history", "POST", {});
  showToast(r && r.message ? r.message : "已清理", !!(r && r.success));
  if (r && r.success) { try { await loadDupPage(); } catch (e) {} }
}
function confirmAction(opts){
  const o = opts && typeof opts === "object" ? opts : { desc: String(opts || "") };
  return openPhraseDialog({
    title: o.title || "确认操作",
    desc: o.desc || "",
    okText: o.okText || "确认",
  });
}
/* ---- 轻量 toast：T5 测试通知 / 取消任务 的瞬时反馈（不打断当前操作） ---- */
function showToast(text, ok){
  const box=document.createElement("div");
  box.className="toast"+(ok===false?" toast-err":"");
  box.setAttribute("role","status");
  box.textContent=text;
  document.body.appendChild(box);
  setTimeout(()=>{ if(box.parentNode) box.parentNode.removeChild(box); }, 2600);
}
/* 瞬时结果文案着色：成功=绿 / 失败=红 / 中性(undefined)=还原默认色 */
function tint(id, ok){ const e=el(id); if(e) e.style.color = ok===true ? "var(--ok)" : ok===false ? "var(--danger)" : ""; }
/* 测试飞书通知：走后端 test_notify（用已保存配置），带 loading 态 + toast 反馈 */
async function testNotify(){
  const btn=el("testNotifyBtn"); if(!btn) return;
  btn.disabled=true; btn.textContent="发送中…";
  let r=null;
  try{ r=await call("test_notify","POST",{}); }catch(e){ r=null; }
  btn.disabled=false; btn.textContent="发送测试通知";
  if(r && r.success) showToast(r.message||"测试通知已发送", true);
  else showToast((r&&r.message)||"发送失败，请检查飞书配置", false);
}
function closeAcct(){ const m=el("acctMenu"); if(m && !m.hidden){ m.hidden=true; const b=el("acctBtn"); if(b) b.setAttribute("aria-expanded","false"); } }
// 点菜单外关闭 / Esc 关闭
document.addEventListener("click", (ev)=>{ const box=el("acctBox"); if(box && !box.contains(ev.target)) closeAcct(); });
document.addEventListener("keydown", (ev)=>{ if(ev.key==="Escape") closeAcct(); });
function toggleAcctMenu(ev){ if(ev) ev.stopPropagation(); const m=el("acctMenu"), b=el("acctBtn"); const show = m.hidden; m.hidden = !show; if(b) b.setAttribute("aria-expanded", String(show)); }
let qrAuthExpired=false, lastAuthStatus=null;
function authStateOf(d){
  if (!d || typeof d !== "object" || typeof d.authenticated !== "boolean") return "unknown";
  if (d.authenticated === false || d.auth_mode === "none") return "abnormal";
  if (d.authenticated === true && (d.auth_mode === "open" || d.auth_mode === "cookie")) return "normal";
  return "unknown"; // 字段不全（如缺 auth_mode）按无法判断处理，默认隐藏
}
function applyAuthStatus(d){
  const b=el("qrBtn"); if(!b) return;
  // hidden 属性切换：隐藏时不可聚焦，避免仅用 CSS 藏按钮仍可 Tab 命中
  b.hidden = !(qrAuthExpired || authStateOf(d) === "abnormal");
}
const CLIENT_TYPE_NAMES = { alipaymini:"支付宝小程序", wechatmini:"微信小程序", "115android":"Android", "115ios":"iOS", "115ipad":"iPad", web:"网页", tv:"TV" };
function clientTypeName(ct){
  const k=String(ct||"").trim();
  if (!k) return "";
  return CLIENT_TYPE_NAMES[k] || k;
}
function clientTypeHint(name, raw){
  return "登录所用客户端：" + name + (raw && raw!==name ? "（" + raw + "）" : "") +
    "。不同客户端在取链、下载链接等能力上可能不同；若遇到取链失败或播放异常，可在「登录 / 切换账号」里换一种客户端重新扫码。";
}
function renderAccount(d){
  const av=el("acctAvatar"), nm=el("acctName"), sub=el("acctSub"), lab=el("acctLabel"), btn=el("acctBtn"), ctEl=el("acctClientLine"), ctBadge=el("acctCtBadge");
  if (!d || !d.authenticated){
    av.textContent="?"; nm.textContent="未登录"; nm.title="未登录";
    if (lab){ lab.textContent="未登录"; lab.title="未登录"; }
    if (ctEl){ ctEl.hidden=true; ctEl.textContent=""; }
    if (ctBadge){ ctBadge.hidden=true; ctBadge.textContent=""; }
    if (btn) btn.title="账号 · 未登录";
    sub.textContent="115 网盘助手 · 点登录";
    return;
  }
  const uid = d.user_id || "";
  av.textContent = uid ? uid.slice(0,2) : "115";
  nm.textContent = uid ? "用户 "+uid : "已登录";
  const fullName = uid ? "用户 "+uid : "已登录";
  nm.title = fullName;
  const rawCt = String(d.client_type || d.login_client_type || "").trim();
  const ctName = clientTypeName(rawCt);
  const hint = ctName ? clientTypeHint(ctName, rawCt) : "";
  if (lab){ lab.textContent=fullName; lab.title=fullName; }
  const ctLineText = ctName ? "登录客户端：" + ctName : "";
  if (ctEl){
    if (ctName){ ctEl.hidden=false; ctEl.textContent=ctLineText; ctEl.title=hint; }
    else { ctEl.hidden=true; ctEl.textContent=""; }
  }
  // 右上角账号按钮徽标：直接可见当前登录客户端；无客户端信息时隐藏
  if (ctBadge){
    if (ctName){ ctBadge.hidden=false; ctBadge.textContent=ctName; ctBadge.title=hint; }
    else { ctBadge.hidden=true; ctBadge.textContent=""; }
  }
  if (btn) btn.title="账号 · "+fullName+(ctName ? " · "+ctName : "");
  const mode = d.auth_mode==="open" ? "令牌登录" : d.auth_mode==="cookie" ? "扫码登录" : "已登录";
  sub.textContent = "115 网盘助手 · "+mode;
  sub.title = "";
}
function acctLogin(){ closeAcct(); openQr(); }
async function acctLogout(){
  if(!await confirmAction({
    title: "退出登录",
    desc: "将清除本应用保存的 115 登录信息（1 个账号）。\n" +
      "退出后上传、STRM 生成、取链都会暂停，直到重新登录。\n" +
      "能恢复：重新扫码登录即可，网盘文件与本地文件都不受影响。",
    okText: "退出登录",
  })) return;
  const r=await call("logout","POST",{});
  await showNotice(r.message || (r.success ? "已退出登录" : "退出失败"),
    r.success ? "已退出登录" : "退出登录失败");
  closeAcct(); qrAuthExpired=false; lastAuthStatus={ authenticated:false }; applyAuthStatus(lastAuthStatus); renderAccount(null); refreshDrive();
}
/* ---- 顶栏全局状态胶囊（监听/上传/风控） ---- */
async function updateStatusCapsule(){
  const cap=el("statusCapsule"); if(!cap) return;
  const [w, u] = await Promise.all([
    call("watcher_status").catch(()=>null),
    call("upload_status").catch(()=>null),
  ]);
  let segs=0;
  const wr = !!(w && w.success && w.data && w.data.running);
  const cw=el("capWatch"); cw.textContent = wr ? "● 监听中" : ""; cw.hidden = !wr; if(wr) segs++;
  const ud = (u && u.success) ? u.data : null;
  const act = ud ? (Number(ud.active)||0) : 0, pend = ud ? (Number(ud.pending)||0) : 0;
  const cu=el("capUpload"); cu.textContent = (act+pend)>0 ? `⇧ 上传 ${act}${pend>0?`+${pend}`:""}` : ""; cu.hidden = (act+pend)===0; if((act+pend)>0) segs++;
  updateMainAction(act, pend);
  // C1：停在上传页时，统计栏复用这同一份 upload_status 刷新；否则只有进页那一次 uploadStatus() 写过，
  // 之后「进行中/待处理/风险」冻结旧值，和顶部胶囊实时值矛盾。
  const upTab = el("tab-upload");
  if (ud && upTab && !upTab.hidden){
    bumpStat("upStatActive", act);
    bumpStat("upStatPending", pend);
    const upDot = el("upDot"); if (upDot) upDot.classList.toggle("on", act > 0);
    void refreshUploadFailures({ onlyIfChanged: true });   // 数量没变就不重渲染表格，避免打断正在点「重试/忽略」的用户
  }
  const rk = (ud && ud.risk) || (w && w.success && w.data && w.data.risk) || null;
  const cr=el("capRisk");
  if(rk && rk.limited){ const min=Math.ceil((rk.remaining_ms||0)/60000); cr.textContent=`🛡 风控暂停 ${min}分`; cr.hidden=false; segs++; }
  else { cr.textContent=""; cr.hidden=true; }
  cap.hidden = segs===0;
}
function setAuth(text, on){
  // 兼容旧调用：由 renderAccount 接管；不涉及 authLine（已移除）
  lastAuthStatus = on ? { authenticated:true, auth_mode:"cookie" } : { authenticated:false };
  qrAuthExpired = false;
  applyAuthStatus(lastAuthStatus);
  renderAccount(on ? { authenticated:true, user_id: String(text||"").replace(/^已登录（用户 |）$/g,"") } : null);
}

/* ---- 主题：亮色 / 暗色 / 跟随系统 ----
   三档只存用户偏好（localStorage: p115.theme），实际渲染由 resolveTheme 折算成
   data-theme=light|dark；首帧已在 <head> 的内联脚本里定好，这里只负责后续切换与按钮态。 */
const THEME_KEY = "p115.theme";
const THEME_PREFS = ["light", "dark", "system"];
function themeMql(){ return window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null; }
function themePref(){
  try { const v = localStorage.getItem(THEME_KEY); return THEME_PREFS.indexOf(v) >= 0 ? v : "system"; }
  catch (e) { return "system"; }
}
function resolveTheme(pref){
  if (pref === "light" || pref === "dark") return pref;
  const m = themeMql();
  return m && m.matches ? "light" : "dark";   // 读不到系统偏好时按暗色（与旧版观感一致）
}
function applyTheme(pref){
  const eff = resolveTheme(pref);
  const root = document.documentElement;
  root.setAttribute("data-theme-pref", pref);
  root.setAttribute("data-theme", eff);
  document.querySelectorAll("#themePick [data-theme-pref]").forEach(function(b){
    b.setAttribute("aria-pressed", String(b.getAttribute("data-theme-pref") === pref));
  });
}
function setThemePref(pref){
  if (THEME_PREFS.indexOf(pref) < 0) return;
  try { localStorage.setItem(THEME_KEY, pref); } catch (e) {}
  applyTheme(pref);
}
function initTheme(){
  applyTheme(themePref());
  const m = themeMql();
  if (m){
    const onSys = function(){ if (themePref() === "system") applyTheme("system"); };
    if (m.addEventListener) m.addEventListener("change", onSys);
    else if (m.addListener) m.addListener(onSys);
  }
  const pick = el("themePick");
  if (pick) pick.addEventListener("click", function(ev){
    const btn = ev.target && ev.target.closest ? ev.target.closest("[data-theme-pref]") : null;
    if (btn) setThemePref(btn.getAttribute("data-theme-pref"));
  });
}

document.addEventListener("input", function(ev){
  const wrap = ev.target && ev.target.closest && ev.target.closest(".search-input");
  if (!wrap) return;
  const btn = wrap.querySelector(".search-clear");
  if (btn) btn.hidden = !String(ev.target.value || "").trim();
});
document.addEventListener("click", function(ev){
  const btn = ev.target && ev.target.closest && ev.target.closest(".search-clear");
  if (!btn) return;
  const wrap = btn.parentElement, input = wrap && wrap.querySelector("input");
  if (!input) return;
  input.value = "";
  btn.hidden = true;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.focus();
});
async function boot(){
  initTheme();
  await refreshDrive();
  const s = await call("status");
  if (s.success && s.data){ lastAuthStatus=s.data; applyAuthStatus(lastAuthStatus); renderAccount(s.data); }
  else { lastAuthStatus=null; applyAuthStatus(null); renderAccount(null); }
  await loadSettings();
  updateStatusCapsule();
  bindLiveValidation();
  setInterval(updateStatusCapsule, 8000);
  startWatchPolling();   // 监听状态全站统一轮询（上传页与设置页共用同一份数据）
  initLogFollow();
  pollLog();
  /* 设置页不再折叠说明：所有描述直接显示 */
  // 宽度变化后重新判定自适应行（手机横竖屏切换 / 窗口缩放）
  let logCompactTimer = null;
  window.addEventListener("resize", function(){
    clearTimeout(logCompactTimer);
    logCompactTimer = setTimeout(function(){ try { applyLogCompact(el("recordsTimeline")); } catch (e) {} }, 150);
  });

  setInterval(pollLog, 4000);
  // C4：签到/STRM 投影卡自身没有轮询，停在页上时后台完成签到或对比也不会更新。
  // 只刷新「只读」数据，不重渲染配对卡片（避免覆盖未保存的编辑）。
  function refreshPassiveTabData(){
    if (document.hidden) return;
    const si = el("tab-signin"), lk = el("tab-link");
    if (si && !si.hidden) refreshSigninStatus();
    if (lk && !lk.hidden) void loadProjectionCompare();
  }
  setInterval(refreshPassiveTabData, 60000);
  document.addEventListener("visibilitychange", function(){ if (!document.hidden) refreshPassiveTabData(); });
  window.addEventListener("focus", refreshPassiveTabData);
  // 页面隐藏时停止处理队列轮询；回到前台且仍在查重页时立即拉一次再恢复。
  document.addEventListener("visibilitychange", () => {
    if (document.hidden){ stopDupQueuePoll(); return; }
    if (dupTabVisible()) void loadDupQueue();
  });
}
document.querySelectorAll("#tabs button").forEach(b=>b.onclick=()=>{
  const prevTabBtn = document.querySelector("#tabs button.active");
  if (prevTabBtn && prevTabBtn.dataset.tab === "records" && b.dataset.tab !== "records") captureLogView();
  document.querySelectorAll("#tabs button").forEach(x=>{
    x.classList.remove("active");
    if (x.hasAttribute("aria-current")) x.removeAttribute("aria-current");
  });
  b.classList.add("active");
  b.setAttribute("aria-current", "page");
  el("pageTitle").textContent = TITLES[b.dataset.tab] || "";
  // 离开 STRM 页：停止后台任务轮询并隐藏进度卡，避免隐藏页持续请求
  if (b.dataset.tab !== "link"){ stopStrmJobPoll(true); stopStrmDeletePoll(); }
  document.querySelectorAll("section").forEach(s=>s.hidden=true);
  el("tab-"+b.dataset.tab).hidden=false;
  // 日志页：进入时只拉当前子页签需要的数据（日志=多拉一次；历史=2 个请求），另一子页切过去时再拉
  if (b.dataset.tab === "records"){
    enterRecords();
    // 页签刚显示时容器才有宽度，这时再判一次自适应行
    setTimeout(function(){ try { applyLogCompact(el("recordsTimeline")); } catch (e) {} }, 60);
    setTimeout(function(){ try { applyLogCompact(el("recordsTimeline")); } catch (e) {} }, 400);
  }
  if (b.dataset.tab === "dup"){ loadDupPage(); loadDupQueue(); }
  else { stopDupQueuePoll(); stopDupCloudPolls(); closeDupGroupDialog(false); }
  if (b.dataset.tab === "upload"){ loadMappings(); loadExtensions(); startWatchPolling(); uploadStatus(); }
  if (b.dataset.tab === "settings"){ loadMappings(); loadExtensions(); loadStrmMappings(); startStrmDeletePoll(); startWatchPolling(); }
  if (b.dataset.tab === "link"){ loadStrmMappings(); startStrmDeletePoll(); void resumeStrmJob(); void loadRetransfer(); void loadProjectionCompare(); }
  if (b.dataset.tab === "signin"){ refreshSigninRange(); refreshSigninStatus(); }
  // 不再自动聚焦输入框：避免切到设置页时手机弹出输入法；用户手动点输入框才聚焦
});

/* ---- 日志页：纯运行日志流；进入页时拉一次并吸附底部 ---- */
let logSavedScrollTop = 0, logSavedFollowPaused = false, logSavedAtBottom = true;
let logPinUntil = 0;   // 首次渲染后的一小段「强制贴底」窗口
function captureLogView(){
  const box = el("recordsTimeline");
  if (!box) return;
  logSavedScrollTop = box.scrollTop;
  logSavedAtBottom = (box.scrollHeight - box.scrollTop - box.clientHeight) <= 8;
  logSavedFollowPaused = logFollowPaused;
}
async function enterRecords(){
  await pollLog();
  const box = el("recordsTimeline");
  if (box){
    logScrollGuardUntil = logNow() + 200;
    if (logSavedAtBottom){
      logFollowPaused = false;
      box.scrollTop = box.scrollHeight;
    } else {
      logFollowPaused = logSavedFollowPaused;
      box.scrollTop = logSavedScrollTop;
    }
    logFollowBtn();
  }
}

/* ---- 网盘：新建文件夹 / 重命名（接 disk_mkdir / disk_rename）---- */
let _nameDlgResolve = null;

/** 名称校验：非空、不含非法字符、不是 . / ..、长度 ≤200 */
function validateDiskName(raw) {
  const v = String(raw == null ? "" : raw).trim();
  if (!v) return{  ok: false, msg: "名称不能为空" };
  if (v === "." || v === "..") return{  ok: false, msg: "名称不能是 . 或 .." };
  if (/[\\/:*?"<>|]/.test(v)) return{  ok: false, msg: '名称不能包含 / \\ : * ? " < > |' };
  if (/[\u0000-\u001f]/.test(v)) return{  ok: false, msg: "名称不能包含控制字符" };
  if (v.length > 200) return{  ok: false, msg: "名称过长（最多 200 个字符）" };
  return{  ok: true, value: v };
}

function bindNameDialog() {
  const box = el("nameDialog");
  if (!box || box.dataset.bound === "1") return;
  box.dataset.bound = "1";
  el("nameDialogCancel").addEventListener("click", function (){  closeNameDialog(null); });
  el("nameDialogOk").addEventListener("click", submitNameDialog);
  el("nameDialogInput").addEventListener("keydown", function (ev) {
    if (ev.key === "Enter") {
      ev.preventDefault();
      submitNameDialog();
    }
  });
  box.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") {
      ev.preventDefault();
      closeNameDialog(null);
      return;
    }
    if (ev.key !== "Tab") return;
    const items = box.querySelectorAll("button:not([hidden]), input:not([hidden])");
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (ev.shiftKey && document.activeElement === first) {
      ev.preventDefault();
      last.focus();
    } else if (!ev.shiftKey && document.activeElement === last) {
      ev.preventDefault();
      first.focus();
    }
  });
  box.addEventListener("click", function (ev) {
    if (ev.target === box) closeNameDialog(null);
  });
}

function openNameDialog(opts) {
  bindNameDialog();
  const box = el("nameDialog");
  if (!box) return Promise.resolve(null);
  if (_nameDlgResolve) {
    _nameDlgResolve(null);
    _nameDlgResolve = null;
  }
  el("nameDialogTitle").textContent = opts.title || "输入名称";
  el("nameDialogDesc").textContent = opts.desc || "";
  el("nameDialogLabel").textContent = opts.label || "名称";
  el("nameDialogInput").value = opts.value || "";
  el("nameDialogHint").hidden = true;
  el("nameDialogHint").textContent = "";
  el("nameDialogOk").textContent = opts.okText || "确定";
  box.hidden = false;
  const input = el("nameDialogInput");
  input.focus({ preventScroll: true });
  try {
    input.setSelectionRange(0, String(input.value).length);
  } catch (e) {
    /* 选区失败忽略 */
  }
  return new Promise(function (resolve) {
    _nameDlgResolve = resolve;
  });
}

function submitNameDialog() {
  const checked = validateDiskName(el("nameDialogInput").value);
  if (!checked.ok) {
    const hint = el("nameDialogHint");
    hint.textContent = checked.msg;
    hint.hidden = false;
    el("nameDialogInput").focus({ preventScroll: true });
    return;
  }
  closeNameDialog(checked.value);
}

function closeNameDialog(value) {
  const box = el("nameDialog");
  if (box) box.hidden = true;
  const done = _nameDlgResolve;
  _nameDlgResolve = null;
  if (done) done(value == null ? null : value);
}

/** 行内「重命名」：直接对指定那一行改名（不依赖任何选中态） */
async function renameRow(fileId, oldName) {
  const name = await openNameDialog({
    title: "重命名",
    desc: "原名称：" + (oldName || ""),
    label: "新名称",
    value: oldName || "",
    okText: "改名",
  });
  if (name == null) return;
  if (name === oldName) {
    showToast("新名称与原名称一样，未做修改");
    return;
  }
  const r = await call("disk_rename", "POST", { file_id: fileId, name: name });
  showToast(r.message || (r.success ? "已重命名" : "重命名失败"), r.success);
  if (r.success) refreshDrive();
}

async function diskMkdirFlow() {
  const name = await openNameDialog({ title: "新建文件夹", desc: "在当前位置新建一个文件夹", label: "文件夹名称", okText: "创建" });
  if (name == null) return;
  const r = await call("disk_mkdir", "POST", { cid: cid, name: name });
  showToast(r.message || (r.success ? "已新建文件夹" : "新建失败"), r.success);
  if (r.success) refreshDrive();
}

/* ---- 网盘 ---- */
// stack 记录从根到当前目录的 id 链（不含根 0）；nameStack 同步记录目录名用于路径显示；cid 是当前目录 id。
let cid="0", stack=[], nameStack=[];
const ICON_DIR = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';
const ICON_FILE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/></svg>';
/** 面包屑层级：根 + 各级祖先 + 当前目录（id 全部来自导航时记录的 stack/nameStack，不靠拼接猜 id） */
let crumbExpanded = false;
function crumbSegments() {
  const segs = [{ id: "0", name: "根目录" }];
  if (nameStack.length) {
    for (let i = 0; i < nameStack.length; i += 1) {
      const id = (i === nameStack.length - 1) ? cid : stack[i + 1];
      segs.push({ id: id, name: nameStack[i] });
    }
  } else if (cid !== "0") {
    segs.push({ id: cid, name: "当前目录" });   // 无回溯信息时不猜层级
  }
  return segs;
}

function renderDriveCrumb() {
  const node = el("crumb");
  const upBtn = el("upBtn");
  if (upBtn) upBtn.disabled = stack.length === 0;
  if (!node) return;
  const segs = crumbSegments();
  const last = segs.length - 1;
  const needEllipsis = segs.length > 4 && !crumbExpanded;
  const order = needEllipsis
    ? [0, 1, -1, last - 1, last]
    : segs.map(function (_, i) { return i; });
  const parts = [];
  order.forEach(function (idx, pos) {
    if (pos > 0) parts.push('<span class="crumb-sep" aria-hidden="true">/</span>');
    if (idx === -1) {
      parts.push('<button type="button" class="crumb-seg crumb-more" data-crumb-expand="1" ' +
        'aria-label="展开全部层级" title="展开全部层级">…</button>');
      return;
    }
    const seg = segs[idx];
    if (idx === last) {
      parts.push('<span class="crumb-seg crumb-now" aria-current="page" title="' +
        escAttr(seg.name) + '">' + esc(seg.name) + '</span>');
    } else {
      parts.push('<button type="button" class="crumb-seg" data-crumb-idx="' + idx +
        '" data-crumb-id="' + escAttr(String(seg.id)) + '" title="' + escAttr(seg.name) + '">' +
        esc(seg.name) + '</button>');
    }
  });
  node.innerHTML = parts.join("");
  node.title = "/" + nameStack.join("/");
  node.classList.toggle("is-expanded", crumbExpanded);
}

/** 跳到某一级：按层级裁掉后面的 stack/nameStack（id 来自记录，不重新推导） */
function gotoCrumb(idx) {
  const segs = crumbSegments();
  const seg = segs[idx];
  if (!seg) return;
  if (idx === segs.length - 1 && String(seg.id) === String(cid)) return;   // 当前级不可点
  crumbExpanded = false;
  if (idx === 0) {
    cid = "0";
    stack = [];
    nameStack = [];
  } else {
    const k = idx - 1;
    nameStack = nameStack.slice(0, k + 1);
    stack = stack.slice(0, k);
    cid = String(seg.id);
  }
  refreshDrive();
}

function bindDriveCrumb() {
  const node = el("crumb");
  if (!node || node.dataset.bound === "1") return;
  node.dataset.bound = "1";
  node.addEventListener("click", function (ev) {
    if (ev.target.closest("[data-crumb-expand]")) {
      crumbExpanded = true;
      renderDriveCrumb();
      return;
    }
    const btn = ev.target.closest("button[data-crumb-idx]");
    if (btn) { ev.preventDefault(); gotoCrumb(Number(btn.dataset.crumbIdx)); }
  });
}

let driveLoadSeq=0;
async function refreshDrive(){
  const seq=++driveLoadSeq;
  closeLinkResult(); renderDriveCrumb();
  const sk = el("driveSkeleton"), empty = el("driveEmpty");
  if (sk) sk.hidden = false;
  const r = await call("disk_list?cid="+encodeURIComponent(cid));
  if (seq!==driveLoadSeq) return;
  if (sk) sk.hidden = true;
  const tb = el("driveTable").querySelector("tbody");
  tb.innerHTML="";
  if (!r.success || !r.data || !Array.isArray(r.data.items)){
    el("driveTable").hidden=true;
    // 登录过期只能从接口报错识别：status 的 authenticated 仅代表凭据存在。
    // 命中后置粘性标记，避免随后仍报 authenticated:true 的 status 把按钮回藏。
    const msg = String(r.message || "");
    if (/(重新扫码|重新登录|登录超时|登录状态已失效|授权已失效|Cookie 已失效|未登录)/.test(msg)) qrAuthExpired=true;
    applyAuthStatus(lastAuthStatus);
    if (empty){ empty.className="empty-state empty-no-data"; empty.hidden=false;
      el("driveEmptyTitle").textContent="加载失败";
      el("driveEmptyDesc").innerHTML = esc(r.message||"加载失败")+" · <a href=\"javascript:void(0)\" onclick=\"refreshDrive()\">重试</a>"; }
    return;
  }
  if (qrAuthExpired){ qrAuthExpired=false; applyAuthStatus(lastAuthStatus); }
  if (!r.data.items.length){
    el("driveTable").hidden=true;
    if (empty){ empty.className="empty-state empty-no-data"; empty.hidden=false;
      el("driveEmptyTitle").textContent="空目录";
      el("driveEmptyDesc").textContent="当前目录没有可显示的内容"; }
    return;
  }
  el("driveTable").hidden=false;
  if (empty) empty.hidden=true;
  // TODO（长列表虚拟化）：大目录（>2000 项）全量渲染 DOM 会卡顿；未来可改为
  // 分页/虚拟滚动 + 全表事件委托，当前保持直接渲染（目录页每次最多 1150 项）。
  for (const it of r.data.items){
    if (!it || typeof it !== "object") continue;
    const tr=document.createElement("tr");
    if (it.is_dir) tr.classList.add("row-is-dir");   // 仅作行级语义标记：绝不参与布局，避免与 .row-dir 图标容器样式撞车
    const glyph = it.is_dir ? ICON_DIR : ICON_FILE;
    const name=it.name;
    const size=it.is_dir?"":fmtSize(it.size);
    // 长文案 / 手机短文案两套：只换字，功能与 aria-label 全称不变
    const lbl = (full, short) => `<span class="lbl-full">${full}</span><span class="lbl-short">${short}</span>`;
    const lnk = it.pickcode
      ? `<button class="btn btn-sm" data-link="${escjs(it.pickcode)}" aria-label="获取下载链接" aria-expanded="false">${lbl("取链", "取链")}</button>`
      : "";
    const rn = `<button class="btn btn-sm" data-rename="${escjs(it.id)}" aria-label="重命名">${lbl("重命名", "改名")}</button>`;
    const rm = `<button class="btn btn-sm btn-danger" data-del="${escjs(it.id)}" aria-label="删除">${lbl("删除", "删除")}</button>`;
    let action;
    if (it.is_dir){ 
      action=rn + rm;   // 目录：单击整行即进入，无需「打开」按钮
    } else{ 
      action=lnk + rn + rm;
    }
    tr.innerHTML=`<td class="name"><span class="glyph">${glyph}</span><span class="name" title="${escAttr(name)}">${esc(name)}</span></td>`+
                 `<td class="col-size size num"><span class="size">${size}</span></td>`+
                 `<td class="col-mtime">${esc(fmtMtime(it.mtime))}</td>`+
                 `<td class="ops">${action}</td>`;
    tr.addEventListener("click", (ev)=>{
      const lk=ev.target.closest("button[data-link]");
      if (lk){ ev.stopPropagation(); fetchLink(lk.dataset.link, it.name, lk); return; }
      const del=ev.target.closest("button[data-del]");
      if (del) { ev.stopPropagation(); deleteItem(del.dataset.del, it.name, !!it.is_dir); return; }
      const rnm=ev.target.closest("button[data-rename]");
      if (rnm) { ev.stopPropagation(); renameRow(rnm.dataset.rename, it.name); return; }
      // 恢复原行为：点目录行直接进入；文件行不加行级动作（用行内按钮）
      if (it.is_dir) enterDir(it.id, it.name);
    });
    if (it.is_dir) makeRowInteractive(tr, ()=>enterDir(it.id, it.name));
    tb.appendChild(tr);
  }
}
function fmtMtime(m){
  let n=Number(m);
  if (!n || isNaN(n)) return "—";
  if (n < 1e12) n *= 1000;   // server diskList 返回秒级时间戳
  const d=new Date(n);
  return isNaN(d.getTime()) ? "—" : d.toLocaleString();
}
let driveLinkTrigger=null;
async function fetchLink(pc, name, trigger){
  if (driveLinkTrigger===trigger){ closeLinkResult(true); return; }
  closeLinkResult();
  const slot=el("driveLinkSlot");
  slot.append(el("driveLinkTemplate").content.cloneNode(true));
  slot.hidden=false;
  driveLinkTrigger=trigger; trigger.setAttribute("aria-expanded","true");
  const card=el("linkResultCard");
  el("linkResultName").textContent = name ? ("取链："+name) : "取链结果";
  el("linkResultInput").value="获取中…";
  el("linkResultName").title=el("linkResultName").textContent;
  const r=await call("link?pickcode="+encodeURIComponent(pc));
  if (!card.isConnected) return;
  if (r.success && r.data && (r.data.redirect_url || r.data.url)){
    el("linkResultInput").value = r.data.redirect_url || r.data.url;
    el("linkResultInput").focus({preventScroll:true}); el("linkResultInput").select();
  } else {
    el("linkResultInput").value = r.message || "获取失败";
    showToast(r.message || "获取链接失败");
  }
}
function closeLinkResult(restoreFocus=false){
  const slot=el("driveLinkSlot");
  slot.hidden=true; slot.replaceChildren();
  if (driveLinkTrigger){
    driveLinkTrigger.setAttribute("aria-expanded","false");
    if (restoreFocus) driveLinkTrigger.focus({preventScroll:true});
    driveLinkTrigger=null;
  }
}
function copyLinkResult(){
  const inp=el("linkResultInput"), val=inp.value||"";
  if(!val) return;
  const done=()=>showToast("链接已复制");
  if (navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(val).then(done).catch(()=>{
      inp.focus(); inp.select();
      try{ document.execCommand("copy"); done(); }catch(e){}
    });
  } else {
    inp.focus(); inp.select();
    try{ document.execCommand("copy"); done(); }catch(e){}
  }
}
function enterDir(id, name){ stack.push(cid); nameStack.push(String(name ?? id)); cid=id; refreshDrive(); }
function goUp(){ if (stack.length){ cid=stack.pop(); nameStack.pop(); refreshDrive(); } }
bindDriveCrumb();   // 面包屑点（一次性绑定）

/** 目录删除预览：用 disk_list 拉一次目录内容（前 15 项 + 总数/合计大小/子目录数） */
async function loadDirPreview(dirId) {
  setPhraseDialogPreview("loading", '<div class="muted">正在读取目录内容…</div>');
  let r;
  try {
    r = await call("disk_list?cid=" + encodeURIComponent(dirId));
  } catch (e) {
    r = { success: false, message: (e && e.message) || "网络异常" };
  }
  const box = el("uiDialogPreview");
  if (!box || box.hidden) return;   // 弹窗已关闭，丢弃结果
  if (!r || !r.success || !r.data || !Array.isArray(r.data.items)) {
    setPhraseDialogPreview("error", '<div class="err" style="margin:0">目录内容加载失败：' +
      esc((r && r.message) || "未知错误") +
      '。为避免误删，已禁止删除，请关闭后重试。</div>');
    return;
  }
  const items = r.data.items || [];
  const dirs = items.filter(function (i) { return i && i.is_dir; });
  const files = items.filter(function (i) { return i && !i.is_dir; });
  // C3：后端目录项 size 恒为 0，bytes 只是本目录直属文件之和，子目录下的大小无法在纯前端拿到；
  // 因此不写「合计」，避免把「直属文件大小」误当成整棵目录的总量。
  const bytes = files.reduce(function (sum, i) { return sum + (Number(i.size) || 0); }, 0);
  const LIMIT = 15;
  const shown = items.slice(0, LIMIT);
  const rows = shown.map(function (i) {
    return '<div style="display:flex;gap:6px;align-items:baseline;padding:1px 0">' +
      '<span class="muted" style="flex:none">' + (i.is_dir ? "目录" : "文件") + '</span>' +
      '<span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' +
        escAttr(i.name || "") + '">' + esc(i.name || "") + '</span>' +
      '<span class="muted" style="flex:none">' + (i.is_dir ? "" : fmtSize(i.size)) + '</span></div>';
  }).join("");
  const sizeText = dirs.length
    ? '直属文件 ' + fmtSize(bytes) + '（不含子目录）'
    : '共 ' + fmtSize(bytes);
  const summary = '<div style="margin-bottom:4px"><b>共 ' + items.length + ' 项</b>：' +
    files.length + ' 个文件 · ' + dirs.length + ' 个子目录 · ' + sizeText + '</div>';
  const more = items.length > shown.length
    ? '<div class="muted" style="margin-top:4px">还有 ' + (items.length - shown.length) + ' 项未显示</div>'
    : "";
  const dirWarn = dirs.length ? '<div class="warn" style="margin:4px 0 0">含 ' + dirs.length + ' 个子目录，删除会一并删除</div>' : "";
  const emptyHint = items.length ? "" : '<div class="muted">目录为空</div>';
  setPhraseDialogPreview("ok", summary + rows + emptyHint + more + dirWarn);
}

async function deleteItem(id, name, isDir){
  const kind = isDir ? "文件夹" : "文件";
  const shown = name || id;
  // 不再要求打字口令，只保留一次确认弹窗；但后果必须写清：删什么、连带删什么、能不能恢复。
  const desc = isDir
    ? "删除网盘文件夹「" + shown + "」：该文件夹本身、它下面的所有子文件夹和所有文件都会被删除，" +
      "不是只删空目录。\n" +
      "能恢复：这些内容都会进 115 回收站，可从回收站找回（应用里没有撤销按钮）。\n" +
      "另外，本地对应的 STRM 记录会一起失效，不会残留指向已删除文件的记录。"
    : "删除网盘文件「" + shown + "」：只删这一个文件，不动同目录的其它文件。\n" +
      "能恢复：文件会进 115 回收站，可从回收站找回（应用里没有撤销按钮）。\n" +
      "另外，本地对应的 STRM 记录会一起失效，不会残留指向已删除文件的记录。";
  const dlg = openPhraseDialog({
    title: "删除" + kind + " · " + shown,
    desc: desc,
    okText: "确认删除",
  });
  if (isDir) loadDirPreview(id);   // 打开即拉一次目录内容做预览（失败则禁止确认）
  const confirmed = await dlg;
  if (!confirmed) return;
  const r=await call("disk_delete","POST",{file_ids:[id]});
  showToast(r.message||(r.success?"已删除":"删除失败"),r.success); refreshDrive();
}

/* ---- 二维码 ---- */
let qrPolling=false, qrTimer=null;
let qrClientType = "alipaymini";
function showQrErr(msg){ el("qrErr").textContent=msg; el("qrErr").hidden=false; }
function hideQrErr(){ el("qrErr").hidden=true; }
async function renderQrCanvas(content){
  const cv = el("qrCanvas");
  const loading = el("qrLoading");
  if (!content){ loading.style.display="none"; showQrErr("二维码内容为空"); return; }
  try {
    const width = Math.min(240, Math.max(180, Number(cv.width) || 240));
    await QRCode.toCanvas(cv, content, { width, margin: 1, errorCorrectionLevel: "M" });
    cv.style.display = "block";
    loading.style.display = "none";
    hideQrErr();
  } catch (e) {
    console.error("QR 渲染失败:", e);
    loading.style.display = "none";
    showQrErr("二维码渲染失败：" + (e.message || e));
  }
}
function openQr(){
  el("qrOverlay").hidden=false;
  hideQrErr();
  // 先展示方式选择，canvas 隐藏
  el("qrCanvas").style.display="none";
  el("qrLoading").style.display="block";
  el("qrLoading").textContent="获取二维码…";
  el("qrHint").textContent="请选择登录方式";
  qrPolling=false;
  if (qrTimer){ clearTimeout(qrTimer); qrTimer=null; }
  fetchQr();
}
async function fetchQr(){
  const loading = el("qrLoading");
  loading.style.display="block"; loading.textContent="获取二维码…";
  el("qrCanvas").style.display="none";
  hideQrErr();
  if (qrTimer){ clearTimeout(qrTimer); qrTimer=null; }
  let lastErr = "";
  for (let retry = 0; retry < 2; retry++){
    if (retry > 0) await new Promise(r => setTimeout(r, 1500));
    const r = await call("qrcode?client_type=" + encodeURIComponent(qrClientType));
    if (r.success && r.data && r.data.content){
      el("qrHint").textContent = "请使用对应的 115 客户端扫描二维码";
      renderQrCanvas(r.data.content);
      qrPolling = true;
      pollLogin(3000);
      return;
    }
    lastErr = r.message || "获取二维码失败";
  }
  // 两次都失败才显示错误
  loading.style.display="none";
  showQrErr(lastErr);
}
async function pollLogin(ms){
  if (!qrPolling) return;
  try {
    const r = await call("check_login");
    // 后端 ok() 包装：{success:true, data:{status, tip}}；error() 包装：{success:false, message}
    const st = r && r.success && r.data ? r.data.status : null;
    if (st === 2){
      qrPolling=false;
      if (qrTimer){ clearTimeout(qrTimer); qrTimer=null; }
      el("qrOverlay").hidden=true;
      setAuth("已登录", true);
      refreshDrive();
      return;
    }
    if (st === -2){
      qrPolling=false;
      showQrErr("二维码已过期，请点刷新二维码");
      return;
    }
    if (st === 1){
      el("qrHint").textContent = "已扫码，请在手机上确认…";
    } else if (st === 0){
      el("qrHint").textContent = "等待扫码…";
    } else if (r && !r.success){
      // 状态查询失败（超时/网络），静默继续轮询，不误导用户
      el("qrHint").textContent = "正在检查登录状态…";
    }
  } catch (e) { /* check_login 网络异常忽略，继续轮询 */ }
  if (qrPolling && ms) qrTimer = setTimeout(()=>pollLogin(ms), ms);
}
function closeQr(){
  qrPolling=false;
  if (qrTimer){ clearTimeout(qrTimer); qrTimer=null; }
  el("qrOverlay").hidden=true;
}
// 登录方式选择
document.querySelectorAll("#qrMethods button").forEach(b=>{
  b.onclick = ()=>{
    document.querySelectorAll("#qrMethods button").forEach(x=>x.classList.remove("on"));
    b.classList.add("on");
    qrClientType = b.dataset.ct;
    fetchQr();
  };
});

/* ---- 上传 ---- */
// ---- 上传配对卡片管理器 ----
let mappingCards = [];          // 本地缓存 [{id,name,source,target_cid,target_path,enabled}]
let activeEditRef = null;       // 当前正在编辑的卡片对象引用（选择器回填目标）
// 不用 id 匹配：新卡片 id 为空串，保存后 id 更新+重渲染会使 id 匹配失效，
// 导致「确认后不生效」。直接用对象引用，保存/重渲染均不受影响。
function activeEditMapping(){ return activeEditRef; }
function escAttr(s){ return esc(String(s ?? "")); }
let _mappingOrig = null;          // 上次保存后的配对快照（JSON），用于放弃/回滚
let _deletedMappingIds = [];      // 草稿中已移除、保存时才真正删除的 id
async function loadMappings(){
  const r = await call("upload_mappings");
  mappingCards = (r.success && r.data && Array.isArray(r.data.mappings)) ? r.data.mappings : [];
  for (const m of mappingCards) m._saved = true;
  _mappingOrig = JSON.stringify(mappingCards);
  _deletedMappingIds = [];
  renderMappingCards();
  return r;
}
/* 配对草稿：新增/改名/启停/换目录只改内存，点「保存上传」才落库 */
function markMappingDraft(m){
  if (m) m._saved = false;
  markDirty("upload");
  refreshMappingStatusCells();
  var db = el("mappingDiscardBtn"); if (db) db.hidden = false;
}
function rollbackMappingDraft(){
  if (_mappingOrig) {
    try { mappingCards = JSON.parse(_mappingOrig); } catch (e) { /* 忽略 */ }
    for (const m of mappingCards) m._saved = true;
  }
  _deletedMappingIds = [];
  renderMappingCards();
  refreshMappingStatusCells();
}
function discardMappingChanges(){
  rollbackMappingDraft();
  clearDirty("upload", true);
  var db = el("mappingDiscardBtn"); if (db) db.hidden = true;
  showToast("已放弃配对改动", true);
}
async function commitMappingDraft(){
  // 先删后存：删除已移除的，再保存新增/改过的
  for (const id of _deletedMappingIds) {
    const r = await call("delete_upload_mapping", "POST", { id });
    if (!r || !r.success) return { ok:false, reason:"移除配对失败：" + friendlyError(r) };
  }
  for (const m of mappingCards) {
    if (!m || m._saved === true && m.id) continue;
    const r = await call("save_upload_mapping", "POST", {
      id: m.id || "",
      name: m.name || "未命名配对",
      source: m.source || "",
      target_cid: m.target_cid || "0",
      target_path: m.target_path || "/",
      enabled: m.enabled !== false,
    });
    if (!r || !r.success) return { ok:false, reason:"保存配对失败：" + friendlyError(r) };
    if (!m.id && r.data && r.data.id) m.id = r.data.id;
  }
  return { ok:true };
}
// 上传页只读摘要 → 跳到设置页「上传」组管理配对
function gotoSettingsUpload(){
  const btn = document.querySelector('#tabs button[data-tab="settings"]');
  if (btn) btn.click();
  const grp = el("advUploadExt");
  if (grp && grp.scrollIntoView) grp.scrollIntoView({ block: "start" });
}
/* ---- 高级：上传扩展名（upload_media_extensions / upload_sidecar_extensions） ---- */
async function loadExtensions(){
  const r = await call("get_config");
  if(!r.success || !r.data) return;
  const d = r.data;
  el("uploadIncludeSidecars").checked = d.upload_include_sidecars !== false;
  el("mediaExtensions").value = d.upload_media_extensions || "";
  el("sidecarExtensions").value = d.upload_sidecar_extensions || "";
}
// 上传附属文件开关：即时保存（upload_include_sidecars 由本页唯一持有）
/* 手动保存模式：控件 onchange 只标记，各页设置区底部「保存设置」统一提交 */

// 组内保存与「保存全部更改」并存；settings=运行组，notify=通知组（两组的字段不再混存）
const SAVE_BTN = { upload:"uploadSaveBtn", signin:"signinSaveBtn", strm:"strmSaveBtn", settings:"runSaveBtn", notify:"appSaveBtn", mappings:"mappingSaveBtn" };
const SAVE_STATUS = { upload:"uploadCfgStatus", signin:"signinCfgStatus", strm:"strmCfgStatus", settings:"runCfgStatus", notify:"appCfgStatus" };
const AREA_NAME = { settings:"运行", notify:"通知", upload:"上传", strm:"STRM", signin:"签到" };
const SAVE_LABEL = { settings:"保存运行", notify:"保存通知", upload:"保存上传", strm:"保存 STRM", signin:"保存" };
const DIRTY = new Set();
const SAVE_FN = {
  settings:()=>saveRunCfg({ silent:true }),
  notify:()=>saveNotifyCfg({ silent:true }),
  upload:()=>saveUploadCfg({ silent:true }),
  strm:()=>saveStrmCfg({ silent:true }),
  signin:()=>saveSigninCfg({ silent:true }),
};
function updateDirtySummary(){
  const n = DIRTY.size, btn = el("saveAllBtn"), hint = el("settingsDirtyHint");
  const bar = el("settingsSaveBar");
  if (bar) bar.hidden = n === 0;   // 有改动才出现，无改动整条隐藏
  if (typeof document !== "undefined" && document.body) document.body.classList.toggle("has-savebar", n > 0);
  if (btn){
    btn.disabled = n === 0;
    btn.textContent = n === 0 ? "保存全部更改" : "保存全部更改（" + n + " 处）";
  }
  if (hint){
    hint.textContent = n === 0 ? "全部更改已保存"
      : "有 " + n + " 个区块未保存：" + Array.from(DIRTY).map(a=>AREA_NAME[a]||a).join("、");
  }
}
function markDirty(area){
  DIRTY.add(area);
  const b = el(SAVE_BTN[area]), st = el(SAVE_STATUS[area]);
  if (b){ b.textContent = SAVE_LABEL[area] || "保存设置"; b.classList.add("primary"); }
  if (st) st.textContent = "有未保存的更改";
  updateDirtySummary();
}
function clearDirty(area, silent){
  DIRTY.delete(area);
  const b = el(SAVE_BTN[area]), st = el(SAVE_STATUS[area]);
  if (b){ b.textContent = SAVE_LABEL[area] || "保存设置"; b.classList.remove("primary"); }
  if (st) st.textContent = "";
  updateDirtySummary();
  if (silent !== true) showToast("已保存",true);
}
let saveAllBusy = false;
async function saveAllCfg(){
  if (saveAllBusy) return;
  const areas = ["settings","notify","upload","strm","signin"].filter(a=>DIRTY.has(a));
  if (!areas.length){ showToast("没有需要保存的更改", true); return; }
  saveAllBusy = true;
  const btn = el("saveAllBtn");
  if (btn){ btn.disabled = true; btn.setAttribute("aria-busy","true"); btn.textContent = "正在保存…"; }
  const ok = [], fail = [];
  try {
    for (const area of areas){
      let res = null;
      try{ res = await SAVE_FN[area](); }
      catch (e){ res = { ok:false, reason:(e && e.message) ? e.message : "请求失败" }; }
      if (res && res.ok === true){ ok.push(area); clearDirty(area, true); }
      else fail.push({ area, reason:(res && res.reason) || "未知原因" });
    }
  } finally {
    saveAllBusy = false;
    if (btn) btn.removeAttribute("aria-busy");
    updateDirtySummary();
  }
  if (!fail.length){ showToast("已保存 " + ok.length + " 处更改", true); return; }
  const detail = fail.map(f => (AREA_NAME[f.area]||f.area) + "：" + f.reason).join("；");
  showToast("保存完成：成功 " + ok.length + " 处，失败 " + fail.length + " 处", false);
  if (typeof showErrorBar === "function") showErrorBar("settings", "保存失败 — " + detail);
}

/* ---- 1.6.3 危险组合预检（后端在 save_config / 配对保存里同样硬拦；这里只负责提前说清原因） ---- */
let cfgSnapshot = {};   // 最近一次 get_config 的只读快照（loadAppSettings 写入）
function normDirPath(v){ return String(v || "").trim().replace(/\\/g,"/").replace(/\/+$/,""); }
function dirsOverlap(a, b){
  const x = normDirPath(a), y = normDirPath(b);
  if (!x || !y) return "";
  if (x === y) return "两者是同一个目录 " + x;
  if (y.startsWith(x + "/")) return "输出目录位于本地目录内：" + y;
  if (x.startsWith(y + "/")) return "本地目录位于输出目录内：" + x;
  return "";
}
async function uploadDeleteSourceOverlap(){
  const [ru, rs] = await Promise.all([call("upload_mappings"), call("strm_mappings")]);
  const ups = (ru && ru.success && ru.data && ru.data.mappings || [])
    .filter(m => m && m.enabled !== false && m.source).map(m => m.source);
  const outs = (rs && rs.success && rs.data && rs.data.mappings || [])
    .filter(m => m && m.enabled !== false && m.target_dir).map(m => m.target_dir);
  for (const s of ups) for (const t of outs){
    const ov = dirsOverlap(s, t);
    if (ov) return { source: s, target: t, overlap: ov };
  }
  return null;
}
async function saveUploadCfg(opts){
  // 配对草稿先落库；失败回滚 UI 到上次保存的配对（其它上传设置不提交）
  try {
    const hasDraft = _deletedMappingIds.length > 0 || mappingCards.some((m) => m && (m._saved === false || !m.id));
    if (hasDraft) {
      const cr = await commitMappingDraft();
      if (!cr.ok) {
        rollbackMappingDraft();
        showErrorBar("upload", cr.reason, "upload");
        const st = el("uploadCfgStatus"); if (st) { st.textContent = cr.reason; st.style.color = "var(--danger)"; }
        return { ok:false, reason:cr.reason };
      }
      await loadMappings();
      refreshWatchStatus();
      var db = el("mappingDiscardBtn"); if (db) db.hidden = true;
    }
  } catch (err) {
    rollbackMappingDraft();
    const msg = "保存配对失败：" + (err && err.message ? err.message : err);
    showErrorBar("upload", msg, "upload");
    return { ok:false, reason:msg };
  }
  const e1 = validateField(el("mediaExtensions")), e2 = validateField(el("sidecarExtensions"));
  if (e1 || e2){ const msg = "请先修正表单：" + (e1 || e2); showErrorBar("upload", msg, "upload"); return { ok:false, reason:msg }; }
  const updates = {
    upload_include_sidecars: el("uploadIncludeSidecars").checked === true,
    upload_conflict_policy: el("upConflict").value,
    upload_risk_profile: el("upRisk").value,
    rate_limit_profile: el("rateLimit").value,
    upload_media_extensions: el("mediaExtensions").value.trim(),
    upload_sidecar_extensions: el("sidecarExtensions").value.trim(),
  };
  // 重传覆盖 × 反向删除可同开；这里只提示一句现状
  if (updates.upload_conflict_policy === "reupload" && cfgSnapshot.strm_reverse_delete === true){
    console.warn("[STRM] 重传覆盖与联动删网盘同时开启：两者可同开；联动删网盘会直接删网盘，程序自己删的会跳过");
  }
  const r = await call("save_config", "POST", updates);
  if (r.success){ cfgSnapshot.upload_conflict_policy = updates.upload_conflict_policy; clearDirty("upload", opts && opts.silent); hideErrorBar("upload"); return { ok:true }; }
  showErrorBar("upload", "保存失败：" + friendlyError(r), "upload");
  return { ok:false, reason:"保存失败：" + friendlyError(r) };
}
// 自动签到设置：和「立即签到」同一行，展开只在这行里长出控件，不把记录挤下去
function toggleSigninCfg() {
  const cfg = el("signinCfg"), btn = el("signinCfgToggle");
  if (!cfg) return;
  const open = cfg.hidden;
  cfg.hidden = !open;
  if (btn) btn.setAttribute("aria-expanded", String(open));
}

async function saveSigninCfg(opts){
  const range = el("checkinTimeRange").value.trim();
  const rangeMsg = validateField(el("checkinTimeRange"));
  if (rangeMsg || !/^\d{2}:\d{2}-\d{2}:\d{2}$/.test(range)) {
    const m = rangeMsg || "签到时段格式应为 HH:MM-HH:MM";
    setFieldHint(el("checkinTimeRange"), m);
    showErrorBar("signin", m, "signin");
    return { ok:false, reason:m };
  }
  const updates = {
    checkin_enabled: el("checkinEnabled").checked === true,
    checkin_time_range: range,
  };
  const r = await call("save_config", "POST", updates);
  if (r.success){
    clearDirty("signin", opts && opts.silent); refreshSigninRange(); hideErrorBar("signin");
    const at = el("signinSavedAt");
    if (at && !(opts && opts.silent)){
      const d = new Date();
      at.textContent = "已保存 " + String(d.getHours()).padStart(2,"0") + ":" + String(d.getMinutes()).padStart(2,"0");
      at.hidden = false;
    }
    return { ok:true };
  }
  showErrorBar("signin", "保存失败：" + friendlyError(r), "signin");
  return { ok:false, reason:"保存失败：" + friendlyError(r) };
}
async function saveStrmCfg(opts){
  const urlMsg = validateField(el("strmBaseUrl"));
  if (urlMsg){ showErrorBar("strm", urlMsg, "strmSave"); return { ok:false, reason:urlMsg }; }
  const updates = {
    strm_base_url: el("strmBaseUrl").value.trim(),
    strm_incremental: el("strmIncremental").checked === true,
    strm_copy_sidecar: el("strmAddSubtitles").checked === true,
    // 上传完成后的动作：在 STRM 页与生成/删除一起调（DOM 仍在上传语义下，键名不变）
    upload_generate_strm: el("upGenStrm").checked === true,
    upload_delete_source: el("upDelSrc").checked === true,
  };
  // 1.6.3：删源 × 与 STRM 输出目录重叠 = 下载→上传→删源→再下载的死循环，禁止保存
  if (updates.upload_delete_source){
    const hit = await uploadDeleteSourceOverlap();
    if (hit){
      await showNotice(
        `本地目录：${hit.source}\n输出目录：${hit.target}\n重叠部分：${hit.overlap}\n\n` +
        "为什么不让：这样字幕/刮削会「下载 → 上传 → 删本地 → 再下载」形成死循环。\n" +
        "怎么改：把输出目录改到本地目录之外，或关闭「上传后删除本地文件」。",
        "不能这样设置：两个目录重叠");
      return { ok:false, reason:"上传后删除本地文件与 STRM 输出目录重叠，已阻止保存" };
    }
  }
  const r = await call("save_config", "POST", updates);
  if (r.success){ cfgSnapshot.upload_delete_source = updates.upload_delete_source; cfgSnapshot.upload_generate_strm = updates.upload_generate_strm; clearDirty("strm", opts && opts.silent); saveStrmBase && saveStrmBase(); hideErrorBar("strm"); return { ok:true }; }
  showErrorBar("strm", "保存失败：" + friendlyError(r), "strmSave");
  return { ok:false, reason:"保存失败：" + friendlyError(r) };
}
/* ---- STRM 反向删除（本地 STRM 已删 → 网盘媒体进 115 回收站） ---- */
let strmDeleteTimer = null;   // 状态轮询定时器：仅 STRM 页签激活时存在
/* 反向删除状态徽标：折叠收起时也要能看出开没开（值来自 config.strm_reverse_delete，
   随后由 strm_delete_status 的实时状态校正）。样式复用既有 .pill / .pill bad，不新增变量。 */
function renderStrmReverseBadge(on){
  const b = el("strmReverseBadge");
  if (!b) return;
  const enabled = on === true || on === "true";
  b.textContent = enabled ? "已开启" : "已关闭";
  b.className = "pill" + (enabled ? " bad" : "");
  b.title = enabled
    ? "联动删网盘已启用：删本地 STRM 会连带处理网盘（115 回收站能找回）"
    : "联动删网盘已关闭：删本地 STRM 不动网盘";
}
/* B4：自动删除开关的状态与触发条件说明（让人知道什么情况下它自己动手）。 */
/* 删除记录保存是否出问题，必须能在这里看到（失败次数 + 最近错误）。 */
function renderLedgerWriteState(d){
  const line = el("ledgerWriteLine");
  const hint = el("ledgerWriteHint");
  if (!line || !hint) return;
  const lw = (d && d.ledger_write) || null;
  const jr = (d && d.journal) || null;
  const failures = lw ? Number(lw.failures) || 0 : 0;
  const parts = [];
  if (failures > 0){
    parts.push("失败 " + failures + " 次");
    if (lw.last_error) parts.push(String(lw.last_error).slice(0, 60));
    if (lw.last_at) parts.push(String(lw.last_at).replace("T", " ").slice(0, 19));
  } else {
    parts.push("正常");
  }
  if (jr){
    parts.push(jr.enabled === true
      ? ("操作记录：" + (Number(jr.stats && jr.stats.open) || 0) + " 条未完成")
      : "操作记录：关");
  }
  hint.textContent = parts.join(" · ");
  hint.style.color = failures > 0 ? "var(--danger,#e5534b)" : "";
  line.hidden = false;
}

/* v1.8.8：自动删除轮次记录（数据来自 strm_delete_status.auto_delete_runs；只读） */
function renderStrmDeleteStatus(d){
  strmPendingData = d || null;
  const enabled = !!(d && d.enabled === true);
  const autoOn = !!(d && d.auto_delete && d.auto_delete.enabled === true);
  const sw = el("strmReverseSwitch");
  // 开关只表达「会不会真删」：只提醒档显示为关（点开会改成直接删）
  if (sw) sw.checked = enabled && autoOn;
  renderStrmPendingBadge(d);
  renderStrmLastRun(d);
  renderStrmPendingList(d);
}

/* ---- 反向删除：三样东西（开关 / 待处理入口 / 一句记录） ---- */
let strmPendingData = null;
let strmPendingTimer = null;

function strmPendingCounts(d){
  const d0 = d || {};
  const cq = d0.confirm_queue && Array.isArray(d0.confirm_queue.items) ? d0.confirm_queue.items : [];
  const rb = Array.isArray(d0.rebuild_pending) ? d0.rebuild_pending : [];
  return { confirm: cq, rebuild: rb, total: cq.length + rb.length };
}

function renderStrmPendingBadge(d){
  const enabled = !!(d && d.enabled === true);
  const autoOn = !!(d && d.auto_delete && d.auto_delete.enabled === true);
  // 标题旁的状态词：开=会真删，只提醒=只记日志，关=不动
  const badge = el("strmReverseBadge");
  if (badge){
    badge.textContent = enabled && autoOn ? "已开启" : (enabled ? "仅记录" : "已关闭");
    badge.className = "pill" + (enabled && autoOn ? " bad" : "");
  }
  const desc = el("strmReverseDesc");
  if (desc){
    desc.textContent = enabled && autoOn
      ? "开启：删本地 STRM 时，网盘对应媒体、字幕、海报会一起删除（进 115 回收站，可找回）；程序自己删的会跳过。"
      : (enabled ? "仅记录：只记下要删的清单，不自动动网盘。" : "关闭：删本地 STRM 不会动网盘文件。");
  }
  const btn = el("strmPendingBtn");
  if (!btn) return;
  const c = strmPendingCounts(d);
  if (c.total > 0){
    // 有 N 项：主色按钮，一眼看到要处理
    btn.textContent = "待处理 " + c.total + " 项";
    btn.className = "btn btn-sm primary";
    btn.disabled = !enabled;
  } else {
    // 0 项：灰化、不可点
    btn.textContent = "暂无待处理";
    btn.className = "btn btn-sm";
    btn.disabled = true;
  }
}

function renderStrmLastRun(d){
  const box = el("strmLastRun");
  if (!box) return;
  const rep = d && d.auto_delete_runs;
  const runs = rep && Array.isArray(rep.runs) ? rep.runs : [];
  const last = runs[0];
  if (!last){
    box.textContent = "上次处理：暂无记录";
    box.title = "上次处理：暂无记录";
    return;
  }
  const pad = (n) => String(n).padStart(2, "0");
  const t = new Date(Number(last.tsMs) || Date.parse(last.ts) || Date.now());
  const when = pad(t.getMonth() + 1) + "-" + pad(t.getDate()) + " " + pad(t.getHours()) + ":" + pad(t.getMinutes());
  const text = "上次处理（" + when + "）：删掉 " + (Number(last.deleted) || 0) +
    " 个，待你确认 " + (Number(last.pending) || 0) + " 条";
  box.textContent = text;
  box.title = text;   // 小字会截断，悬停看全文
}

async function onStrmReverseToggle(){
  const sw = el("strmReverseSwitch");
  if (!sw) return;
  const on = sw.checked === true;
  if (on){
    const ok = await confirmAction({
      title: "开启联动删网盘",
      desc: "开启后：删掉本地 STRM，会立刻删掉网盘对应的媒体文件及其字幕、海报（进 115 回收站，可找回）。\n" +
        "同目录的剧集封面只在这个目录一集不剩时才清；程序自己删的一律跳过。\n" +
        "误删只能去 115 回收站找回。确认开启？",
      okText: "开启",
    });
    if (!ok){ sw.checked = false; return; }
  }
  const r = await call("save_config", "POST", {
    strm_reverse_delete: on,
    strm_auto_delete: on,
  });
  if (!r || !r.success){
    sw.checked = !on;
    await showNotice("原因：" + ((r && r.message) || "服务器没有返回具体原因"), "开关没有保存成功");
    return;
  }
  if (cfgSnapshot && typeof cfgSnapshot === "object"){
    cfgSnapshot.strm_reverse_delete = on;
    cfgSnapshot.strm_auto_delete = on;
  }
  await refreshStrmDeleteStatus();
}

/* ---- 待处理弹窗：一个入口，逐条处理 ---- */
async function openStrmPending(){
  const box = el("strmPendingDialog");
  if (!box) return;
  box.hidden = false;
  if (!strmPendingTimer) strmPendingTimer = setInterval(refreshStrmDeleteStatus, 5000);
  await refreshStrmDeleteStatus();
}
if (document && typeof document.addEventListener === "function") document.addEventListener("keydown", function(ev){ if (ev.key === "Escape"){ const b = el("strmPendingDialog"); if (b && !b.hidden) closeStrmPending(); } });
function closeStrmPending(){
  const box = el("strmPendingDialog");
  if (box) box.hidden = true;
  if (strmPendingTimer){ clearInterval(strmPendingTimer); strmPendingTimer = null; }
}

function strmPendingRow(pathText, metaText, buttons){
  const row = document.createElement("div");
  row.className = "strm-pending-row";
  const info = document.createElement("div");
  info.className = "strm-pending-info";
  const name = document.createElement("div");
  name.className = "strm-pending-name";
  name.textContent = pathText;
  name.title = pathText;
  const meta = document.createElement("div");
  meta.className = "muted strm-pending-meta";
  meta.textContent = metaText;
  info.appendChild(name);
  info.appendChild(meta);
  const acts = document.createElement("div");
  acts.className = "strm-pending-actions";
  for (const b of buttons){
    const btn = document.createElement("button");
    btn.className = "btn btn-sm" + (b.danger ? " btn-danger" : "");
    btn.textContent = b.text;
    btn.onclick = b.onClick;
    acts.appendChild(btn);
  }
  row.appendChild(info);
  row.appendChild(acts);
  return row;
}

function renderStrmPendingList(d){
  const box = el("strmPendingDialog");
  const body = el("strmPendingBody");
  if (!box || !body || box.hidden) return;
  const c = strmPendingCounts(d);
  body.innerHTML = "";
  if (!c.total){
    const p = document.createElement("p");
    p.className = "muted";
    p.textContent = "暂无待处理。";
    body.appendChild(p);
    return;
  }
  if (c.confirm.length){
    const h = document.createElement("div");
    h.className = "strm-pending-head";
    h.textContent = "等你决定（" + c.confirm.length + "）";
    body.appendChild(h);
    for (const item of c.confirm){
      const p = String(item.path || "");
      const name = p.split("/").pop() || p;
      body.appendChild(strmPendingRow(name, "本地 STRM 已不见 · " + p, [
        { text: "删掉网盘", danger: true, onClick: () => strmPendingAct("confirm", p, "删掉网盘", true) },
        { text: "保留并重新生成", onClick: () => strmPendingAct("dismiss", p, "保留并重新生成", false) },
      ]));
    }
  }
  if (c.rebuild.length){
    const h = document.createElement("div");
    h.className = "strm-pending-head";
    h.textContent = "等着重新生成（" + c.rebuild.length + "）";
    body.appendChild(h);
    for (const item of c.rebuild){
      const p = String(item.path || "");
      const name = p.split("/").pop() || p;
      const at = Number(item.at) > 0 ? new Date(Number(item.at)).toLocaleString() : "-";
      body.appendChild(strmPendingRow(name, "记录于 " + at + " · 下次生成会补回 STRM", [
        { text: "立即重新生成", onClick: () => strmPendingAct("dismiss", p, "立即重新生成", false) },
      ]));
    }
  }
}

async function strmPendingAct(action, pathText, label, isDelete){
  const name = String(pathText || "").split("/").pop();
  const ok = await confirmAction({
    title: label,
    desc: isDelete
      ? "将从网盘删掉「" + name + "」以及它的字幕/海报，进 115 回收站（可找回）。\n本地 STRM 已经被删了，这次只是把网盘也清掉。"
      : "不会删除网盘任何文件。\n会清掉这一条的处理记录，让下次生成把本地 STRM 补回来。",
    okText: label,
  });
  if (!ok) return;
  const r = await call("strm_delete_resolve", "POST", { action, paths: [pathText] });
  if (!r || !r.success){
    await showNotice("原因：" + ((r && r.message) || "服务器没有返回具体原因") +
      "\n这条还没被处理，可以稍后重试。", "处理失败：" + label);
    return;
  }
  await refreshStrmDeleteStatus();
}

async function strmPendingRetryQueued(btn){
  if (btn) btn.disabled = true;
  try {
    const r = await call("strm_reverse_retry", "POST");
    if (!r || !r.success){
      await showNotice("原因：" + ((r && r.message) || "服务器没有返回具体原因") +
        "\n没删成的条目仍然保留，可以稍后再试。", "重试没删成的失败");
    }
    await refreshStrmDeleteStatus();
  } finally { if (btn) btn.disabled = false; }
}

async function strmPendingForceCleanup(btn){
  if (btn) btn.disabled = true;
  try {
    const ok = await confirmAction({
      title: "清理多余 STRM",
      desc: "只删本地已经失效的 STRM，不动网盘任何文件。\n被清掉的条目可能在下次同步时重新生成。",
      okText: "开始清理",
    });
    if (!ok) return;
    const r = await call("strm_cleanup_force", "POST", { force_cleanup: true });
    if (!r || !r.success){
      await showNotice("原因：" + ((r && r.message) || "服务器没有返回具体原因") +
        "\n本地文件没有被删除。", "清理失败");
    }
    await refreshStrmDeleteStatus();
  } finally { if (btn) btn.disabled = false; }
}
// 等你决定的队列（发现本地 STRM 不见了）。只在用户点按钮时才操作网盘。
let strmConfirmPaths = [];
/* 待重建清单里的出口：清除该路径的删除记录（网盘不动），下次同步即可重建。 */
async function refreshStrmDeleteStatus(){
  const r = await call("strm_delete_status");
  if (!r.success || !r.data){ renderStrmDeleteStatus(null); return; }
  const d = r.data;
  renderStrmDeleteStatus(d);
}
function startStrmDeletePoll(){
  if (strmDeleteTimer) return;
  refreshStrmDeleteStatus();
  strmDeleteTimer = setInterval(refreshStrmDeleteStatus, 5000);
}
function stopStrmDeletePoll(){
  if (strmDeleteTimer){ clearInterval(strmDeleteTimer); strmDeleteTimer = null; }
}
async function saveRunCfg(opts){
  const portMsg = validateField(el("relayPortInput"));
  if (portMsg){ showErrorBar("settings", portMsg, "settings"); return { ok:false, reason:portMsg }; }
  const updates = {
    enabled: el("cfgEnabled").checked === true,
    relay_port: el("relayPortInput").value.trim(),
  };
  const r = await call("save_config", "POST", updates);
  if (r.success){
    clearDirty("settings", opts && opts.silent);
    hideErrorBar("settings");
    return { ok:true };
  }
  showErrorBar("settings", "保存失败：" + friendlyError(r), "settings");
  { var st = el("runCfgStatus"); if (st) { st.textContent = "保存失败：" + friendlyError(r); st.style.color = "var(--danger, #e5484d)"; } }
  return { ok:false, reason:"保存失败：" + friendlyError(r) };
}

async function saveNotifyCfg(opts){
  const hookMsg = validateField(el("feishuWebhook"));
  if (hookMsg){ showErrorBar("settings", hookMsg, "settings"); return { ok:false, reason:hookMsg }; }
  const updates = {
    feishu_enabled: el("cfgFeishuEnabled").checked === true,
    checkin_notify: el("checkinNotify").checked === true,
  };
  const hook = el("feishuWebhook").value.trim();
  if (hook) updates.feishu_webhook = hook;   // 留空=保持当前
  const r = await call("save_config", "POST", updates);
  if (r.success){
    clearDirty("notify", opts && opts.silent);
    el("feishuWebhook").value = "";
    hideErrorBar("settings");
    return { ok:true };
  }
  showErrorBar("settings", "保存失败：" + friendlyError(r), "settings");
  { var st = el("appCfgStatus"); if (st) { st.textContent = "保存失败：" + friendlyError(r); st.style.color = "var(--danger, #e5484d)"; } }
  return { ok:false, reason:"保存失败：" + friendlyError(r) };
}

/** 兼容旧调用：两组一起存（保存全部更改走分区的 SAVE_FN，不依赖这里）。 */
async function saveAppCfg(opts){
  const a = await saveRunCfg(opts);
  if (!a.ok) return a;
  return saveNotifyCfg(opts);
}
/* ---- T7：关键表单回车提交（Enter 在主输入内触发对应保存）---- */
const ENTER_SUBMIT = {
  mediaExtensions: saveUploadCfg,
  sidecarExtensions: saveUploadCfg,
  checkinTimeRange: saveSigninCfg,
  strmBaseUrl: saveStrmCfg,
  relayPortInput: saveAppCfg,
  feishuWebhook: saveAppCfg,
};
document.addEventListener("keydown", (ev)=>{
  if (ev.key !== "Enter") return;
  const t = ev.target;
  if (!t || t.tagName !== "INPUT") return;
  if (t.type === "checkbox" || t.type === "radio" || t.type === "button" || t.type === "submit") return;
  const fn = ENTER_SUBMIT[t.id];
  if (fn){ ev.preventDefault(); fn(); }
});
async function restoreDefaultExtensions(){
  const defaults = {
    upload_media_extensions: ".mp4,.mkv,.ts,.iso,.rmvb,.avi,.mov,.mpeg,.mpg,.wmv,.3gp,.asf,.m4v,.flv,.m2ts,.tp,.f4v",
    upload_sidecar_extensions: ".nfo,.jpg,.jpeg,.png,.webp,.srt,.ass,.ssa,.sup"
  };
  const r = await call("save_config","POST", defaults);
  if(r.success){
    el("mediaExtensions").value = defaults.upload_media_extensions;
    el("sidecarExtensions").value = defaults.upload_sidecar_extensions;
    el("advExtResult").textContent = "已恢复默认";
    el("advExtResult").style.color = "var(--ok,#3fb950)";
  } else {
    el("advExtResult").textContent = r.message || "恢复失败";
    el("advExtResult").style.color = "var(--danger)";
  }
}
let watchRunning = false;                 // watcher_status.running（只读展示）
let watchPendingByMapping = {};           // mappingId → pending 数（来自 watcher_status.watch.mappings）
let watchStartingByMapping = {};          // mappingId → true：已启用但后端还没建快照

function renderMappingCards(){
  const box = el("mappingList");
  box.innerHTML = "";
  el("uploadEmpty").hidden = mappingCards.length > 0;
  const wrap = el("mappingWrap");
  if (wrap) wrap.hidden = mappingCards.length === 0;
  const brief = el("mappingBriefText");
  if (brief){
    if (!mappingCards.length){
      brief.textContent = "尚未添加配对；到设置页添加「本地目录 → 115 目录」后，文件会自动上传。";
    } else {
      const parts = mappingCards.slice(0, 2).map((m) => `${m.source || "未选本地目录"} → ${m.target_path || "115 根目录"}`);
      brief.textContent = `${mappingCards.length} 个配对：${parts.join("；")}${mappingCards.length > 2 ? " 等" : ""}`;
    }
  }
  for (const m of mappingCards){
    if (!m || typeof m !== "object") continue;
    try { box.appendChild(mappingRowEl(m)); }
    catch (e) { console.error("上传配对行渲染失败，已跳过：", e); }
  }
  renderTaskRows();
  refreshMappingStatusCells();
}
function mappingTargetTitle(m){
  return `本地：${m.source || "未选择"}；115：${m.target_path || "根目录"}${m.target_cid ? " (cid " + m.target_cid + ")" : ""}`;
}
function paintMappingTarget(m){
  if (m._srcShowEl){
    m._srcShowEl.textContent = m.source || "未选择本地目录";
    m._srcShowEl.title = m.source || "未选择本地目录";
    m._srcShowEl.classList.toggle("muted", !m.source);
  }
  if (m._tgtShowEl){
    m._tgtShowEl.textContent = m.target_path
      ? `→ ${m.target_path} (${m.target_cid || "0"})`
      : "→ 115 根目录";
    m._tgtShowEl.title = m.target_path
      ? `115：${m.target_path} (cid ${m.target_cid || "0"})`
      : "115 根目录";
  }
  if (m._targetCellEl) m._targetCellEl.title = mappingTargetTitle(m);
}
function mappingRowEl(m){
  const tr = document.createElement("tr");
  tr.className = "upload-map-row";
  if (m.id) tr.dataset.mid = String(m.id);
  tr.innerHTML = `
    <td class="col-name" data-role="name-cell">
      <span class="name-view mono" data-role="name-view" role="button" tabindex="0" title="${escAttr((m.name || "未命名配对") + "（点重命名）")}">${esc(m.name || "未命名配对")}</span>
      <input class="input mono" value="${escAttr(m.name)}" data-field="name" placeholder="配对名称" aria-label="配对名称" hidden>
    </td>
    <td class="col-target" data-role="target-cell">
      <div class="cell-ellipsis mono" data-role="src-show"></div>
      <div class="cell-ellipsis muted" data-role="tgt-show"></div>
      <div class="row-picks">
        <button class="btn btn-sm" data-act="pick-src">选本地</button>
        <button class="btn btn-sm" data-act="pick-tgt">选网盘</button>
      </div>
    </td>
    <td class="col-status">
      <label class="switch" title="启用/关闭"><input type="checkbox" data-field="enabled" ${m.enabled !== false ? "checked" : ""} aria-label="启用配对"><span class="track"></span></label>
      <span class="row-badge b-off" data-role="map-badge">—</span>
    </td>
    <td class="ops">
      <div class="ops-btns">
        <button class="btn btn-sm" data-act="edit">编辑</button>
        <button class="btn btn-sm btn-danger" data-act="del">删除</button>
      </div>
    </td>`;
  m._srcShowEl = tr.querySelector('[data-role="src-show"]');
  m._tgtShowEl = tr.querySelector('[data-role="tgt-show"]');
  m._targetCellEl = tr.querySelector('[data-role="target-cell"]');
  m._badgeEl = tr.querySelector('[data-role="map-badge"]');
  paintMappingTarget(m);
  // 名称：只读文本 → 点就地变 input；失焦/回车保存，Esc 取消
  const nameView = tr.querySelector('[data-role="name-view"]');
  const nameInput = tr.querySelector('input[data-field="name"]');
  const beginNameEdit = () => {
    nameInput.value = m.name || "";
    nameView.hidden = true; nameInput.hidden = false;
    nameInput.focus(); nameInput.select();
  };
  const endNameEdit = (commit) => {
    if (nameInput.hidden) return;
    if (commit){
      const v = nameInput.value.trim() || "未命名配对";
      if (v !== m.name){ m.name = v; markMappingDraft(m); }
      nameView.textContent = m.name || "未命名配对";
      nameView.title = (m.name || "未命名配对") + "（点重命名）";
    } else {
      nameInput.value = m.name || "";
    }
    nameInput.hidden = true; nameView.hidden = false;
  };
  nameView.addEventListener("click", beginNameEdit);
  nameView.addEventListener("keydown", (e)=>{ if(e.key==="Enter" || e.key===" "){ e.preventDefault(); beginNameEdit(); } });
  nameInput.addEventListener("keydown", (e)=>{
    if(e.key==="Enter"){ e.preventDefault(); nameInput.blur(); }
    else if(e.key==="Escape"){ e.preventDefault(); endNameEdit(false); }
  });
  nameInput.addEventListener("blur", ()=>endNameEdit(true));
  const ena = tr.querySelector('input[data-field="enabled"]');
  ena.addEventListener("change", ()=>{ m.enabled = ena.checked; markMappingDraft(m); refreshMappingStatusCells(); });
  const editBtn = tr.querySelector('[data-act="edit"]');
  editBtn.addEventListener("click", ()=>{
    const on = !tr.classList.contains("editing");
    tr.classList.toggle("editing", on);
    editBtn.textContent = on ? "完成" : "编辑";
  });
  tr.querySelector('[data-act="del"]').addEventListener("click", async ()=>{
    if(!await confirmAction({
      title: "移除上传配对",
      desc: "将移除上传配对「" + (m.name || "") + "」。\n" +
        "只删这条配置：本地文件、网盘文件、上传记录都不动。\n" +
        "能恢复：重新添加同样的配对即可。",
      okText: "移除配对",
    })) return;
    if(m.id) _deletedMappingIds.push(String(m.id));
    mappingCards = mappingCards.filter(x => String(x.id) !== String(m.id));
    renderMappingCards();
    markDirty("upload");
    var db = el("mappingDiscardBtn"); if (db) db.hidden = false;
  });
  tr.querySelector('[data-act="pick-src"]').addEventListener("click", ()=>{ activeStrmRef = null; activeEditRef = m; onceMode = null; openSrcPicker(); });
  tr.querySelector('[data-act="pick-tgt"]').addEventListener("click", ()=>{ activeStrmRef = null; activeEditRef = m; onceMode = null; openTargetPicker(); });
  return tr;
}
/* 任务总览：只读表，一配对一行（名称 / 目标 / 状态）；状态列由 refreshMappingStatusCells 统一填 */
function taskRowEl(m){
  const tr=document.createElement("tr");
  tr.className="upload-task-row";
  tr.dataset.lead="off";
  const nameTd=document.createElement("td");
  nameTd.className="col-name cell-ellipsis";
  const name=m.name || "未命名配对";
  nameTd.textContent=name; nameTd.title=name;
  const tgtTd=document.createElement("td");
  tgtTd.className="col-target task-col-target cell-ellipsis";
  tgtTd.textContent=(m.source || "未选择") + " → " + (m.target_path || "115 根目录");
  tgtTd.title=mappingTargetTitle(m);
  const stTd=document.createElement("td");
  stTd.className="col-status";
  const badge=document.createElement("span");
  badge.className="row-badge b-off";
  badge.textContent="未监听";
  stTd.appendChild(badge);
  tr.appendChild(nameTd); tr.appendChild(tgtTd); tr.appendChild(stTd);
  m._taskRowEl=tr; m._taskBadgeEl=badge;
  return tr;
}
function renderTaskRows(){
  const list=el("taskList"); if(!list) return;
  list.innerHTML="";
  let rendered=0;
  for (const m of mappingCards){
    if (!m || typeof m !== "object") continue;
    try { list.appendChild(taskRowEl(m)); rendered++; }
    catch (e) { console.error("上传任务行渲染失败，已跳过：", e); }
  }
  const wrap=el("taskWrap"), empty=el("taskEmpty");
  if (wrap) wrap.hidden = rendered === 0;
  if (empty) empty.hidden = rendered > 0;
}
function refreshMappingStatusCells(){
  for (const m of mappingCards){
    if (!m) continue;
    const watched = m.id != null && m.id !== "" && Object.prototype.hasOwnProperty.call(watchPendingByMapping, String(m.id));
    const starting = m.id != null && watchStartingByMapping[String(m.id)] === true;
    let text = "未监听", cls = "b-off", lead = "off";
    if (m._saved === false) { text = "未保存"; cls = "b-warn"; lead = "warn"; }
    else if (m.enabled === false) { text = "已停用"; cls = "b-off"; lead = "off"; }
    else if (watchRunning && watched) { text = "● 监听中"; cls = "b-ok"; lead = "ok"; }
    else if (watchRunning && starting) { text = "● 启动中"; cls = "b-warn"; lead = "warn"; }
    const p = Number(watchPendingByMapping[String(m.id)] || 0);
    const title = p > 0 ? `待稳定 ${p} 个文件（接口未提供逐文件进度）` : "";
    if (m._badgeEl) {
      m._badgeEl.textContent = text;
      m._badgeEl.className = "row-badge " + cls;
      m._badgeEl.title = title;
    }
    if (m._taskBadgeEl) {
      m._taskBadgeEl.textContent = text;
      m._taskBadgeEl.className = "row-badge " + cls;
      m._taskBadgeEl.title = title;
    }
    if (m._taskRowEl) m._taskRowEl.dataset.lead = lead;
  }
}

async function saveMappingCard(m){
  if (m) markMappingDraft(m);
  return saveUploadCfg({ silent: true });
}


// 局部刷新行内显示的源目录/目标目录（确认选择后立即可见，不整表重渲染）
function refreshMappingCard(m){ paintMappingTarget(m); }
async function addMappingCard(){
  const m = { id: "", name: "新配对 " + (mappingCards.length + 1), source: "", target_cid: "0", target_path: "/", enabled: true, _saved: false };
  mappingCards.push(m);
  renderMappingCards();
  markDirty("upload");
  var db0 = el("mappingDiscardBtn"); if (db0) db0.hidden = false;
  const views = el("mappingList").querySelectorAll('tr.upload-map-row [data-role="name-view"]');
  const last = views[views.length - 1];
  if (last) last.click();   // 新行自动进入重命名态
}
async function sweep(){ const r=await call("upload_sweep","POST",{}); showToast(r.message||"开始上传", !!r.success); refreshWatchStatus(); if(r.success) uploadStatus(); }
async function uploadStatus(){
  const r=await call("upload_status");
  if(r.success && r.data){
    const act=Number(r.data.active)||0, pend=Number(r.data.pending)||0;
    const band=el("uploadStats"), dot=el("upDot");
    if(band){
      const prev=Number(band.dataset.active||0);
      band.classList.toggle("uploading", act>0);
      if(prev===0 && act>0){
        band.classList.remove("up-flash");
        void band.offsetWidth;   // 强制回流，让同一元素上的闪烁动画可重复触发
        band.classList.add("up-flash");
        setTimeout(()=>band.classList.remove("up-flash"), 650);
      }
      band.dataset.active=String(act);
    }
    bumpStat("upStatActive", act);
    bumpStat("upStatPending", pend);
    if(dot) dot.classList.toggle("on", act>0);
    updateMainAction(act, pend);
  }
  refreshUploadFailures();
}
// 数字变化：先写值再加一次性脉冲类，160ms 动画结束后移除；值没变不动画
function bumpStat(id, next){
  const node=el(id); if(!node) return;
  const val=String(next);
  if(node.textContent===val) return;
  node.textContent=val;
  node.classList.remove("up-num-tick");
  void node.offsetWidth;
  node.classList.add("up-num-tick");
  setTimeout(()=>node.classList.remove("up-num-tick"), 200);
}
// 上传失败清单（1.2.1）：失败文件可单条/全部重试；第四批改为表格 + 空态两态
// 任务导向：摘要常驻首屏（数量 + 第一条），明细默认收起，展开状态不随轮询重置
let uploadFailsOpen = false;
function toggleFailures(){
  uploadFailsOpen = !uploadFailsOpen;
  const body=el("upFailBody");
  if(body) body.hidden = !uploadFailsOpen;
  const toggle=el("upFailToggle");
  if(toggle){ toggle.textContent = uploadFailsOpen ? "收起" : "查看全部"; toggle.setAttribute("aria-expanded", String(uploadFailsOpen)); }
}
function jumpToUploadFailures(){
  uploadFailsOpen = true;
  const box = el("uploadFailuresBox");
  if (box) {
    box.hidden = false;
    try { box.scrollIntoView({ block: "start", behavior: "smooth" }); } catch (e) { box.scrollIntoView(); }
  }
  refreshUploadFailures();
}
function updateUploadFailBadge(count){
  const badge = el("uploadFailBadge"), n = el("uploadFailCount");
  const c = Number(count) || 0;
  if (n) n.textContent = String(c);
  if (badge) badge.hidden = c <= 0;
}
async function refreshUploadFailures(opts){
  const onlyIfChanged = !!(opts && opts.onlyIfChanged);
  const box = el("uploadFailuresBox"); if(!box) return;
  const skTb = el("upFailList"), skTable = el("upFailTable"), skEmpty = el("upFailEmpty");
  if (skTb && !skTb.children.length && !onlyIfChanged){
    if (skTable) skTable.hidden = false;
    if (skEmpty) skEmpty.hidden = true;
    skTb.innerHTML = '<tr><td colspan="4"><div class="skeleton skeleton-line"></div><div class="skeleton skeleton-line"></div><div class="skeleton skeleton-line"></div></td></tr>';
  }
  const r = await call("upload_failures");
  if(!r.success || !r.data) return;
  const items = Array.isArray(r.data.items) ? r.data.items.filter(it => it && typeof it === "object") : [];
  const count = (r.data.count != null) ? r.data.count : items.length;
  // 后台轮询（onlyIfChanged）只同步数字；条数没变就不重建表格，别打断用户操作
  if (onlyIfChanged && String(count) === String(el("upFailCount").textContent) &&
      items.length === Number(box.dataset.failRows || -1)) return;
  box.dataset.failRows = String(items.length);
  el("upFailCount").textContent = count;
  el("upFailCount").className = "pill " + (count > 0 ? "danger" : "neutral");
  const failStat=el("upStatFail"); if(failStat) failStat.textContent=String(count);
  updateUploadFailBadge(count);
  const tbody=el("upFailList"), table=el("upFailTable"), empty=el("upFailEmpty");
  const hasFail = Number(count) > 0 || items.length > 0;
  box.hidden = !hasFail;
  // 首屏摘要：第一条失败（名称 · 原因），超长省略不换行
  const first=el("upFailFirst");
  if(first) first.textContent = items[0] ? ((items[0].name || items[0].path || "") + (items[0].error ? " · " + items[0].error : "")) : "";
  const failBody=el("upFailBody"), failToggle=el("upFailToggle");
  if(failBody) failBody.hidden = !uploadFailsOpen;
  if(failToggle){ failToggle.textContent = uploadFailsOpen ? "收起" : "查看全部"; failToggle.setAttribute("aria-expanded", String(uploadFailsOpen)); }
  if(!items.length){
    if(tbody) tbody.innerHTML="";
    if(table) table.hidden=true;
    if(empty) empty.hidden=false;
    return;
  }
  if(table) table.hidden=false;
  if(empty) empty.hidden=true;
  tbody.innerHTML = items.map((it) => {
    const ts = new Date(it.ts || Date.now());
    const time = isNaN(ts.getTime()) ? "" : ts.toLocaleString();
    return `<tr>`+
      `<td class="col-file" title="${escAttr(it.path)}"><span class="name">${esc(it.name)}</span> <span class="muted">${esc(it.mapping || "")}</span></td>`+
      `<td class="col-reason"><span class="mono" title="${escAttr(it.error || "")}">${esc(it.error || "未知原因")}</span></td>`+
      `<td class="col-time muted">${esc(time)}</td>`+
      `<td class="ops"><button class="btn btn-sm" data-retry="${escAttr(it.path)}">重试</button><button class="btn btn-sm btn-danger" data-dismiss="${escAttr(it.path)}" title="从失败清单移除，不再尝试">忽略</button></td>`+
    `</tr>`;
  }).join("");
}
// 失败重试按钮：事件委托读 data-retry（属性 HTML 转义，杜绝内联 JS 引号逃逸/XSS）
(function () {
  const list = document.getElementById("upFailList");
  if (!list || list.dataset.retryDelegated) return;
  list.dataset.retryDelegated = "1";
  list.addEventListener("click", (e) => {
    const retryBtn = e.target.closest("[data-retry]");
    if (retryBtn) { retryUploadFailure(retryBtn.dataset.retry || ""); return; }
    const dismissBtn = e.target.closest("[data-dismiss]");
    if (dismissBtn) void dismissUploadFailure(dismissBtn.dataset.dismiss || "");
  });
})();
async function retryUploadFailure(filePath) {
  _lastRetryPath = filePath;
  const r = await call("upload_failures_retry", "POST", { filePath: filePath });
  if (r.success) { showToast("已重新加入上传列表", true); refreshUploadFailures(); uploadStatus(); hideErrorBar("upload"); return; }
  // 匹配不到配对时别让人卡住：说清原因，并指向同一行的「忽略」
  const msg = friendlyError(r, "重试失败");
  const hint = /不在任何配对/.test(msg) ? "可点该行「忽略」把它从清单移除。" : "";
  showErrorBar("upload", "重试失败：" + msg + (hint ? "　" + hint : ""), "uploadRetry");
}

// 忽略（移除）单条失败记录：不让一条错误永久占着列表
async function dismissUploadFailure(filePath) {
  const r = await call("upload_failures_dismiss", "POST", { filePath: filePath });
  if (r.success) { showToast("已从失败清单移除", true); hideErrorBar("upload"); refreshUploadFailures(); uploadStatus(); return; }
  showErrorBar("upload", "移除失败：" + friendlyError(r, "移除失败"), "uploadRetry");
}
async function retryAllFailures(){
  const r = await call("upload_failures");
  const items = (r.data && Array.isArray(r.data.items)) ? r.data.items.filter(it => it && typeof it === "object") : [];
  for (const it of items) await call("upload_failures_retry","POST",{filePath:it.path});
  if(items.length) showToast("已重新加入上传列表", true);
  refreshUploadFailures(); uploadStatus();
}
/* 唯一主操作：随上传状态切换「立即上传全部 / 取消任务」；同一位置、同一尺寸，不跳位 */
const UPLOAD_MAIN_ICON = {
  idle: '<path d="M12 16V4"/><path d="m6 9 6-5 6 5"/><path d="M4 20h16"/>',
  busy: '<path d="M6 6h12v12H6z"/>',
};
function updateMainAction(active, pending){
  const btn=el("uploadMainBtn"); if(!btn) return;
  if(btn.dataset.canceling==="1") return;
  const busy = (Number(active)||0)+(Number(pending)||0) > 0;
  const state = busy ? "busy" : "idle";
  if(btn.dataset.state !== state){
    btn.dataset.state = state;
    btn.classList.toggle("primary", !busy);
    btn.classList.toggle("btn-danger", busy);
    btn.title = busy ? "取消当前上传任务（二次确认）" : "立即扫描并上传全部待处理文件";
    const label=btn.querySelector(".um-label");
    if(label) label.textContent = busy ? "取消任务" : "立即上传全部";
    const svg=btn.querySelector("svg");
    if(svg && UPLOAD_MAIN_ICON[state]) svg.innerHTML = UPLOAD_MAIN_ICON[state];
  }
  btn.disabled=false;
}
function onUploadMainAction(btn){
  if(!btn) return;
  if(btn.dataset.state==="busy") return withBusy(btn, ()=>cancelTask());
  return withBusy(btn, ()=>sweep());
}
async function cancelTask(){
  if(!await confirmAction({
    title: "取消当前上传任务",
    desc: "当前正在上传的文件会尽快停止。\n" +
      "已上传完成的文件不受影响，列表会保留。\n" +
      "能恢复：重新扫描即可继续。",
    okText: "取消上传",
  })) return;
  const btn=el("uploadMainBtn"), label=btn && btn.querySelector(".um-label");
  if(btn){ btn.disabled=true; btn.dataset.canceling="1"; if(label) label.textContent="取消中…"; }
  const r=await call("task_cancel","POST",{kind:"upload"});
  if(btn) delete btn.dataset.canceling;
  if(r && r.success) showToast(r.message||"已请求取消", true);
  else showToast((r&&r.message)||"取消失败", false);
  await uploadStatus();
  refreshWatchStatus();
}

// ---- 实时文件监听（只读展示）+ 风控状态 ----
// 常驻化（1.2.9）：监听由上传配对驱动，前端不再提供开关，仅只读展示后端返回的运行态。
let watchPollTimer = null;
let watchStatusSeq = 0;   // 刷新序号：丢弃过期响应，避免旧快照覆盖刚保存的配对状态（见 watch-status-race.test.js）
async function refreshWatchStatus(){
  const seq = ++watchStatusSeq;
  const r=await call("watcher_status");
  if(seq !== watchStatusSeq) return;   // 已有更新的请求发出，本次结果作废
  if(!r.success) return;
  const d=r.data||{};
  const w=d.watch||{};
  watchRunning = !!d.running;
  watchPendingByMapping = {};
  watchStartingByMapping = {};
  if(Array.isArray(w.mappings)){
    for(const mp of w.mappings){
      if(mp && mp.id != null) watchPendingByMapping[String(mp.id)] = Number(mp.pending)||0;
      if(mp && mp.id != null && mp.starting === true) watchStartingByMapping[String(mp.id)] = true;
    }
  }
  const wv=el("upStatWatch");
  if(wv){
    let total=0;
    for(const k in watchPendingByMapping) total += watchPendingByMapping[k];
    wv.textContent = watchRunning ? `● 监听中${total ? " · " + total + " 个待稳定" : ""}` : "未监听";
    wv.classList.toggle("on", watchRunning);
  }
  refreshMappingStatusCells();
  // 风控条
  const risk=el("riskBar");
  const rk=d.risk||{};
  if(rk.limited){
    const min=Math.ceil((rk.remaining_ms||0)/60000);
    risk.hidden=false;
    risk.style.color="var(--danger)";
    risk.textContent=`🛡️ 风控暂停：${rk.message||"115 访问上限"}，剩余约 ${min} 分钟恢复（${rk.profile_name} 档）`;
  }else if(rk.profile_name && rk.profile_name!=="conservative"){
    risk.hidden=false; risk.style.color="var(--muted,#8a919c)";
    risk.textContent=`风控策略：${rk.profile_name}（${Math.round((rk.profile&&rk.profile.fileIntervalMs||6000)/1000)}s/个 · ${rk.profile&&rk.profile.batchSize||5} 个/批）`;
  }else{
    risk.hidden=true;
  }
}
function startWatchPolling(){
  if(watchPollTimer) return;
  refreshWatchStatus();
  watchPollTimer=setInterval(refreshWatchStatus, 10000);
}
let srcBase = "";               // browse_local 返回的 base
let srcRelPath = "";            // 当前相对路径
let srcStack = [];              // 导航栈（相对路径）
let srcNameStack = [];          // 目录名栈（显示用）
async function openSrcPicker(){
  srcBase = ""; srcRelPath = ""; srcStack = []; srcNameStack = [];
  el("srcOverlay").hidden = false;
  el("srcSel").textContent = "加载中…";
  el("srcCrumb").textContent = "/";
  await loadSrcDirs("");
}
function closeSrcPicker(){ el("srcOverlay").hidden = true; }
async function loadSrcDirs(rel){
  el("srcEmpty").textContent = "加载中…"; el("srcEmpty").hidden = false;
  el("srcTable").hidden = true;
  const tb = el("srcTable").querySelector("tbody"); tb.innerHTML="";
  const url = rel ? "browse_local?path="+encodeURIComponent(rel) : "browse_local";
  const r = await call(url);
  el("srcEmpty").hidden = true;
  if(!r.success || !r.data){ el("srcEmpty").textContent = (r && r.message) || "加载失败"; el("srcEmpty").hidden=false; return; }
  if(!srcBase) srcBase = r.data.base;
  srcRelPath = r.data.current || "";
  el("srcUpBtn").disabled = !srcStack.length;
  const items = Array.isArray(r.data.items) ? r.data.items : [];
  if(!items.length && srcStack.length){
    // 空子目录：保留当前路径可选
    el("srcEmpty").textContent = "此目录下没有子目录（可确认选择）";
    el("srcEmpty").hidden = false;
    el("srcSel").textContent = "已选：" + (srcNameStack.length ? "/" + srcNameStack.join("/") : "/");
    el("srcConfirmBtn").disabled = false;
    return;
  }
  if(!items.length){ el("srcEmpty").textContent = "无可用目录"; el("srcEmpty").hidden=false; return; }
  el("srcTable").hidden = false;
  for(const it of items){
    if (!it || typeof it !== "object") continue;
    const tr = document.createElement("tr");
    tr.style.cursor = "pointer";
    tr.innerHTML = `<td><span class="glyph">${ICON_DIR}</span><span class="name">${esc(it.name)}</span></td>`;
    makeRowInteractive(tr, ()=>srcClick(it));
    tr.addEventListener("click", ()=>srcClick(it));
    tb.appendChild(tr);
  }
  // 自动选中当前路径（导航中）
  if(srcStack.length){
    el("srcSel").textContent = "已选：" + (srcNameStack.length ? "/" + srcNameStack.join("/") : "/");
    el("srcConfirmBtn").disabled = false;
  }
}
function srcClick(it){
  srcStack.push(srcRelPath);
  srcNameStack.push(it.name);
  el("srcCrumb").textContent = "/" + srcNameStack.join("/");
  el("srcSel").textContent = "已选：" + el("srcCrumb").textContent;
  el("srcConfirmBtn").disabled = false;
  loadSrcDirs(it.path);
}
function srcGoUp(){
  if(!srcStack.length) return;
  srcRelPath = srcStack.pop();
  srcNameStack.pop();
  el("srcCrumb").textContent = srcNameStack.length ? "/" + srcNameStack.join("/") : "/";
  el("srcSel").textContent = "已选：" + el("srcCrumb").textContent;
  el("srcConfirmBtn").disabled = false;
  loadSrcDirs(srcRelPath);
}
function srcConfirm(){
  const fullPath = srcBase + (srcRelPath ? "/" + srcRelPath.replace(/\\/g, "/") : "");
  if (onceMode){
    if (onceMode.kind === "strm") onceSel.strm.target_dir = fullPath;
    onceMode = null; closeSrcPicker(); renderOnceCards(); return;
  }
  const sm = activeStrmEdit();
  if (sm) { sm.target_dir = fullPath; saveStrmCard(sm); refreshStrmCard(sm); closeSrcPicker(); return; }
  const m = activeEditMapping();
  if (m) { m.source = fullPath; markMappingDraft(m); refreshMappingCard(m); }
  closeSrcPicker();
}
let targetCid = "0";            // 当前选中目标目录 id（0=根）
let targetCidStack = [];        // 目录树导航栈
let targetNameStack = [];       // 目录名栈（拼接显示路径）
async function openTargetPicker(){
  targetCid = "0"; targetCidStack = []; targetNameStack = [];
  el("targetOverlay").hidden = false;
  el("targetSel").textContent = "未选择目录（将传到网盘根目录）";
  el("targetCrumb").textContent = "/";
  loadTargetDirs(targetCid);
}
function closeTargetPicker(){ el("targetOverlay").hidden = true; }
async function loadTargetDirs(cid){
  el("targetEmpty").textContent = "加载中…"; el("targetEmpty").hidden = false;
  el("targetTable").hidden = true;
  const tb = el("targetTable").querySelector("tbody"); tb.innerHTML="";
  const r = await call("dirs_only?cid="+encodeURIComponent(cid));
  el("targetEmpty").hidden = true;
  el("targetUpBtn").disabled = !targetCidStack.length;
  if(!r.success || !r.data){ el("targetEmpty").textContent = (r && r.message) || "加载失败"; el("targetEmpty").hidden=false; return; }
  const items = Array.isArray(r.data.items) ? r.data.items : [];
  if(!items.length){ el("targetEmpty").textContent = "此目录下没有子目录"; el("targetEmpty").hidden=false; return; }
  el("targetTable").hidden = false;
  for(const it of items){
    if (!it || typeof it !== "object") continue;
    const tr=document.createElement("tr");
    tr.style.cursor="pointer";
    tr.innerHTML=`<td><span class="glyph">${ICON_DIR}</span><span class="name">${esc(it.name)}</span></td>`;
    makeRowInteractive(tr, ()=>targetDirClick(it));
    tr.addEventListener("click", ()=>targetDirClick(it));
    tb.appendChild(tr);
  }
}
function targetDirClick(it){
  // 点目录：进入下一层，同时将该目录设为当前选中项
  targetCidStack.push(targetCid);
  targetNameStack.push(it.name);
  targetCid = String(it.cid);
  el("targetCrumb").textContent = "/" + targetNameStack.join("/");
  el("targetSel").textContent = "已选：" + el("targetCrumb").textContent;
  el("targetConfirmBtn").disabled = false;
  loadTargetDirs(targetCid);
}
function targetGoUp(){
  if(!targetCidStack.length) return;
  targetCid = targetCidStack.pop();
  targetNameStack.pop();
  el("targetCrumb").textContent = targetNameStack.length ? ("/" + targetNameStack.join("/")) : "/";
  el("targetSel").textContent = "已选：" + el("targetCrumb").textContent + "（可继续下钻）";
  el("targetConfirmBtn").disabled = false;
  loadTargetDirs(targetCid);
}
function targetConfirm(){
  if (onceMode){
    const crumb = el("targetCrumb").textContent || "/";
    if (onceMode.kind === "strm"){ onceSel.strm.source_cid = targetCid; onceSel.strm.source_name = crumb; }
    onceMode = null; closeTargetPicker(); renderOnceCards(); return;
  }
  const sm = activeStrmEdit();
  if (sm) { sm.source_cid = targetCid; sm.source_name = el("targetCrumb").textContent; saveStrmCard(sm); refreshStrmCard(sm); closeTargetPicker(); return; }
  const m = activeEditMapping();
  if (m) { m.target_cid = targetCid; m.target_path = el("targetCrumb").textContent; markMappingDraft(m); refreshMappingCard(m); }
  closeTargetPicker();
}

/* ---- 签到 ---- */
async function checkinNow(){
  const btn=el("signinNowBtn")||document.querySelector("#tab-signin .btn.primary");
  if(btn){ btn.disabled=true; btn.setAttribute("aria-busy","true"); }
  try { const r=await call("checkin_now","POST",{}); showToast(r.message||(r.success?"签到完成":"签到失败"),r.success); }
  finally { if(btn){ btn.disabled=false; btn.removeAttribute("aria-busy"); } refreshSigninStatus(); }
}
// 第四批：签到状态卡 + 最近签到记录（只读汇总；数据来自 history，ts 为毫秒）
async function refreshSigninStatus(){
  const body=el("signinHistBody"), table=el("signinHistTable"), empty=el("signinHistEmpty");
  if(!body) return;
  // 签到记录走独立账本（不受记录表 2000 条环形压实影响），服务端先按类型过滤再截断
  const r=await call("history?type=checkin&limit=100");
  const all=(r && r.success && r.data && Array.isArray(r.data.items)) ? r.data.items : [];
  const items=all.filter(it=>it && typeof it==="object" && it.type==="checkin")
    .map(it=>({ ts:Number(it.ts)||0, ok:it.ok!==false, skipped:!!it.skipped, detail:it.detail||it.title||"每日签到" }))
    .filter(it=>it.ts>0)
    .sort((a,b)=>b.ts-a.ts);
  const now=new Date();
  const pad=n=>String(n).padStart(2,"0");
  const fmt=ts=>{ const d=new Date(ts); return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  const isToday=ts=>{ const d=new Date(ts); return d.getFullYear()===now.getFullYear() && d.getMonth()===now.getMonth() && d.getDate()===now.getDate(); };
  // 跳过（skipped）表示当日已签到过，同样算“今日已签”
  const today=items.find(it=>it.ok && isToday(it.ts));
  const last=items[0];
  const st=el("signinTodayState");
  if(st){ st.textContent=today?"已签到":"未签到"; st.className="pill "+(today?"ok":"neutral"); }
  const la=el("signinLastAt"); if(la) la.textContent=last?fmt(last.ts):"—";
  const lr=el("signinLastResult");
  if(lr){
    lr.textContent=last?(last.ok?(last.skipped?"已跳过":"成功"):"失败"):"—";
    lr.className="pill "+(!last?"neutral":(last.ok?(last.skipped?"warn":"ok"):"danger"));
  }
  const top=items.slice(0,5);
  if(table) table.hidden=!top.length;
  if(empty) empty.hidden=!!top.length;
  body.innerHTML=top.map(it=>{
    const cls=it.ok?(it.skipped?"warn":"ok"):"danger";
    const label=it.ok?(it.skipped?"已跳过":"成功"):"失败";
    return `<tr><td class="col-when">${esc(fmt(it.ts))}</td>`+
           `<td class="col-detail" title="${escAttr(it.detail)}">${esc(it.detail)}</td>`+
           `<td class="col-result"><span class="pill ${cls}">${label}</span></td></tr>`;
  }).join("");
}
// 签到时段显示跟随「应用中心 → 运行设置」配置（配置项已迁移；2026-09-17）
async function refreshSigninRange(){
  const r=await call("get_config");
  if(!r.success)return;
  const d=r.data||{};
  const range=d.checkin_time_range;
  const sr=el("signinRange"); if(sr&&range) sr.textContent=range;
  // 自动签到开关提示（运行设置唯一写入口；手动签到不受影响）
  const hint=el("signinAutoHint");
  if(hint) hint.textContent = d.checkin_enabled ? "" : "每日自动签到已关闭（定时不执行）；手动签到仍可用";
}

/* ---- STRM ---- */
let strmCards = [];
let activeStrmRef = null;       // 当前编辑的 STRM 卡片对象引用（选择器回填目标）
// 不用 id 匹配：新卡片 id 为空串，保存后 id 更新+重渲染会使 id 匹配失效（同上传卡片）。
function activeStrmEdit(){ return activeStrmRef; }
/* STRM 基础地址：可手动填写（存 strm_base_url），自动补充播放中转端口 */
async function saveStrmBase(){
  const rc = await call("strm_status");
  if (!rc.success || !rc.data) return;
  const d = rc.data;
  // 回填输入框：手动配置过则显示配置原值，否则显示自动推导的基础地址
  el("strmBaseUrl").value = d.manual_base_url || d.base_url || "";
  el("strmRelayHint").textContent =
    `实际地址：${d.base_url || "未确定"}（播放代理端口 ${d.relay_port}）`;
  // 外网提示：手动填写公网可达地址 + 路由器配对代理端口，否则外网播放器无法访问
  const extHint = el("strmOutboundHint");
  if (extHint) {
    const manual = d.manual_base_url || "";
    extHint.textContent = manual
      ? "外网播放：地址要能在外面打开，路由器也得放行这个端口。"
      : "外网播放：填一个在外面能打开的地址，路由器要放行这个端口。";
  }
  renderStrmOverview(d.job);
}
function bindStrmBaseEdit(){
  const input = el("strmBaseUrl");
  if (!input || input.dataset.bound) return;
  input.dataset.bound = "1";
  input.addEventListener("change", () => { markDirty("strm"); }); // 手动保存模式：只标记，由「保存设置」提交
}
async function refreshStrmPage(){
  try { if (typeof loadStrmMappings === "function") await loadStrmMappings(); } catch (e) {}
  try { if (typeof loadProjectionCompare === "function") await loadProjectionCompare(); } catch (e) {}
  try { if (typeof loadRetransfer === "function") await loadRetransfer(); } catch (e) {}
  try { if (typeof refreshStrmStatus === "function") await refreshStrmStatus(); } catch (e) {}
  showToast("已刷新", true);
}
async function loadStrmMappings(){
  const r = await call("strm_mappings");
  strmCards = (r.success && r.data && Array.isArray(r.data.mappings)) ? r.data.mappings : [];
  renderStrmCards();
  const hp = el("strmHelp");
  if (hp) hp.textContent = strmCards.length ? `${strmCards.length} 个配对` : "";
  await saveStrmBase();
  bindStrmBaseEdit();
    // 增量生成开关状态（strm_incremental 由本页直接读写，不再重复出现在应用配置）
    const rc = await call("strm_status");
    if (rc.success && rc.data) {
      const d = rc.data;
      const inc = d.incremental !== false;
      el("strmIncremental").checked = inc;
      renderStrmOverview(d.job);
      // 复制刮削及字幕开关状态（strm_copy_sidecar，兼容旧键 strm_add_subtitles）
      const rc2 = await call("get_config");
      if (rc2.success && rc2.data) {
        const cfg = rc2.data;
        const v = cfg.strm_copy_sidecar ?? cfg.strm_add_subtitles;
        el("strmAddSubtitles").checked = v !== false;
      }
    }
    return r;
  }
  // 增量生成开关：即时保存到配置（save_config 白名单含 strm_incremental）
  // 复制刮削及字幕开关：由页级「保存设置」统一提交（strm_copy_sidecar，读取兼容旧键 strm_add_subtitles）
  function renderStrmCards(){
  const box = el("strmList");
  box.innerHTML = "";
  el("strmEmpty").hidden = strmCards.length > 0;
  try {
    var gb = el("strmGenerateBtn");
    if (gb){
      var has = strmCards.length > 0;
      gb.disabled = !has;
      gb.title = has ? "" : "先添加配对，再生成 STRM";
      var note = el("strmActionsHint");
      if (!note && gb.parentNode){
        note = document.createElement("span");
        note.id = "strmActionsHint";
        note.className = "muted";
        note.style.fontSize = "12px";
        gb.parentNode.insertBefore(note, gb.nextSibling);
      }
      if (note) note.textContent = has ? "" : "先点「添加配对」，再生成 STRM";
    }
  } catch (e) {}
  for (const m of strmCards){
    if (!m || typeof m !== "object") continue;
    try { box.appendChild(strmCardEl(m)); }
    catch (e) { console.error("STRM 配对卡渲染失败，已跳过：", e); }
  }
}
function strmCardEl(m){
  const wrap = document.createElement("div");
  wrap.className = "pane";
  wrap.style.marginBottom = "var(--sp-3)";
  wrap.style.padding = "var(--density-pad) var(--sp-4)";
  const srcPath = m.source_name || m.source_cid;
  const srcShow = m.source_cid ? `<span class="mono strm-path" title="${escAttr(srcPath)}">${esc(srcPath)}</span>` : `<span class="muted">未选择 115 目录</span>`;
  const tgtShow = m.target_dir ? `<span class="mono strm-path" title="${escAttr(m.target_dir)}">${esc(m.target_dir)}</span>` : `<span class="muted">未选择输出目录</span>`;
  wrap.innerHTML = `
    <div class="field-row" style="justify-content:space-between;gap:var(--sp-2)">
      <input class="input mono" style="flex:1;min-width:140px;max-width:260px" value="${escAttr(m.name)}" data-field="name" placeholder="配对名称">
      <label class="switch" title="启用/关闭">
        <input type="checkbox" data-field="enabled" ${m.enabled !== false ? "checked" : ""}>
        <span class="track"></span>
      </label>
      <button class="btn btn-sm btn-danger" data-act="del">删除</button>
    </div>
    <div class="field-row" style="margin-top:10px;align-items:center;gap:var(--sp-2)">
      <span class="muted" style="width:62px;flex:none">115 目录</span>
      <button class="btn" data-act="pick-src">选择 115 目录</button>
      <div style="flex:1;min-width:0" data-role="src-show">${srcShow}</div>
    </div>
    <div class="field-row" style="margin-top:8px;align-items:center;gap:var(--sp-2)">
      <span class="muted" style="width:62px;flex:none">输出目录</span>
      <button class="btn" data-act="pick-tgt">选择输出目录</button>
      <div style="flex:1;min-width:0" data-role="tgt-show">${tgtShow}</div>
    </div>`;
  const nameInput = wrap.querySelector('input[data-field="name"]');
  nameInput.addEventListener("input", ()=>{ m.name = nameInput.value.trim() || "未命名配对"; saveStrmCard(m); });
  const ena = wrap.querySelector('input[data-field="enabled"]');
  ena.addEventListener("change", ()=>{ m.enabled = ena.checked; saveStrmCard(m); });
  wrap.querySelector('[data-act="del"]').addEventListener("click", async ()=>{
    let records = 0;
    if (m.id){
      try {
        const st = await call("strm_mapping_stats?id=" + encodeURIComponent(m.id));
        records = Number(st && st.success && st.data && st.data.records) || 0;
      } catch (e) { records = 0; }
    }
    if(!await confirmAction({
      title: "移除 STRM 配对",
      desc: "将移除 STRM 配对「" + (m.name || "") + "」。\n" +
        "只删这条配置：本地 STRM、网盘文件都不会被删除。\n" +
        (records > 0
          ? "该名下已有 " + records + " 条记录。移除后这些记录会失去归属（文件仍在，但不再被这条配对管理），" +
            "以后可能显示为「无主记录」。\n"
          : "该名下还没有记录\n") +
        "能恢复：重新添加同样的配对即可（已有的 STRM 会按新配对继续同步）。",
      okText: "移除配对",
    })) return;
    if(m.id) await call("delete_strm_mapping", "POST", { id: m.id });
    strmCards = strmCards.filter(x => String(x.id) !== String(m.id));
    renderStrmCards();
  });
  wrap.querySelector('[data-act="pick-src"]').addEventListener("click", ()=>{ activeEditRef = null; activeStrmRef = m; onceMode = null; openTargetPicker(); });
  wrap.querySelector('[data-act="pick-tgt"]').addEventListener("click", ()=>{ activeEditRef = null; activeStrmRef = m; onceMode = null; openSrcPicker(); });
  m._srcShowEl = wrap.querySelector('[data-role="src-show"]');
  m._tgtShowEl = wrap.querySelector('[data-role="tgt-show"]');
  return wrap;
}
// 局部刷新 STRM 卡片显示的源目录/输出目录（确认选择后立即可见）
function refreshStrmCard(m){
  if (m._srcShowEl){
    m._srcShowEl.innerHTML = m.source_cid
      ? `<span class="mono">${esc(m.source_name || m.source_cid)}</span>`
      : `<span class="muted">未选择 115 目录</span>`;
  }
  if (m._tgtShowEl){
    m._tgtShowEl.innerHTML = m.target_dir
      ? `<span class="mono">${esc(m.target_dir)}</span>`
      : `<span class="muted">未选择输出目录</span>`;
  }
}
async function saveStrmCard(m){
  const r = await call("save_strm_mapping", "POST", {
    id: m.id || "",
    name: m.name || "未命名配对",
    source_cid: m.source_cid || "",
    source_name: m.source_name || "",
    target_dir: m.target_dir || "",
    enabled: m.enabled !== false,
  });
  if (r.success && !m.id && r.data && r.data.id) {
    m.id = r.data.id;
    renderStrmCards();
  }
  el("strmResult").textContent = r.success ? (r.message || "已保存") : (r.message || "保存失败");
  tint("strmResult", r.success);
  showToast(el("strmResult").textContent,r.success);
}
async function addStrmCard(){
  const name = "STRM 配对 " + (strmCards.length + 1);
  strmCards.push({ id: "", name, source_cid: "", source_name: "", target_dir: "", enabled: true });
  renderStrmCards();
  const first = el("strmList").querySelector('input[data-field="name"]');
  if (first) first.focus();
}
/* ---- STRM 后台任务：入队 + 进度轮询 + 取消（1.4.7） ---- */
let strmJobTimer = null;   // 轮询定时器（完成/切走即清理，防止泄漏）
let strmJobId = null;      // 本次提交的任务 id
function strmJobTerminal(state){ return state === "done" || state === "error" || state === "cancelled"; }
function stopStrmJobPoll(hideCard){
  if (strmJobTimer){ clearInterval(strmJobTimer); strmJobTimer = null; }
  // 注意：不清 strmJobId —— 切走再回来要靠它认出「还是那个任务」。
  // 任务 id 只在任务本身结束时由 pollStrmJob 清理。
  if (hideCard){ const card = el("strmJobCard"); if (card) card.hidden = true; }
}
/** 切回 STRM 页 / 回到前台时用：从后端把当前任务进度拉回来并恢复轮询。 */
async function resumeStrmJob(){
  try {
    const r = await call("strm_job");
    if (!r || !r.success) return;
    const d = r.data || {};
    const job = d.job || null;
    if (!job) return;                       // 没任务：保持卡片隐藏
    strmJobId = job.id || strmJobId;
    // 先把轮询接上，再渲染：渲染出问题也不能把进度显示彻底弄丢
    if (!strmJobTerminal(job.state) && !strmJobTimer){
      strmJobTimer = setInterval(pollStrmJob, 1000);
    }
    try {
      renderStrmJob(job, Number(d.queue) || 0);
    } catch (err) { /* 卡片渲染失败不影响轮询 */ }
    if (strmJobTimer) pollStrmJob();
  } catch (err) { /* 拉不到就等下一次轮询 */ }
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  const active = document.querySelector("#tabs button.active");
  if (active && active.dataset.tab === "link") void resumeStrmJob();
});
// 第四批：任务状态 → 文案/配色（只做展示配对，不改变既有状态判定）
function strmStateInfo(job){
  if (!job) return { label: "—", cls: "neutral" };
  switch (job.state){
    case "done": return Number(job.errors) > 0 ? { label: "完成（有错误）", cls: "warn" } : { label: "成功", cls: "ok" };
    case "error": return { label: "失败", cls: "danger" };
    case "cancelled": return { label: "已中止", cls: "warn" };
    case "queued": return { label: "排队中", cls: "info" };
    case "running": return { label: "进行中", cls: "info" };
    default: return { label: String(job.state || "未知"), cls: "neutral" };
  }
}
// 第四批：同步概览四格（相对时间 / 结果+错误数 / 变更 / 清理）
function fmtRelativeTime(ts){
  const t = Number(ts) || 0;
  if (!t) return "—";
  const diff = Date.now() - t;
  if (diff < 60e3) return "刚刚";
  if (diff < 3600e3) return Math.floor(diff / 60e3) + " 分钟前";
  if (diff < 86400e3) return Math.floor(diff / 3600e3) + " 小时前";
  const days = Math.floor(diff / 86400e3);
  if (days === 1) return "昨天";
  if (days < 7) return days + " 天前";
  return new Date(t).toLocaleDateString();
}
function fmtStrmDuration(job){
  const start = Number(job && job.startedAt) || 0, end = Number(job && job.finishedAt) || 0;
  if (!start || !end || end < start) return "";
  const sec = Math.max(1, Math.round((end - start) / 1000));
  if (sec < 60) return "用时 " + sec + " 秒";
  const m = Math.floor(sec / 60), s = sec % 60;
  return "用时 " + m + " 分 " + (s ? s + " 秒" : "");
}
function toggleStrmOverview(){
  const box = el("strmOverview"), btn = el("strmStatsToggle");
  const open = !(box && box.classList.contains("is-expanded"));
  if (box) box.classList.toggle("is-expanded", open);
  if (btn){ btn.setAttribute("aria-expanded", open ? "true" : "false"); btn.textContent = open ? "收起" : "明细"; }
}
function renderStrmOverview(job){
  const box = el("strmOverview"), empty = el("strmOverviewEmpty");
  if (!job) {
    if (box) box.hidden = true;
    if (empty) empty.hidden = false;
    return;
  }
  if (box) box.hidden = false;
  if (empty) empty.hidden = true;
  const ts = Number(job.finishedAt || job.startedAt || 0);
  const t = el("strmStatTime");
  if (t) {
    t.textContent = ts ? fmtRelativeTime(ts) : "—";
    t.title = ts ? new Date(ts).toLocaleString() : "";
  }
  const dur = el("strmStatDuration"), dtext = fmtStrmDuration(job);
  if (dur){ dur.hidden = !dtext; dur.textContent = dtext; }
  const info = strmStateInfo(job);
  const rs = el("strmStatResult");
  if (rs){ rs.textContent = info.label; rs.className = "pill " + info.cls; }
  const errors = Number(job.errors) || 0, err = el("strmStatErrors");
  if (err){ err.hidden = errors <= 0; err.textContent = errors > 0 ? "错误 " + errors : ""; }
  const mk = (label, n) => '<span class="' + (Number(n) ? "" : "so-zero") + '">' + label + " " + (Number(n) || 0) + "</span>";
  const au = el("strmStatAddUpd");
  if (au) au.innerHTML = mk("新增", job.added) + " · " + mk("更新", job.updated);
  const ds = el("strmStatDelSkip");
  if (ds) ds.innerHTML = mk("删除", job.removed) + " · " + mk("跳过", job.skipped);
}
function strmJobSummary(job){
  if (!job) return "暂无 STRM 任务";
  if (job.state === "cancelled") return "STRM 生成已取消";
  if (job.state === "error") return job.message || "STRM 生成失败";
  const parts = [`新增 ${job.added || 0}`, `更新 ${job.updated || 0}`, `删除 ${job.removed || 0}`, `跳过 ${job.skipped || 0}`];
  if (Number(job.errors) > 0) parts.push(`错误 ${job.errors}`);
  if (job.message) return `${job.message}；${parts.join(" / ")}`;
  return `生成完成：${parts.join(" / ")}`;
}
function renderStrmJob(job, queue){
  const card = el("strmJobCard");
  if (!card) return;
  card.hidden = false;
  const text = el("strmJobText"), bar = el("strmJobBar"), btn = el("strmJobCancelBtn");
  let label = "等待任务…", pct = 0;
  if (job && job.state === "queued"){
    label = `排队中（前面还有 ${Math.max(0, Number(queue) || 0)} 个任务）`;
  } else if (job && job.state === "running"){
    const total = Math.max(1, Number(job.mappingTotal) || 1);
    const idx = Math.max(1, Math.min(total, Number(job.mappingIndex) || 1));
    const mp = `第 ${idx}/${total} 个配对`;
    if (job.phase === "write"){
      label = `写入中：新增 ${job.added || 0} / 更新 ${job.updated || 0} / 删除 ${job.removed || 0} / 跳过 ${job.skipped || 0}（${mp}）`;
      pct = ((idx - 1) + 0.5) / total * 100;
    } else if (job.phase === "finalize"){
      label = `收尾中：新增 ${job.added || 0} / 更新 ${job.updated || 0} / 删除 ${job.removed || 0} / 跳过 ${job.skipped || 0}（${mp}）`;
      pct = (idx / total) * 100;
    } else {
      const name = job.mappingName ? ` ${job.mappingName}` : "";
      const dt = Number(job.dirsTotal) || 0;
      const dirTxt = dt > 0 ? `${job.dirsScanned || 0}/${dt}` : `${job.dirsScanned || 0}`;
      label = `生成 STRM（全部）中：目录 ${dirTxt}，媒体 ${job.filesFound || 0} 个（${mp}${name}）`;
      pct = ((idx - 1) + 0.1) / total * 100;
    }
  } else if (job){
    if (job.state === "done" || job.state === "error" || job.state === "cancelled"){
      label = strmJobSummary(job);
    } else {
      label = job.message ? `任务结束：${job.message}` : `任务结束：${job.state || "未知状态"}`;
    }
    pct = 100;
  }
  if (text) text.textContent = label;
  if (bar) bar.style.width = `${Math.min(100, Math.max(0, pct)).toFixed(1)}%`;
  if (btn) btn.hidden = !(job && job.state === "running");
  const st = el("strmJobState");
  if (st){ const info = job ? strmStateInfo(job) : { label: "任务", cls: "neutral" }; st.textContent = info.label; st.className = "pill " + info.cls; }
  card.classList.toggle("card-danger", !!(job && (job.state === "error" || job.state === "cancelled")));
  if (job && strmJobTerminal(job.state)) renderStrmOverview(job);
}
async function pollStrmJob(){
  if (!strmJobTimer) return;
  const r = await call("strm_job");
  if (!strmJobTimer) return;   // 请求期间已停止轮询（切页/完成）
  if (!r.success){
    const text = el("strmJobText");
    if (text) text.textContent = r.message || "读取任务进度失败，重试中…";
    return;
  }
  const d = r.data || {};
  const job = d.job || null;
  const queue = Number(d.queue) || 0;
  if (job && strmJobId && job.id !== strmJobId && job.state === "running"){
    // 自己提交的任务还在队列里，当前显示的是前一个任务：前面至少还有它 1 个
    renderStrmJob({ state: "queued" }, Math.max(1, queue + 1));
    return;
  }
  renderStrmJob(job, queue);
  if (job && strmJobTerminal(job.state) && (!strmJobId || job.id === strmJobId)) finishStrmJob(job);
}
function finishStrmJob(job){
  stopStrmJobPoll(true);
  strmJobId = null;   // 任务已结束：清掉 id，避免切页回来又把旧任务当成"当前任务"
  const box = el("strmResult");
  if (box){
    box.textContent = strmJobSummary(job);
    tint("strmResult", job.state === "done" && !(Number(job.errors) > 0));
    showToast(box.textContent, job.state === "done" && !(Number(job.errors) > 0));
  }
  loadStrmMappings();
}
async function cancelStrmJob(){
  if (!await confirmAction({
    title: "中止 STRM 生成",
    desc: "正在处理的生成任务会尽快停下。\n" +
      "已生成的文件都保留，不会删除任何东西。\n" +
      "能恢复：重新生成即可继续。",
    okText: "中止生成",
  })) return;
  const btn = el("strmJobCancelBtn");
  if (btn){ btn.disabled = true; btn.textContent = "中止中…"; }
  const r = await call("strm_cancel", "POST", {});
  if (btn){ btn.disabled = false; btn.textContent = "中止"; }
  if (r && r.message){ const text = el("strmJobText"); if (text) text.textContent = r.message; }
}
async function runStrmSync(){
  stopStrmJobPoll(true);
  el("strmResult").textContent = "正在提交生成任务…";
  tint("strmResult");
  // P2：点这个按钮 = 手动全量（带确认标记）；自动路径不传 mode，后端按增量处理
  const r = await call("strm_sync", "POST", { mode: "full", confirm_full: true });
  if (!r.success){
    el("strmResult").textContent = r.message || "生成失败";
    tint("strmResult", false);
    showErrorBar("strm", "生成失败：" + friendlyError(r), "strmSync");
    showToast(el("strmResult").textContent,false);
    return;
  }
  hideErrorBar("strm");
  const d = r.data || {};
  if (!d.queued){
    // 兼容旧服务端同步返回
    el("strmResult").textContent = r.message || "生成完成";
    tint("strmResult", true);
    showToast(el("strmResult").textContent,true);
    loadStrmMappings();
    return;
  }
  strmJobId = d.job_id || null;
  // d.queue 含自身；真正在前面排队的任务数是 queue-1
  renderStrmJob({ state: "queued" }, Math.max(0, (Number(d.queue) || 0) - 1));
  el("strmResult").textContent = "已提交，后台正在生成…";
  tint("strmResult");
  strmJobTimer = setInterval(pollStrmJob, 1000);
  pollStrmJob();
}
// 离开页面时清掉轮询定时器（不残留闭包/请求）
window.addEventListener("beforeunload", () => { stopStrmJobPoll(false); stopStrmDeletePoll(); });
window.addEventListener("pagehide", stopDupCloudPolls);

/* ---- 设置（配置项已迁移至应用中心「运行设置」，此处仅展示版本） ---- */
async function loadSettings(){
  const r=await call("get_config");
  if(!r.success || !r.data)return;
  const d=r.data;
  // 侧边栏底部版本徽标动态跟随实际版本（不再硬编码；2026-09-17 修复 1.1.0 残留）
  if (el("appVersion")) {
    // 显示「版本 + 短提交号」：版本只在功能节点变，日常改动靠提交号区分
    const ver = d.function_version || d.version || "1.0.0";
    el("appVersion").textContent = d.build_label || ("v" + ver + (d.build_commit ? " · " + d.build_commit : ""));
  }
  await loadAppSettings(d);
}
/* 应用设置：全部迁移到前端（原应用中心运行设置字段），单一入口 */
function setCfgCheck(id, v){ const e=el(id); if (e) e.checked = v === true || v === "true"; }
function setCfgSelect(id, v){ const e=el(id); if (e) e.value = String(v === undefined || v === null ? "" : v); }
async function loadAppSettings(d){
  if(!d){ const r=await call("get_config"); if(!r.success || !r.data)return; d=r.data; }
  cfgSnapshot = d || {};
  setCfgCheck("cfgEnabled", d.enabled);
  setCfgCheck("cfgFeishuEnabled", d.feishu_enabled);
  setCfgCheck("upGenStrm", d.upload_generate_strm);
  setCfgCheck("upDelSrc", d.upload_delete_source);
  setCfgSelect("upConflict", d.upload_conflict_policy);
  setCfgSelect("upRisk", d.upload_risk_profile);
  setCfgSelect("rateLimit", d.rate_limit_profile);
  setCfgCheck("checkinEnabled", d.checkin_enabled);
  setCfgCheck("checkinNotify", d.checkin_notify);
  if (el("checkinTimeRange")) el("checkinTimeRange").value = d.checkin_time_range || "06:00-09:00";
  if (el("relayPortInput")) el("relayPortInput").value = d.relay_port || 3667;
  renderCleanupSwitch(d);
}
async function saveCfgBool(ctlId, key){
  // 兼容旧调用（不再有 onchange 引用）；新逻辑走 saveXxxCfg 页级保存
  const checked = el(ctlId).checked === true;
  const r = await call("save_config", "POST", { [key]: checked });
  if (!r.success) el(ctlId).checked = !checked;
}
/* ---- 功能热更新（左下角入口，免 fpk） ---- */
let hotfixState = { has_update: false, version: "", changed: 0 };
async function hotfixMiniClick(){
  if (hotfixState.has_update) return hotfixMiniApply();
  await hotfixMiniCheck();
}
async function hotfixMiniCheck(){
  const btn = el("hotfixMiniBtn"), st = el("hotfixMiniStatus");
  if (btn) btn.disabled = true;
  if (st){ st.hidden = false; st.textContent = "检查中…"; }
  const r = await call("check_hotfix");
  const d = r.data || {};
  hotfixState.has_update = !!d.has_update;
  hotfixState.version = d.version || "";
  hotfixState.changed = Array.isArray(d.changed) ? d.changed.length : 0;
  if (!r.success){
    if (st) st.textContent = (r.message || "检查失败") + "（可稍后重试）";
    if (btn) btn.disabled = false;
    return;
  }
  if (!d.has_update){
    if (st) st.textContent = "功能已是最新（v" + (d.version || "?") + "）";
    if (btn) btn.disabled = false;
    setTimeout(() => { if (st && !hotfixState.has_update) st.hidden = true; }, 4000);
    return;
  }
  if (st) st.textContent = "发现功能更新 v" + d.version + "（" + (Array.isArray(d.changed) ? d.changed.length : 0) + " 个文件）";
  if (btn){ btn.textContent = "应用功能更新"; btn.disabled = false; }
}
async function hotfixMiniApply(){
  const btn = el("hotfixMiniBtn"), st = el("hotfixMiniStatus");
  // 不再要求打字口令：一次确认弹窗，但把「会重启、期间短暂不可用、更新到哪个版本」说清楚。
  const ver = hotfixState.version || "";
  const files = Number(hotfixState.changed) || 0;
  const okGo = await openPhraseDialog({
    title: "应用功能更新" + (ver ? " · v" + ver : ""),
    desc:
      "将下载并替换运行时代码" + (ver ? "，更新到 v" + ver : "") +
      (files ? "（" + files + " 个文件）" : "") + "。\n" +
      "完成后会重启应用：重启期间应用会短暂不可用（大约十几秒），" +
      "正在跑的同步/上传任务会被打断，未完成的会在重启后继续或重来。\n" +
      "重启完成后，文件监听与自动检查会按设置自动恢复。",
    okText: "更新并重启",
  });
  if (!okGo) return;
  if (btn) btn.disabled = true;
  if (st) st.textContent = "正在下载并应用，完成后自动重启…";
  const r = await call("apply_hotfix", "POST", {});
  const msg = (r.data && r.data.message) || r.message || "完成";
  if (st) st.textContent = msg;
  if (r.success && r.data && r.data.restarting){ setTimeout(() => location.reload(), 12000); return; }
  if (btn){ btn.disabled = false; }
}
/* ---- 日志 ---- */
let logLoadFailed = false;  // 最近一次日志请求是否失败（失败 ≠ 没有日志）
let logLoaded = [];
let logIncludeLegacy = false;   // 本轮可见数据全是历史导入记录时，兜底把它们显示出来
let logLastStats = { raw: 0, shown: 0, legacy: 0 };         // 当前已加载日志（升序，含 id/_ts，便于「加载更早」）
let logHasEarlier = false;
let logEarlierLegacyOnly = false;
let logEarlierLoading = false;
let taskExpanded = new Set();
let taskLogCache = new Map();
let taskLogLoading = new Set();
let timelineRenderFrom = null;   // null = 跟随最新；否则为窗口起点（加载更早后前移）
let warnPlus = false;
let pendingNewCount = 0;
let logFollowPaused = false;      // 上滚超过阈值 → 暂停跟随
let logScrollGuardUntil = 0;      // 程序化滚动的静默期（防误判为用户上滚）
let lastRenderedUnits = [];
let lastSeenLogTs = 0;
let lastSeenLogId = "";
const TIMELINE_RENDER_LIMIT = 120;
const LOG_MAX_ROWS = 300;   // 与 records?scope=log&limit=2000 + 末尾 300 窗口对齐
const LOG_STORE_LIMIT = 1500;   // 前向数据层只保留最近 1500 条（替代折叠降噪）
const LOG_LOOKBACK_LIMIT = 3000; // 回看（加载更早）不按 1500 裁剪，只保留 3000 条上限
const LOG_FOLLOW_GAP = 40;      // 距底超过 40px → 暂停跟随
const LOG_FOLLOW_RESUME_GAP = 8; // 距底 ≤8px → 恢复跟随（滞回，防抖）
const TYPE_LABELS = { UPLOAD:"上传", STRM:"STRM", WATCH:"监听", CHECKIN:"签到", RISK:"风控", CONFIG:"配置", LINK:"取链", SYSTEM:"系统" };
function timelineWindowStart(total, from){
  const latest = Math.max(0, total - TIMELINE_RENDER_LIMIT);
  // 前向（from=null）只渲染最近 120 单元；回看（from 有值）从该起点渲染到末尾。
  if (from == null) return latest;
  return Math.max(0, Math.min(from, latest));
}
/* 运行日志行渲染器（N1 后只保留 log 分支）。 */
function recordLineHtml(rec, variant, opts){
  if (!rec || typeof rec !== "object") return "";
  if (variant === "log"){
    const o = opts && typeof opts === "object" ? opts : {};
    const lv = String(rec.l || "INFO");
    const typ = TYPE_LABELS[String(rec.y || "SYSTEM")] || String(rec.y || "SYSTEM");
    const time = String(rec.t || "");
    // level/type 也来自后端日志数据，统一转义，避免构造的日志行注入 HTML。
    // 固定输出四个单元格：隐藏列用空 span 占位，保持四列网格对齐。
    const meta = (typeof logMeta === "function") ? logMeta(rec) : { result: "done", code: "" };
    const detail = '<span class="ls-detail">' +
      '<span class="ls-detail-row"><b>结果</b>' + escapeHtml(meta.result === "failed" ? "失败" : (meta.result === "skipped" ? "跳过" : "完成")) +
      (meta.code ? ' · reason_code <code>' + escapeHtml(meta.code) + '</code>' : '') + '</span>' +
      '<span class="ls-detail-row"><b>原文</b>' + escapeHtml(String(rec.x || "")) +
        '<button class="link-btn ls-copy" type="button" onclick="copyLogDetail(this)">复制原文</button></span>' +
      (rec.ts ? '<span class="ls-detail-row"><b>UTC</b>' + escapeHtml(String(rec.ts)) + '</span>' : '') +
      '</span>';
    return `<span class="ls-time">${escapeHtml(time)}</span>` +
      `<span class="ls-level ls-area-level${o.showLevel === false ? " ls-cell-empty" : ""}">${escapeHtml({INFO:"信息",WARN:"警告",ERROR:"错误",DEBUG:"调试"}[lv.toUpperCase()] || lv.toUpperCase())}</span>` +
      `<span class="ls-src ls-area-src${o.showSource === false ? " ls-cell-empty" : ""}">${escapeHtml(typ)}</span>` +
      `<span class="ls-msg ls-area-msg">${escapeHtml(rec.x || "")}</span>` + detail;
  }
  return "";
}
/* 统一转义核心：文本上下文只转 &<>；属性上下文额外转双引号（单引号按旧行为不转）。 */
function escapeHtml(s, attr){
  const out = String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
  return attr ? out.replace(/"/g,"&quot;") : out;
}
/* records item → legacy 行 + id/_ts（渲染仍用 t/l/y/x，额外字段只服务分页去重）。 */
function logItemsFromResponse(r){
  const raw = (r && r.data && Array.isArray(r.data.items)) ? r.data.items : [];
  return raw.map((it, idx) => {
    if (!it || typeof it !== "object") return null;
    const legacy = (it.legacy && typeof it.legacy === "object") ? it.legacy : it;
    // 缺 id 时补一个稳定 id：合并去重只收带 id 的条目，没有 id 会整批被静默丢弃
    // （现象就是「接口返回 2000 条、页面 0 条」）。
    const tsMs = Date.parse(it.ts) || Number(legacy.ts) || 0;
    const fallbackId = "auto-" + tsMs + "-" + idx;
    return Object.assign({}, legacy, {
      id: it.id || fallbackId,
      taskId: it.taskId || null,
      status: it.status || "",
      event: it.event || "",
      counts: it.counts || null,
      originId: it.originId || "",
      kind: "log",
      _ts: Date.parse(it.ts) || Number(legacy.ts) || 0,
    });
  }).filter(Boolean);
}
function mergeLogItems(a, b, limit){
  const map = new Map();
  for (const it of (a || []).concat(b || [])) if (it && it.id) map.set(it.id, it);
  const merged = Array.from(map.values()).sort((x, y) => (x._ts || 0) - (y._ts || 0));
  return limit == null ? merged : merged.slice(-limit);
}
function isLegacyRecord(x){
  if (!x) return false;
  const o = String(x.originId || "");
  return /^(history|log):/.test(o) || o.startsWith("legacy-") || String(x.id || "").includes("legacy");
}
function logStreamItems(){
  return logLoaded.filter(x => x && (logIncludeLegacy || !isLegacyRecord(x)))
    .sort((a, b) => (a._ts || 0) - (b._ts || 0) || String(a.id).localeCompare(String(b.id)));
}
function logLevelPass(rec){
  const sel = el("logLevelSel") ? el("logLevelSel").value : "ALL";
  const lv = String(rec.l || "INFO").toUpperCase();
  if (warnPlus || sel === "WARN+") return lv === "WARN" || lv === "ERROR";
  if (sel === "ERROR") return lv === "ERROR";
  return true;
}
function logHourKey(ts){
  const d = new Date(Number(ts) || 0);
  return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" +
    String(d.getDate()).padStart(2, "0") + "T" + String(d.getHours()).padStart(2, "0");
}
function logHourLabel(ts, withDate){
  const d = new Date(Number(ts) || 0);
  const hm = String(d.getHours()).padStart(2, "0");
  const day = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  return (withDate ? day + " " : "") + hm + ":00–" + hm + ":59";
}
function buildLogUnits(items){
  const units = [];
  let lastHour = "";
  let lastDate = "";
  for (const rec of items){
    const hk = logHourKey(rec._ts);
    if (hk !== lastHour){
      const dateKey = histDateKey(rec._ts);
      units.push({ type: "hour", key: "h:" + hk, label: logHourLabel(rec._ts, dateKey !== lastDate) });
      lastDate = dateKey;
      lastHour = hk;
    }
    units.push({ type: "line", key: "l:" + rec.id, rec });
  }
  return units;
}
function logLineHtml(rec, prev){
  const lv = String(rec.l || "INFO").toUpperCase();
  const err = lv === "ERROR";
  const warn = lv === "WARN";
  const src = String(rec.y || "SYSTEM");
  const showLevel = !prev || prev.lv !== lv;
  const showSource = !prev || prev.src !== src;
  return '<div class="ls-line' + (err ? " ls-error" : (warn ? " ls-warn" : "")) + '">' +
    recordLineHtml(rec, "log", { showLevel, showSource }) + '</div>';
}
function logScrollAfterAppend(box, atBottom, prevT){
  return atBottom ? box.scrollHeight : prevT;
}
/* 跟随状态机：>40px 暂停，≤8px 恢复，滞回带（8,40] 保持原状态，避免底部抖动。 */
function logNow(){
  return (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
}
function logFollowNext(paused, gap){
  if (gap > LOG_FOLLOW_GAP) return true;
  if (gap <= LOG_FOLLOW_RESUME_GAP) return false;
  return paused;
}
function logMeta(rec){
  const lv = String((rec && rec.l) || "INFO").toUpperCase();
  const text = String((rec && rec.x) || "");
  const skipped = /\[跳过\]|result=skipped/.test(text);
  const failed = lv === "ERROR";
  const m = text.match(/reason_code=([A-Z0-9_]+)/);
  return { result: failed ? "failed" : (skipped ? "skipped" : "done"), code: m ? m[1] : "" };
}
let logResultFilter = "ALL";
let logGroupByTask = false;
function toggleLogGroup(btn){
  logGroupByTask = !logGroupByTask;
  if (btn){ btn.setAttribute("aria-pressed", logGroupByTask ? "true" : "false"); btn.classList.toggle("is-on", logGroupByTask); }
  renderLogStream();
}
function logResultPass(rec){
  if (logResultFilter === "ALL") return true;
  return logMeta(rec).result === logResultFilter;
}
function setLogResult(v){
  logResultFilter = String(v || "ALL");
  document.querySelectorAll('#tab-records [data-log-result]').forEach(function(b){
    const on = b.dataset.logResult === logResultFilter;
    b.classList.toggle("is-on", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
  renderLogStream();
}
function setLogCategory(v){
  const sel = el("logSourceSel");
  if (sel) sel.value = v || "";
  document.querySelectorAll('#tab-records [data-log-cat]').forEach(function(b){
    const on = (b.dataset.logCat || "") === (v || "");
    b.classList.toggle("is-on", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
  reloadLogStream();
}
function updateLogOverview(all){
  const scope = el("logOverviewScope");
  const doneEl = el("logOverviewDone");
  const skipEl = el("logOverviewSkip");
  const errEl = el("logOverviewErr");
  if (!errEl || !doneEl || !skipEl) return;
  const recent = (all || []).slice(-200);
  let done = 0, skipped = 0, failed = 0;
  for (const r of recent){
    const meta = logMeta(r);
    if (meta.result === "failed") failed += 1;
    else if (meta.result === "skipped") skipped += 1;
    else done += 1;
  }
  if (scope) scope.textContent = String(recent.length);
  doneEl.textContent = String(done);
  skipEl.textContent = String(skipped);
  errEl.textContent = String(failed);
}
function logFollowBtn(){
  const bar = el("logFollowBar");
  const btn = el("logNewBtn");
  if (bar) bar.hidden = !logFollowPaused;
  if (!btn) return;
  btn.textContent = pendingNewCount > 0 ? "回到最新 · " + pendingNewCount + " 条新" : "回到最新 ↓";
}
/* 用户滚动监听：程序化吸附后的 200ms 内忽略，避免被自身滚动误判为用户上滚。 */
function initLogFollow(){
  const box = el("recordsTimeline");
  if (!box || box.dataset.logFollowBound === "1") return;
  box.dataset.logFollowBound = "1";
  box.addEventListener("click", function(ev){
    const row = ev.target && ev.target.closest ? ev.target.closest(".ls-line") : null;
    if (row) row.classList.toggle("expanded");
  });
  box.addEventListener("scroll", function(){
    if (logNow() < logScrollGuardUntil) return;
    if (logNow() < logPinUntil) return;   // 首次贴底期间不因高度变化误判「用户上滚」
    const gap = box.scrollHeight - box.scrollTop - box.clientHeight;
    logFollowPaused = logFollowNext(logFollowPaused, gap);
    if (!logFollowPaused) pendingNewCount = 0;
    logFollowBtn();
  });
}
function logUnitHtml(u, prevLine){
  if (u.type === "hour") return '<div class="ls-hour">' + esc(u.label) + '</div>';
  if (u.type === "line") return logLineHtml(u.rec, prevLine);
  return "";
}
function copyLogUnits(units){
  return units.slice();
}
function computeLogAppend(prev, next){
  if (!prev.length) return { mode: "full" };
  for (let k = 0; k < prev.length; k += 1){
    const j = next.findIndex(u => u.type === prev[k].type && u.key === prev[k].key);
    if (j < 0) continue;
    const count = Math.min(prev.length - k, next.length - j);
    if (count <= 0) continue;
    let ok = true;
    for (let i = 0; i < count; i += 1){
      const a = prev[k + i], b = next[j + i];
      if (a.type !== b.type || a.key !== b.key){ ok = false; break; }
    }
    if (!ok) continue;
    return { mode: "append", drop: k, from: j + count };
  }
  return { mode: "full" };
}
function logFilterActive(){
  return !!(warnPlus ||
    (el("logLevelSel") && el("logLevelSel").value !== "ALL") ||
    (el("logSourceSel") && el("logSourceSel").value) ||
    (el("logRangeSel") && el("logRangeSel").value !== "all"));
}
function updateLogChrome(all, items, atBottom){
  updateLogOverview(all);
  const sk = el("logSkeleton");
  if (sk) sk.hidden = true;
  const block = el("logEmptyBlock");
  const empty = el("timelineEmpty");
  const active = logFilterActive();
  if (block && empty){
    const tl = el("recordsTimeline");
    if (items.length){
      block.hidden = true;
      if (tl) tl.hidden = false;
    } else {
      // 手机端空态用整块提示；桌面端保留列表高度，避免整页塌成一条
      const mobile = typeof window !== "undefined" && window.matchMedia
        && window.matchMedia("(max-width: 767.98px)").matches;
      if (tl) tl.hidden = !!mobile;
      // 三种情况分开：加载失败 / 有筛选没匹配 / 本来就没有
      if (logLoadFailed){
        empty.textContent = "日志加载失败，原因见上方提示，可点「重试」";
      } else if (logLastStats.raw > 0 && logLastStats.legacy === logLastStats.raw){
        empty.textContent = "这 " + logLastStats.raw + " 条都是升级时导入的历史记录，运行日志里不单独显示" +
          (active ? "（当前筛选条件下也没有匹配项）" : "");
      } else if (active){
        empty.textContent = "没有匹配的日志（当前筛选条件）";
      } else {
        empty.textContent = "还没有日志";
      }
      block.hidden = false;
    }
  }
  const clearBtn = el("clearLogFilterBtn");
  if (clearBtn) clearBtn.hidden = !(items.length === 0 && active && !logLoadFailed);
  const note = el("logLoadedNote");
  if (note) {
    const suffix = logIncludeLegacy && logLastStats.legacy > 0
      ? "（含升级导入的历史记录 " + logLastStats.legacy + " 条）"
      : "";
    note.textContent = "已加载 " + all.length + " 条" + suffix;
  }
  const earlierBtn = el("logEarlierBtn");
  if (earlierBtn){
    earlierBtn.hidden = !(logHasEarlier || logEarlierLegacyOnly);
    earlierBtn.disabled = logEarlierLegacyOnly;
    earlierBtn.textContent = logEarlierLegacyOnly ? "更早记录已归档，无法继续加载" : "加载更早";
  }
  logFollowBtn();
  const warnBtn = el("warnPlusBtn");
  if (warnBtn){ warnBtn.textContent = warnPlus ? "显示全部" : "仅警告及以上"; warnBtn.setAttribute("aria-pressed", warnPlus ? "true" : "false"); }
}
function applyLogIncremental(nextUnits, atBottom, prevT){
  const plan = computeLogAppend(lastRenderedUnits, nextUnits);
  if (plan.mode === "full") return false;
  const box = el("recordsTimeline");
  if (!box) return false;
  for (let i = 0; i < plan.drop && box.firstElementChild; i += 1) box.removeChild(box.firstElementChild);
  for (let i = plan.from; i < nextUnits.length; i += 1){
    box.insertAdjacentHTML("beforeend", logUnitHtml(nextUnits[i], null));
  }
  lastRenderedUnits = copyLogUnits(nextUnits);
  logScrollGuardUntil = logNow() + 200;
  box.scrollTop = logScrollAfterAppend(box, atBottom, prevT);
  return true;
}
function renderLogStream(){
  const box = el("recordsTimeline");
  if (!box) return;
  const all = logStreamItems();
  const items = all.filter(logLevelPass).filter(function(r){ return typeof logResultPass === "function" ? logResultPass(r) : true; });
  const units = buildLogUnits(items);
  const start = timelineWindowStart(units.length, timelineRenderFrom);
  const visible = units.slice(start);
  let atBottom = (box.scrollHeight - box.scrollTop - box.clientHeight) < 40;
  if (logFollowPaused) atBottom = false;
  if (timelineRenderFrom === null && !logFollowPaused) {
    atBottom = true;               // 首次渲染强制吸附最新
    logPinUntil = logNow() + 2500; // 期间忽略滚动事件，等自适应行稳定后再判定
  }
  const prevT = box.scrollTop;
  let html = "";
  if (logHasEarlier || logEarlierLegacyOnly){
    html += '<button class="btn btn-sm log-earlier-inline" id="logEarlierBtn" onclick="loadEarlierLogs()"' +
      (logEarlierLegacyOnly ? ' disabled' : '') + '>' +
      (logEarlierLegacyOnly ? '更早记录已归档，无法继续加载' : '加载更早') + '</button>';
  }
  let prevLine = null;
  let openGroup = "";
  const groupCount = {};
  const grouped = (typeof logGroupByTask !== "undefined") && !!logGroupByTask;
  if (grouped){
    // 分组视图：先按类别再按时间，保证同类聚在一起（默认仍是时间顺序）
    visible.sort(function(a,b){
      if (a.type !== "line" || b.type !== "line") return 0;
      const sa = String(a.rec.y || "SYSTEM"), sb = String(b.rec.y || "SYSTEM");
      if (sa !== sb) return sa < sb ? -1 : 1;
      return (a.rec._ts || 0) - (b.rec._ts || 0);
    });
  }
  for (const u of visible){
    if (u.type === "line"){
      const src = String(u.rec.y || "SYSTEM");
      groupCount[src] = (groupCount[src] || 0) + 1;
      if (grouped && src !== openGroup){
        if (openGroup) html += "</details>";
        const label = (typeof TYPE_LABELS === "object" && TYPE_LABELS[src]) ? TYPE_LABELS[src] : src;
        const esc = (typeof escapeHtml === "function") ? escapeHtml : function(x){ return String(x); };
        html += '<details class="ls-group" data-src="' + esc(src, true) + '" open><summary>' + esc(label) + ' 任务组</summary>';
        openGroup = src;
      }
    }
    html += logUnitHtml(u, prevLine);
    if (u.type === "line") prevLine = { lv: String(u.rec.l || "INFO").toUpperCase(), src: String(u.rec.y || "SYSTEM") };
  }
  if (openGroup) html += "</details>";
  box.innerHTML = html;
  if (typeof applyLogCompact === "function"){
    applyLogCompact(box);
    // 首屏可能还在隐藏容器里（字体/宽度没算出来），多补几次
    [0, 120, 500, 1200, 2000].forEach(function(ms){
      setTimeout(function(){
        try { applyLogCompact(box); } catch (e) {}
        // 自适应行改变高度后重新贴底，避免「首次渲染没到底」
        if (atBottom && (!logFollowPaused || logNow() < logPinUntil)) box.scrollTop = box.scrollHeight;
      }, ms);
    });
  }
  lastRenderedUnits = copyLogUnits(visible);
  logScrollGuardUntil = logNow() + 200;
  box.scrollTop = logScrollAfterAppend(box, atBottom, prevT);
  updateLogChrome(all, items, atBottom);
  // 首次/整段渲染后，等自适应行稳定再贴一次底（避免被后续高度变化顶离最新）
  setTimeout(function(){
    if (!logFollowPaused || logNow() < logPinUntil){
      box.scrollTop = box.scrollHeight;
      logFollowPaused = false;
      pendingNewCount = 0;
      if (typeof logFollowBtn === "function") logFollowBtn();
    }
  }, 650);
}
/* 自适应行：短消息压成单行（时间 · 级别 · 消息），放不下才用两行式。
 * 判定用 canvas 量文本宽度，比按字数猜准；每行一次测量，2000 行也在毫秒级。 */
function applyLogCompact(box){
  if (!box || typeof box.querySelectorAll !== "function") return;
  // 容器还没布局（隐藏页签/宽度为 0）时不要下判断，等下一帧重试
  if (!box.clientWidth || box.clientWidth < 40) return;
  const rows = box.querySelectorAll(".ls-line");
  if (!rows.length) return;
  const first = rows[0];
  const msg0 = first.querySelector(".ls-area-msg");
  if (!msg0) return;
  let ctx = null;
  let cs = null;
  try {
    cs = getComputedStyle(msg0);
    const canvas = applyLogCompact._c || (applyLogCompact._c = document.createElement("canvas"));
    ctx = canvas.getContext ? canvas.getContext("2d") : null;
  } catch (e) { ctx = null; }
  if (!ctx || !cs || !cs.fontFamily) return;
  ctx.font = cs.fontWeight + " " + cs.fontSize + " " + cs.fontFamily;
  const pad = 16;
  const timeW = first.querySelector(".ls-time") ? first.querySelector(".ls-time").getBoundingClientRect().width : 0;
  const levelW = first.querySelector(".ls-area-level") ? first.querySelector(".ls-area-level").getBoundingClientRect().width : 0;
  const avail = Math.max(120, box.clientWidth - pad - timeW - levelW - 24);
  for (const row of rows){
    const msg = row.querySelector(".ls-area-msg");
    if (!msg) continue;
    const text = msg.textContent || "";
    const w = ctx.measureText(text).width;
    if (!(w > 0)) continue;
    const fits = w <= avail;
    row.classList.toggle("ls-compact", fits);
  }
}
/* J3：重传记录（只读列表；默认进行中/失败/被中断，已完成折叠；不提供重试入口） */
const RETRANSFER_STATE_LABEL = {
  begin: "进行中", deleting: "进行中", uploading: "进行中", uploaded: "进行中",
  committed: "进行中", committed_pending: "进行中",
  failed: "失败", aborted: "被中断", done: "已完成",
};
function retransferRowHtml(e){
  const state = String(e.state || "");
  const label = RETRANSFER_STATE_LABEL[state] || state || "未知";
  const cls = state === "failed" ? "is-failed" : (state === "aborted" ? "is-aborted" : (state === "done" ? "" : "is-open"));
  const name = String(e.local_name || e.file || e.id || "");
  const at = e.finished_at || e.updated_at || e.created_at;
  const when = at ? new Date(Number(at)).toLocaleString() : "";
  const reason = String(e.reason || e.last_error || "");
  return '<div class="retransfer-row">' +
    '<span class="retransfer-name" title="' + escapeHtml(name, true) + '">' + escapeHtml(name) + '</span>' +
    '<span class="retransfer-state ' + cls + '">' + escapeHtml(label) + '</span>' +
    '<span class="retransfer-meta">' + escapeHtml([when, reason].filter(Boolean).join(" · ")) + '</span>' +
    '</div>';
}
async function loadRetransfer(){
  const list = el("retransferList");
  const doneList = el("retransferDoneList");
  const empty = el("retransferEmpty");
  const summary = el("retransferSummary");
  const doneWrap = el("retransferDoneWrap");
  if (!list) return;
  let r = null;
  try { r = await call("retransfer_journal"); } catch (e) { r = null; }
  const entries = (r && r.success && r.data && Array.isArray(r.data.entries)) ? r.data.entries : [];
  const ACTIVE_STATES = new Set(["begin","deleting","uploading","uploaded","committed","committed_pending","failed","aborted"]);
  const active = entries.filter((e) => ACTIVE_STATES.has(String(e.state || "")));
  const done = entries.filter((e) => !ACTIVE_STATES.has(String(e.state || "")));
  list.innerHTML = active.map(retransferRowHtml).join("");
  if (doneList) doneList.innerHTML = done.map(retransferRowHtml).join("");
  if (empty) empty.hidden = entries.length > 0;
  if (summary){
    const open = active.filter((e) => RETRANSFER_STATE_LABEL[String(e.state || "")] === "进行中").length;
    const failed = active.filter((e) => String(e.state || "") === "failed").length;
    summary.textContent = "进行中 " + open + " · 失败 " + failed + " · 已完成 " + done.length;
  }
  if (doneWrap){
    doneWrap.hidden = done.length === 0;
    const n = el("retransferDoneCount");
    if (n) n.textContent = String(done.length);
  }
}
/* J2：新旧状态表对比卡（只做观测与切换/回退；切换后由新表判定） */
async function loadProjectionCompare(){
  const r = await call("strm_state_compare");
  const d = (r && r.success && r.data) ? r.data : null;
  const set = (id, v) => { const e = el(id); if (e) e.textContent = String(v); };
  if (!d){
    set("projectionSummary", "对比失败");
    set("projectionHint", (r && r.message) || "请稍后重试");
    return;
  }
  set("projectionSummary", d.switched ? "已切换到新状态表" : "仍在用老状态表");
  set("projectionChecked", d.checked || 0);
  set("projectionDiff", d.diff_count || 0);
  set("projectionDays", d.zero_diff_days || 0);
  set("projectionLast", d.last_compared_at ? new Date(d.last_compared_at).toLocaleString() : "—");
  const sw = el("projectionSwitchBtn"), rb = el("projectionRollbackBtn"), hint = el("projectionHint");
  if (rb) rb.hidden = !d.switched;
  if (sw){
    sw.hidden = !!d.switched;
    sw.disabled = !d.ready_to_switch;
    sw.textContent = d.ready_to_switch ? "切换到新状态表" : "还不能切换";
  }
  if (hint){
    hint.textContent = d.switched
      ? "当前以新状态表判定；出现异常可点「回退到老状态表」。"
      : (d.ready_to_switch
        ? "满足判据：最近 24 小时比对过、样本 ≥100 条，且连续 7 天零差异。"
        : (d.compared_recently
          ? "连续零差异 " + (d.zero_diff_days || 0) + " 天，满 7 天且样本 ≥100 条可切换。"
          : "最近 24 小时还没比对过；系统每 12 小时会自动比对一次。"));
  }
}
async function switchProjection(){
  const r = await call("strm_state_switch", "POST", {});
  showToast(r && r.message ? r.message : "已切换", !!(r && r.success));
  await loadProjectionCompare();
}
async function rollbackProjection(){
  if (!await confirmAction({ title: "回退到老状态表", desc: "回退只影响数据核对方式，不改动任何文件；回退后如再切换需重新观察零差异天数。", okText: "回退" })) return;
  const r = await call("strm_state_rollback", "POST", {});
  showToast(r && r.message ? r.message : "已回退", !!(r && r.success));
  await loadProjectionCompare();
}
function reloadLogStream(){
  logLoaded = [];
  logIncludeLegacy = false;
  logLastStats = { raw: 0, shown: 0, legacy: 0 };
  timelineRenderFrom = null;
  logHasEarlier = false;
  logEarlierLegacyOnly = false;
  logFollowPaused = false;
  pendingNewCount = 0;
  pollLog();
}
/* 级别快捷按钮：一个点按切换，同步「更多」里的下拉 */
function setLogLevel(level, fromSelect){
  const v = String(level || "ALL");
  warnPlus = v === "WARN+";
  const sel = el("logLevelSel");
  if (sel && sel.value !== v) sel.value = v;
  document.querySelectorAll("#tab-records .log-quick-btn").forEach(function(b){
    b.classList.toggle("is-on", b.dataset.logLevel === v);
    b.setAttribute("aria-pressed", b.dataset.logLevel === v ? "true" : "false");
  });
  if (fromSelect) renderLogStream(); else renderLogStream();
}
/* 概览条点击：切到「只看问题」（警告+错误） */
function showLogFilterFailed(){
  setLogResult("failed");
}
function showLogProblems(){
  if (warnPlus) setLogLevel("ALL"); else setLogLevel("WARN+");
}
function toggleWarnPlus(){
  warnPlus = !warnPlus;
  const sel = el("logLevelSel");
  if (sel) sel.value = warnPlus ? "WARN+" : "ALL";
  renderLogStream();
}
function clearLogFilters(){
  warnPlus = false;
  const lv = el("logLevelSel");
  if (lv) lv.value = "ALL";
  const src = el("logSourceSel");
  if (src) src.value = "";
  const range = el("logRangeSel");
  if (range) range.value = "all";
  reloadLogStream();
}
function logRangeSince(){
  const v = el("logRangeSel") ? el("logRangeSel").value : "all";
  if (v === "all") return "";
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  if (v === "3d") d.setDate(d.getDate() - 2);
  return d.toISOString();
}
function scrollLogToBottom(){
  const box = el("recordsTimeline");
  logFollowPaused = false;
  if (box){
    logScrollGuardUntil = logNow() + 200;
    box.scrollTop = box.scrollHeight;
  }
  pendingNewCount = 0;
  const btn = el("logNewBtn");
  if (btn) btn.hidden = true;
}
function countFreshLogs(items, sinceTs, sinceId){
  return (items || []).filter(x => (x._ts || 0) > sinceTs ||
    ((x._ts || 0) === sinceTs && String(x.id || "") > String(sinceId || ""))).length;
}

async function pollLog(){
  if (el("tab-records") && el("tab-records").hidden) return;
  const box = el("recordsTimeline");
  let atBottom = !box || (box.scrollHeight - box.scrollTop - box.clientHeight) < 40;
  if (logFollowPaused) atBottom = false;
  const prevT = box ? box.scrollTop : 0;
  const oldMaxTs = lastSeenLogTs;
  const oldMaxId = lastSeenLogId;
  const startedAt = Date.now();
  let q = "records?scope=log&limit=2000";
  const src = el("logSourceSel") ? el("logSourceSel").value : "";
  if (src) q += "&source=" + encodeURIComponent(src);
  const since = logRangeSince();
  if (since) q += "&since=" + encodeURIComponent(since);
  const r = await call(q);
  const elapsedMs = Date.now() - startedAt;
  const net = (r && r.__net) || { status: 0, url: q };
  const err = el("logError");
  const retry = el("logRetryBtn");
  const sk0 = el("logSkeleton");
  const gotItems = (r && r.success && r.data && Array.isArray(r.data.items)) ? r.data.items.length : 0;
  if (!(r && r.success)){
    // 明确区分：请求失败 ≠ 真没日志
    logLoadFailed = true;
    if (sk0) sk0.hidden = true;
    const reason = (r && r.message) || (net.status ? ("HTTP " + net.status) : "未知错误");
    if (err){ err.hidden = false; err.textContent = "日志加载失败：" + reason + "（" + (net.url || q) + "）"; }
    if (retry) retry.hidden = false;
    const block = el("logEmptyBlock");
    const emptyBox = el("timelineEmpty");
    if (emptyBox) emptyBox.textContent = "日志加载失败，原因见上方提示，可点「重试」";
    if (block) block.hidden = false;
    const clearBtn = el("clearLogFilterBtn");
    if (clearBtn) clearBtn.hidden = true;
    return;
  }
  logLoadFailed = false;
  if (err) err.hidden = true;
  if (retry) retry.hidden = true;
  const rawAll = logItemsFromResponse(r);
  const legacyCount = rawAll.filter(x => isLegacyRecord(x)).length;
  // 正常情况只用运行日志；如果这一批「全是升级导入的历史记录」，不再显示成 0 条，而是兜底显示并标注。
  if (!logIncludeLegacy && rawAll.length > 0 && legacyCount === rawAll.length) {
    logIncludeLegacy = true;
  }
  const all = logIncludeLegacy ? rawAll : rawAll.filter(x => !isLegacyRecord(x));
  logLastStats = { raw: rawAll.length, shown: all.length, legacy: legacyCount };
  const freshCount = countFreshLogs(
    all.filter(logLevelPass),
    oldMaxTs, oldMaxId
  );
  for (const rec of all){
    if ((rec._ts || 0) > lastSeenLogTs || ((rec._ts || 0) === lastSeenLogTs && String(rec.id || "") > lastSeenLogId)){
      lastSeenLogTs = rec._ts || 0;
      lastSeenLogId = String(rec.id || "");
    }
  }
  const storeLimit = timelineRenderFrom == null ? LOG_STORE_LIMIT : LOG_LOOKBACK_LIMIT;
  logLoaded = mergeLogItems(logLoaded, all.slice(-storeLimit), storeLimit);
  logHasEarlier = all.length >= 2000;
  if (!atBottom && oldMaxTs > 0 && freshCount) pendingNewCount += freshCount;
  const levelSel = el("logLevelSel") ? el("logLevelSel").value : "ALL";
  const canIncremental = !warnPlus && levelSel === "ALL" && timelineRenderFrom == null;
  if (canIncremental){
    const items = logStreamItems().filter(logLevelPass);
    const units = buildLogUnits(items);
    const visible = units.slice(timelineWindowStart(units.length, null));
    const applied = visible.length <= TIMELINE_RENDER_LIMIT && applyLogIncremental(visible, atBottom, prevT);
    if (applied){
      updateLogChrome(logStreamItems(), items, atBottom);
    } else {
      renderLogStream();
    }
  } else {
    renderLogStream();
  }
  if (box){
    logScrollGuardUntil = logNow() + 200;
    box.scrollTop = logScrollAfterAppend(box, atBottom, prevT);
  }
  if (atBottom) scrollLogToBottom();
}
/* 热更后自动清理备份：只删备份与遗留文件，不碰数据。 */
function renderCleanupSwitch(cfg){
  const cb = el("cleanupAfterHotfix");
  if (!cb) return;
  cb.checked = !cfg || cfg.cleanup_after_hotfix !== false;
}
async function toggleCleanupAfterHotfix(cb){
  const on = !!(cb && cb.checked);
  const r = await call("save_config", "POST", { cleanup_after_hotfix: on });
  if (!r.success){
    await showNotice("原因：" + (r.message || "服务器没有返回具体原因"), "保存失败");
    if (cb) cb.checked = !on;
    return;
  }
  if (typeof cfgSnapshot === "object" && cfgSnapshot) cfgSnapshot.cleanup_after_hotfix = on;
  renderCleanupSwitch(cfgSnapshot);
}

async function clearLogs(){
  // 一次确认即可（不再打口令），但影响面要写清：有多少条、不可恢复。
  let logCount = 0;
  try {
    const c = await call("records_count");
    logCount = Number(c && c.success && c.data && c.data.log) || 0;
  } catch (e) { logCount = 0; }
  const ok = await confirmAction({
    title: "清空运行日志" + (logCount ? " · " + logCount + " 条" : ""),
    desc: "将清空运行日志" + (logCount ? "（当前 " + logCount + " 条）" : "") +
      "，当日签到记录会保留，不会重复签到。\n" +
      "不可恢复：清空后这些日志找不回来（应用里没有撤销按钮）。",
    okText: "清空",
  });
  if (!ok) return;
  const btn = el("clearLogsBtn");
  const err = el("logError");
  if (btn) btn.disabled = true;
  try {
    const r = await call("records_clear", "POST", { scope: "log" });
    if (!(r && r.success)){
      if (err){ err.hidden = false; err.textContent = "清空失败：" + ((r && r.message) || "未知错误"); }
      return;
    }
    logLoaded = [];
    logFollowPaused = false;
    pendingNewCount = 0;
    timelineRenderFrom = null;
    await pollLog();
    showToast("已清空日志", true);
  } catch (e){
    if (err){ err.hidden = false; err.textContent = "清空失败：" + (e && e.message ? e.message : "网络错误"); }
  } finally {
    if (btn) btn.disabled = false;
  }
}
function fmtDupSize(n){
  const v = Number(n) || 0;
  if (v >= 1024 * 1024 * 1024) return fmtSize(v);
  if (v >= 1024 * 1024) return fmtSize(v);
  if (v >= 1024) return (v / 1024).toFixed(1) + " KB";
  return v + " B";
}
// 查重页统一时间口径：今天只显示时分；今年更早显示「MM-DD HH:MM」；跨年带年份
function fmtDupWhen(ms){
  const n = Number(ms) || 0;
  if (!n) return "—";
  const d = new Date(n);
  if (isNaN(d.getTime())) return "—";
  const now = new Date();
  const pad = (v) => String(v).padStart(2, "0");
  const hm = pad(d.getHours()) + ":" + pad(d.getMinutes());
  const md = pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  if (d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()) return hm;
  if (d.getFullYear() === now.getFullYear()) return md + " " + hm;
  return d.getFullYear() + "-" + md + " " + hm;
}
function fmtDupTime(ms){
  return fmtDupWhen(ms);
}
let dupCurrentReport = null;
let dupActionBusy = false;
let dupLoadId = 0;
const dupRowResults = new Map();
let dupDialogGroup = null;
let dupDialogExit = null;
const dupCloudPolls = new Map();
const DUP_CLOUD_INTERVAL = 1000, DUP_CLOUD_ATTEMPTS = 6, DUP_CLOUD_TIMEOUT = 6000;

function dupCardNode(groupKey){
  return Array.from(el("dupGroups")?.querySelectorAll(".dup-card[data-group]") || []).find(node=>node.dataset.group === groupKey);
}
function cancelDupDialogExit(){
  const exit = dupDialogExit;
  dupDialogExit = null;
  exit?.cancel();
}
function closeDupGroupDialog(restoreFocus = true){
  const key = dupDialogGroup, overlay = el("dupDetailDialog");
  if (key === null){
    if (!restoreFocus && dupDialogExit){
      cancelDupDialogExit();
      if (overlay){ overlay.hidden = true; overlay.inert = false; }
    }
    return;
  }
  dupDialogGroup = null;
  const hide = () => {
    if (overlay){ overlay.hidden = true; overlay.inert = false; }
    if (restoreFocus && dupTabVisible()) (dupCardNode(key) || el("dupScanBtn"))?.focus({preventScroll:true});
  };
  if (!restoreFocus || !overlay || overlay.hidden || typeof overlay.animate !== "function" || matchMedia("(prefers-reduced-motion: reduce)").matches){
    hide();
    return;
  }
  overlay.inert = true;
  const exit = overlay.animate([{opacity:1},{opacity:0}],{duration:120,easing:"ease-out",fill:"forwards"});
  dupDialogExit = exit;
  const finish = () => {
    if (dupDialogExit !== exit) return;
    dupDialogExit = null;
    hide();
    exit.cancel();
  };
  exit.finished.then(finish,finish);
}
// ── 全局批量处理：先预览所有组，再由用户勾选 ──
var dupGlobalPlans = [], dupGlobalSel = new Map();
var dupGlobalScope = null, dupGlobalReverseOn = false, dupGlobalBusy = false, dupGlobalLimit = 50, dupGlobalFilter = "all", dupGlobalOpen = null;
function dupGlobalPlanFor(group) {
  var rec = dupBatchRecommend(group);
  var files = (group && group.files) || [];
  var keepPath = rec.keep ? rec.keep.file.path : "";
  var byPath = {};
  rec.scored.forEach(function (r) { byPath[r.file.path] = r; });
  var dels = [], reasons = {};
  files.forEach(function (f) {
    if (f.path === keepPath) return;
    dels.push(f.path);
    reasons[f.path] = dupBatchReason(rec.keep, byPath[f.path] || { file: f, res: 0, size: 0, depth: 0 });
  });
  var resEq = files.every(function (f) { return dupBatchResScore(dupBatchVariant(f)) === dupBatchResScore(dupBatchVariant(files[0])); });
  var sizes = files.map(function (f) { return Number(f.size) || 0; });
  var maxS = Math.max.apply(null, sizes), minS = Math.min.apply(null, sizes);
  var sizeEq = maxS === 0 ? true : (maxS - minS) / maxS < 0.02;
  var hasDupSuffix = files.some(function (f) { return /-[0-9]+\.strm$/i.test(String(f.path)); });
  var manual = resEq && sizeEq && !hasDupSuffix;
  var cloud = 0;
  dels.forEach(function (p) {
    var hit = files.filter(function (x) { return x.path === p; })[0];
    if (hit && hit.hasCoords) cloud += 1;
  });
  return { group: group, keep: keepPath, dels: dels, reasons: reasons, manual: manual, delCount: dels.length, cloudCount: cloud };
}
function dupGlobalSummaryCalc(plans, sel, scope) {
  var out = { groups: 0, files: 0, del: 0, cloud: 0 };
  (plans || []).forEach(function (p) {
    if (!sel || sel.get(p.group.groupKey) !== true) return;
    out.groups += 1;
    out.files += p.group.files.length;
    out.del += p.delCount;
    if (scope === "cloud") out.cloud += p.cloudCount;
  });
  return out;
}
function dupGlobalSyncButton() {
  var btn = el("dupGlobalBtn");
  if (!btn) return;
  btn.disabled = dupRenderableGroups(dupCurrentReport).length === 0;
}
async function openDupGlobalDialog() {
  var groups = dupRenderableGroups(dupCurrentReport);
  if (!groups.length) return;
  dupGlobalScope = null;
  dupGlobalSel = new Map();
  dupGlobalPlans = groups.map(function (g) { return dupGlobalPlanFor(g); });
  dupGlobalPlans.forEach(function (p) { dupGlobalSel.set(p.group.groupKey, !p.manual); });
  var cfg = null;
  try { cfg = await call("get_config"); } catch (e) { cfg = null; }
  dupGlobalReverseOn = !!(cfg && cfg.success && cfg.data && cfg.data.strm_reverse_delete === true);
  var cloudInput = document.querySelector('#dupGlobalDialog input[name="dupGlobalScope"][value="cloud"]');
  if (cloudInput) { cloudInput.disabled = !dupGlobalReverseOn; cloudInput.checked = false; }
  var localInput = document.querySelector('#dupGlobalDialog input[name="dupGlobalScope"][value="local"]');
  if (localInput) localInput.checked = false;
  var note = el("dupGlobalCloudNote");
  if (note) note.hidden = dupGlobalReverseOn;
  if (el("dupGlobalPhrase")) el("dupGlobalPhrase").value = "";
  dupGlobalRender();
  var dlg = el("dupGlobalDialog");
  if (dlg) dlg.hidden = false;
  bindDupGlobalDialog();
  el("dupGlobalCancel")?.focus();
}
function closeDupGlobalDialog() {
  var dlg = el("dupGlobalDialog");
  if (dlg) dlg.hidden = true;
  dupGlobalScope = null;
}
function dupGlobalMatchesFilter(p, filter) {
  if (filter === "manual") return p.manual === true;
  if (filter === "clear") return p.manual !== true;
  return true;
}
function dupGlobalRender() {
  var rows = el("dupGlobalRows");
  if (!rows) return;
  var budget = 0;
  var html = [];
  dupGlobalPlans.forEach(function (p) {
    var key = p.group.groupKey;
    var sel = dupGlobalSel.get(key) === true;
    var over = sel && (budget + p.delCount) > dupGlobalLimit;
    if (sel && !over) budget += p.delCount;
    if (!dupGlobalMatchesFilter(p, dupGlobalFilter)) return;
    var name = dupMediaName(p.group.files);
    var keepFile = p.group.files.filter(function (x){  return x.path === p.keep; })[0] || {};
    var keepTag = dupBatchVariant(keepFile);
    var keepName = String(p.keep || "").split("/").pop();
    var tags = [];
    p.group.files.forEach(function (f){  var t = dupBatchVariant(f); if (t && tags.indexOf(t) < 0) tags.push(t); });
    var tagText = tags.slice(0, 2).join(" + ") + (tags.length > 2 ? " +…" : "");
    var cloud = dupGlobalScope === "cloud" ? p.cloudCount : 0;
    var open = dupGlobalOpen === key;
    var detail = "";
    if (open) {
      detail = p.group.files.map(function (ff) {
        var isKeep = ff.path === p.keep;
        var tag = dupBatchVariant(ff);
        return '<div class="dup-member dup-file-row" style="padding-left:18px;flex-wrap:wrap">' +
          '<span class="dup-path" title="' + escAttr(ff.path) + '">' + (isKeep ? "✓ " : "✕ ") + esc(ff.path) + '</span>' +
          '<span class="muted dup-file-size">' + esc(fmtDupSize(ff.size)) + (tag ? " · " + esc(tag) : "") + '</span>' +
          '<span class="muted" style="font-size:12px">' + esc(isKeep ? "保留" : (p.reasons[ff.path] || "建议删除")) + '</span>' +
          (isKeep ? "" : '<button class="btn btn-sm" type="button" data-keep-path="' + escAttr(ff.path) + '" onclick="event.stopPropagation();dupGlobalSetKeep(this.dataset.keepPath)">设为保留</button>') +
          '</div>';
      }).join("");
    }
    html.push('<div class="dup-card dup-global-card' + (sel ? " is-sel" : "") + (open ? " is-open" : "") + '" data-dup-global-key="' + escAttr(key) + '" onclick="dupGlobalExpand(this.dataset.dupGlobalKey)">' +
      '<div class="dup-global-head" onclick="event.stopPropagation()">' +
      '<input type="checkbox"' + (sel ? " checked" : "") + ' onchange="dupGlobalToggle(this)" aria-label="选择该组">' +
      '<span class="dup-card-name" title="' + escAttr(name) + '">' + esc(name) + '</span>' +
      '</div>' +
      '<span class="dup-card-note">' + p.group.files.length + " 个文件 · 建议删 " + p.delCount + '</span>' +
      (tagText ? '<span class="dup-card-note" title="' + escAttr(tagText) + '">' + esc(tagText) + '</span>' : "") +
      '<span class="dup-card-note" title="' + escAttr(String(p.keep || "")) + '">保留：' + esc(keepName) + (keepTag ? "（" + esc(keepTag) + "）" : "") + '</span>' +
      '<div class="dup-global-badges">' +
      '<span style="color:' + (p.manual ? "var(--warn-text)" : "var(--ok-text)") + '">' + (p.manual ? "需人工判断" : "建议明确") + '</span>' +
      (cloud ? '<span class="muted">网盘 ' + cloud + '</span>' : "") +
      (over ? '<span class="err">超出上限</span>' : "") +
      '</div>' +
      (open ? '<div class="dup-dialog-list" style="max-height:40vh">' + detail + '</div>' : "") +
      '</div>');
  });
  rows.innerHTML = html.join("") || '<p class="empty-state">没有匹配的组（当前筛选条件）</p>';
  dupGlobalUpdateSummary();
  dupGlobalUpdateFilterButtons();
}
function dupGlobalExpand(key) {
  dupGlobalOpen = dupGlobalOpen === key ? null : key;
  dupGlobalRender();
}

function dupGlobalSetKeep(path) {
  var plan = dupGlobalPlans.filter(function (p) { return p.group.files.some(function (f) { return f.path === path; }); })[0];
  if (!plan) return;
  var keepFile = plan.group.files.filter(function (f) { return f.path === path; })[0];
  plan.keep = path;
  plan.dels = plan.group.files.filter(function (f) { return f.path !== path; }).map(function (f) { return f.path; });
  plan.delCount = plan.dels.length;
  var byPath = {};
  plan.group.files.forEach(function (f) { byPath[f.path] = f; });
  plan.reasons = {};
  plan.dels.forEach(function (dp) { plan.reasons[dp] = "已手动改为保留 " + String(path).split("/").pop(); });
  plan.manual = false;
  dupGlobalOpen = plan.group.groupKey;
  dupGlobalRender();
  dupGlobalValidate();
}
function dupGlobalSetFilter(f) {
  dupGlobalFilter = f;
  dupGlobalRender();
}
function dupGlobalUpdateFilterButtons() {
  var map = { all: "dupGlobalFilterAll", manual: "dupGlobalFilterManual", clear: "dupGlobalFilterClear" };
  Object.keys(map).forEach(function (k) {
    var btn = el(map[k]);
    if (btn) btn.classList.toggle("primary", dupGlobalFilter === k);
  });
}
function dupGlobalUpdateDanger() {
  var box = el("dupGlobalDanger");
  if (!box) return;
  if (dupGlobalScope !== "cloud") { box.hidden = true; box.textContent = ""; return; }
  var t = dupGlobalSummaryCalc(dupGlobalPlans, dupGlobalSel, "cloud");
  box.textContent = t.cloud > 0 ? ("注意：本次还会删除 " + t.cloud + " 个网盘文件（进 115 回收站）") : "";
  box.hidden = t.cloud === 0;
}

function dupGlobalUpdateSummary() {
  var sum = el("dupGlobalSummary");
  if (!sum) return;
  var t = dupGlobalSummaryCalc(dupGlobalPlans, dupGlobalSel, dupGlobalScope);
  var scopeText = dupGlobalScope === "local" ? "仅删本地" : (dupGlobalScope === "cloud" ? "本地 + 网盘" : "未选择范围");
  dupGlobalUpdateDanger();
  sum.textContent = "共 " + dupGlobalPlans.length + " 组 / 涉及 " + t.files + " 个文件 / 建议删除 " + t.del + " 个（其中网盘 " + t.cloud + " 个会一并删）；已选 " + t.groups + " 组，将删 " + t.del + " 条（范围：" + scopeText + "；单次上限 " + dupGlobalLimit + " 条）";
}
function dupGlobalToggle(input) {
  var row = input.closest("[data-dup-global-key]");
  if (row) dupGlobalSel.set(row.dataset.dupGlobalKey, !!input.checked);
  dupGlobalRender();
  dupGlobalValidate();
}
function dupGlobalSelectAll(v) {
  dupGlobalPlans.forEach(function (p) { dupGlobalSel.set(p.group.groupKey, !!v); });
  dupGlobalRender();
  dupGlobalValidate();
}
function dupGlobalSelectClear() {
  dupGlobalPlans.forEach(function (p) { dupGlobalSel.set(p.group.groupKey, !p.manual); });
  dupGlobalRender();
  dupGlobalValidate();
}
function dupGlobalTrimToLimit() {
  var budget = 0;
  dupGlobalPlans.forEach(function (p) {
    var key = p.group.groupKey;
    if (dupGlobalSel.get(key) !== true) return;
    if (budget + p.delCount > dupGlobalLimit) { dupGlobalSel.set(key, false); return; }
    budget += p.delCount;
  });
  dupGlobalRender();
  dupGlobalValidate();
}
function dupGlobalScopeChanged() {
  var picked = document.querySelector('#dupGlobalDialog input[name="dupGlobalScope"]:checked');
  dupGlobalScope = picked ? picked.value : null;
  dupGlobalUpdateSummary();
  dupGlobalValidate();
}
function dupGlobalSelectedItems() {
  var out = [];
  dupGlobalPlans.forEach(function (p) {
    if (dupGlobalSel.get(p.group.groupKey) !== true) return;
    p.dels.forEach(function (pp) { out.push({ path: pp, groupKey: p.group.groupKey }); });
  });
  return out;
}
function dupGlobalValidate() {
  var ok = el("dupGlobalOk"), hint = el("dupGlobalHint"), trim = el("dupGlobalTrimBtn");
  if (!ok || !hint) return;
  var items = dupGlobalSelectedItems();
  var phrase = String((el("dupGlobalPhrase") && el("dupGlobalPhrase").value) || "").trim();
  var msg = "";
  if (!items.length) msg = "没有勾选任何要删除的文件";
  else if (items.length > dupGlobalLimit) msg = "本次选中 " + items.length + " 条，超过单次上限（" + dupGlobalLimit + " 条），请减少勾选后再执行";
  else if (!dupGlobalScope) msg = "请先选择删除范围";
  else if (phrase !== "确认删除") msg = "请输入「确认删除」";
  if (trim) trim.hidden = items.length <= dupGlobalLimit;
  hint.textContent = msg;
  hint.hidden = !msg;
  ok.disabled = !!msg;
}
async function dupGlobalExecute() {
  if (dupGlobalBusy) return;
  var items = dupGlobalSelectedItems();
  if (!items.length || !dupGlobalScope) return;
  var ok = el("dupGlobalOk");
  if (ok) ok.disabled = true;
  dupGlobalBusy = true;
  try {
    var r = await call("dup_execute", "POST", { scope: dupGlobalScope, items: items });
    if (!r || !r.success) {
      if (el("dupGlobalHint")) { el("dupGlobalHint").textContent = "批量处理失败：" + friendlyError(r, "请稍后重试"); el("dupGlobalHint").hidden = false; }
      return;
    }
    var sum = (r.data && r.data.summary) || {};
    var results = Array.isArray(r.data && r.data.results) ? r.data.results : [];
    var failed = results.filter(function (x) { return !x.ok; });
    var donePaths = {};
    results.forEach(function (x) { if (x.ok) donePaths[x.path] = true; });
    if (dupCurrentReport && Array.isArray(dupCurrentReport.groups)) {
      dupCurrentReport.groups = dupCurrentReport.groups.map(function (g) {
        var remain = g.files.filter(function (ff) { return !donePaths[ff.path]; });
        if (remain.length >= 2) return Object.assign({}, g, { files: remain });
        return null;
      }).filter(Boolean);
      renderDupReport(dupCurrentReport);
    }
    var lines = ["成功 " + ((sum.localDeleted || 0) + (sum.cloudQueued || 0)) + " 条（本地 " + (sum.localDeleted || 0) + " / 网盘 " + (sum.cloudQueued || 0) + "）", "失败 " + failed.length + " 条"];
    failed.slice(0, 5).forEach(function (x) { lines.push("· " + dupBatchCodeText(x.code) + "：" + x.path); });
    if (el("dupGlobalRows")) el("dupGlobalRows").innerHTML = '<p class="muted" style="padding:var(--sp-2) 0">' + esc(lines.join("\n")) + "</p>";
    showToast("批量处理完成：成功 " + ((sum.localDeleted || 0) + (sum.cloudQueued || 0)) + " / 失败 " + failed.length, failed.length === 0);
    dupGlobalPlans = []; dupGlobalSel = new Map();
    dupGlobalSyncButton();
  } finally {
    dupGlobalBusy = false;
    if (ok) ok.disabled = false;
  }
}
function bindDupGlobalDialog() {
  var dlg = el("dupGlobalDialog"), cancel = el("dupGlobalCancel"), ok = el("dupGlobalOk");
  if (!dlg || dlg.dataset.bound === "1") return;
  dlg.dataset.bound = "1";
  cancel.addEventListener("click", function () { closeDupGlobalDialog(); });
  ok.addEventListener("click", function () { dupGlobalExecute(); });
  dlg.addEventListener("keydown", function (ev) { if (ev.key === "Escape") { ev.preventDefault(); closeDupGlobalDialog(); } });
  // 焦点陷阱：Tab / Shift+Tab 在弹层内循环，避免跑到背后的页面
  dlg.addEventListener("keydown", function (ev) {
    if (ev.key !== "Tab") return;
    var items = dlg.querySelectorAll("button:not([disabled]):not([hidden]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex='-1'])");
    if (!items.length) return;
    var first = items[0], last = items[items.length - 1];
    if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
  });
}
// ── 批量整理（第 2 批）：保留最优 → 预览 → 显式范围 → 口令确认 → 执行 ──
var DUP_BATCH_STRATEGIES = [
  ["resolution", "按清晰度优先（保留最高）"],
  ["size", "按文件体积最大"],
  ["pathDepth", "按路径更浅 / 更规整"],
  ["mtime", "按加入时间最早"],
];
var dupBatchGroup = null, dupBatchStrategy = "resolution", dupBatchSelection = new Map();
var dupBatchScope = null, dupBatchReverseOn = false, dupBatchLimit = 50, dupBatchBusy = false;
function dupBatchVariant(file) {
  var v = String((file && file.variant) || "");
  if (v) return v;
  var base = String((file && file.path) || "").split("/").pop().replace(/\.strm$/i, "");
  var m = /(2160p|1080p|720p|480p|4k|8k)/i.exec(base);
  var ext = (/\.([a-z0-9]{1,5})$/i.exec(base) || [])[1] || "";
  return [m ? m[1].toLowerCase() : "", ext.toLowerCase()].filter(Boolean).join("/");
}
function dupBatchResScore(v) {
  var m = /(8k|4k|2160p|1080p|720p|480p)/i.exec(String(v || ""));
  var map = { "8k": 6, "4k": 5, "2160p": 4, "1080p": 3, "720p": 2, "480p": 1 };
  return m ? (map[m[1].toLowerCase()] || 0) : 0;
}
function dupBatchDepth(p) { return String(p || "").split("/").filter(Boolean).length; }
function dupBatchRecommend(group) {
  var files = (group && group.files) || [];
  var scored = files.map(function (f) {
    return { file: f, res: dupBatchResScore(dupBatchVariant(f)), size: Number(f.size) || 0, depth: dupBatchDepth(f.path), mtime: Number(f.mtime) || 0 };
  });
  var best;
  if (dupBatchStrategy === "size") best = scored.slice().sort(function (a, b) { return (b.size - a.size) || (b.res - a.res); })[0];
  else if (dupBatchStrategy === "pathDepth") best = scored.slice().sort(function (a, b) { return (a.depth - b.depth) || (b.res - a.res); })[0];
  else if (dupBatchStrategy === "mtime") best = scored.slice().sort(function (a, b) { return a.mtime - b.mtime; })[0];
  else best = scored.slice().sort(function (a, b) { return (b.res - a.res) || (b.size - a.size) || (a.depth - b.depth); })[0];
  return { keep: best, scored: scored };
}
function dupBatchReason(best, row) {
  var parts = [];
  if (row.res !== best.res) parts.push(dupBatchVariant(row.file) + (row.res < best.res ? " 清晰度更低" : " 清晰度更高"));
  else if (row.size < best.size) parts.push("体积更小");
  else if (row.depth > best.depth) parts.push("路径层级更深");
  else parts.push("不是最优先的版本");
  if (String(row.file.path).indexOf(".") >= 0 && /-[0-9]+\.strm$/i.test(String(row.file.path))) parts.push("疑似重复下载");
  return parts.join("；");
}
function dupBatchSelectedPaths() {
  var out = [];
  dupBatchSelection.forEach(function (del, p) { if (del) out.push(p); });
  return out;
}
function dupBatchRender(rec) {
  var rows = el("dupBatchRows"), metric = el("dupBatchMetric");
  if (!rows) return;
  var keepPath = rec && rec.keep ? rec.keep.file.path : "";
  var scoredByPath = {};
  (rec ? rec.scored : []).forEach(function (r) { scoredByPath[r.file.path] = r; });
  rows.innerHTML = dupBatchGroup.files.map(function (f) {
    var del = dupBatchSelection.get(f.path) === true;
    var isKeep = f.path === keepPath;
    var reason = isKeep ? "推荐保留" : dupBatchReason(rec.keep, scoredByPath[f.path] || { file: f, res: 0, size: 0, depth: 0 });
    return '<label class="dup-member dup-file-row">' +
      '<input type="checkbox" data-dup-batch-path="' + escAttr(f.path) + '"' + (del ? " checked" : "") + ' onchange="dupBatchToggle(this)">' +
      '<span class="dup-path" title="' + escAttr(f.path) + '">' + esc(f.path) + '</span>' +
      '<span class="muted dup-file-size">' + esc(fmtDupSize(f.size)) + '</span>' +
      '<span class="muted">' + esc(dupBatchVariant(f) || "—") + '</span>' +
      '<span class="muted" style="font-size:12px">' + esc(reason) + '</span>' +
      '</label>';
  }).join("");
  dupBatchUpdateMetric();
}
function dupBatchUpdateMetric() {
  var metric = el("dupBatchMetric");
  if (!metric) return;
  var paths = dupBatchSelectedPaths();
  var cloud = 0;
  if (dupBatchScope === "cloud") {
    (dupBatchGroup ? dupBatchGroup.files : []).forEach(function (f) { if (paths.indexOf(f.path) >= 0 && f.hasCoords) cloud += 1; });
  }
  var scopeText = dupBatchScope === "local" ? "仅删本地" : (dupBatchScope === "cloud" ? "本地 + 网盘" : "未选择范围");
  metric.textContent = "将删除本地 " + paths.length + " 个；其中网盘也会被删 " + cloud + " 个（范围：" + scopeText + "；单次上限 " + dupBatchLimit + " 条）";
}
function dupBatchToggle(input) {
  dupBatchSelection.set(input.dataset.dupBatchPath, !!input.checked);
  dupBatchUpdateMetric();
  dupBatchValidate();
}
function dupBatchRecompute() {
  if (!dupBatchGroup) return;
  if (el("dupBatchStrategy")) dupBatchStrategy = el("dupBatchStrategy").value || "resolution";
  dupBatchSelection = new Map();
  var rec = dupBatchRecommend(dupBatchGroup);
  dupBatchGroup.files.forEach(function (f) { dupBatchSelection.set(f.path, f.path !== rec.keep.file.path); });
  dupBatchRender(rec);
  dupBatchValidate();
}
function dupBatchScopeChanged() {
  var picked = document.querySelector('#dupBatchDialog input[name="dupBatchScope"]:checked');
  dupBatchScope = picked ? picked.value : null;
  dupBatchUpdateMetric();
  dupBatchValidate();
}
function dupBatchValidate() {
  var ok = el("dupBatchOk"), hint = el("dupBatchHint");
  if (!ok || !hint) return;
  var paths = dupBatchSelectedPaths();
  var phrase = String((el("dupBatchPhrase") && el("dupBatchPhrase").value) || "").trim();
  var msg = "";
  if (!paths.length) msg = "没有勾选要删除的文件";
  else if (!dupBatchScope) msg = "请先选择删除范围";
  else if (paths.length > dupBatchLimit) msg = "本次超出单次上限（" + dupBatchLimit + " 条），请分批操作";
  else if (phrase !== "确认删除") msg = "请输入「确认删除」";
  hint.textContent = msg;
  hint.hidden = !msg;
  ok.disabled = !!msg;
}
async function openDupBatchDialog() {
  var group = dupRenderableGroups(dupCurrentReport).find(function (g) { return g.groupKey === dupDialogGroup; });
  if (!group) return;
  dupBatchGroup = group;
  bindDupBatchDialog();
  dupBatchStrategy = "resolution";
  dupBatchScope = null;
  var cfg = null;
  try { cfg = await call("get_config"); } catch (e) { cfg = null; }
  dupBatchReverseOn = !!(cfg && cfg.success && cfg.data && cfg.data.strm_reverse_delete === true);
  var sel = el("dupBatchStrategy");
  if (sel) {
    sel.innerHTML = DUP_BATCH_STRATEGIES.map(function (it) { return '<option value="' + it[0] + '">' + esc(it[1]) + '</option>'; }).join("");
    sel.value = dupBatchStrategy;
  }
  var cloudInput = document.querySelector('#dupBatchDialog input[name="dupBatchScope"][value="cloud"]');
  if (cloudInput) { cloudInput.disabled = !dupBatchReverseOn; cloudInput.checked = false; }
  var localInput = document.querySelector('#dupBatchDialog input[name="dupBatchScope"][value="local"]');
  if (localInput) localInput.checked = false;
  var note = el("dupBatchCloudNote");
  if (note) note.hidden = dupBatchReverseOn;
  if (el("dupBatchPhrase")) el("dupBatchPhrase").value = "";
  dupBatchRecompute();
  var dlg = el("dupBatchDialog");
  if (dlg) dlg.hidden = false;
  el("dupBatchCancel")?.focus();
}
function closeDupBatchDialog() {
  var dlg = el("dupBatchDialog");
  if (dlg) dlg.hidden = true;
  dupBatchGroup = null; dupBatchScope = null; dupBatchSelection = new Map();
}
async function dupBatchExecute() {
  if (!dupBatchGroup || dupBatchBusy) return;
  var paths = dupBatchSelectedPaths();
  if (!paths.length || !dupBatchScope) return;
  dupBatchBusy = true;
  var btn = el("dupBatchOk");
  if (btn) btn.disabled = true;
  try {
    var items = paths.map(function (p) { return { path: p, groupKey: dupBatchGroup.groupKey }; });
    var r = await call("dup_execute", "POST", { scope: dupBatchScope, items: items });
    hideErrorBar("dupBatch");
    if (!r || !r.success) {
      if (el("dupBatchHint")) { el("dupBatchHint").textContent = "批量删除失败：" + friendlyError(r, "请稍后重试"); el("dupBatchHint").hidden = false; }
      return;
    }
    var sum = (r.data && r.data.summary) || {};
    var failed = Array.isArray(r.data && r.data.results) ? r.data.results.filter(function (x) { return !x.ok; }) : [];
    var lines = ["成功 " + ((sum.localDeleted || 0) + (sum.cloudQueued || 0)) + " 条（本地 " + (sum.localDeleted || 0) + " / 网盘 " + (sum.cloudQueued || 0) + "）", "失败 " + failed.length + " 条"];
    failed.slice(0, 5).forEach(function (x) { lines.push("· " + dupBatchCodeText(x.code) + "：" + x.path); });
    if (el("dupBatchRows")) el("dupBatchRows").innerHTML = '<p class="muted" style="padding:var(--sp-2) 0">' + esc(lines.join("\n")) + '</p>';
    showToast("批量删除完成：成功 " + ((sum.localDeleted || 0) + (sum.cloudQueued || 0)) + " / 失败 " + failed.length, failed.length === 0);
    dupCurrentReport = null;
    await loadDupPage();
  } finally {
    dupBatchBusy = false;
    if (btn) btn.disabled = false;
  }
}
function dupBatchCodeText(code) {
  var map = { invalid_path: "路径不合法", busy: "有任务在运行", blocked_history: "有历史删除记录", not_tracked: "不在查重目录", rejected: "被拦截", duplicate_item: "同一路径重复提交", not_regular_file: "不是普通文件", group_changed: "分组已变化，请重新扫描", file_changed: "文件状态已变化，请重新扫描", ledger_changed: "记录条目变化，请重新扫描" };
  return map[String(code || "")] || "失败";
}
function bindDupBatchDialog() {
  var dlg = el("dupBatchDialog"), cancel = el("dupBatchCancel"), ok = el("dupBatchOk");
  if (!dlg || dlg.dataset.bound === "1") return;
  dlg.dataset.bound = "1";
  cancel.addEventListener("click", function () { closeDupBatchDialog(); });
  ok.addEventListener("click", function () { dupBatchExecute(); });
  dlg.addEventListener("keydown", function (ev) { if (ev.key === "Escape") { ev.preventDefault(); closeDupBatchDialog(); } });
}
function bindDupGroupDialog(){
  const overlay = el("dupDetailDialog"), close = el("dupDetailClose");
  if (!overlay || !close || overlay.dataset.bound === "1") return;
  overlay.dataset.bound = "1";
  close.addEventListener("click", ()=>closeDupGroupDialog());
  let backdropPress = null;
  overlay.addEventListener("pointerdown", ev=>{ backdropPress = ev.target === overlay; });
  overlay.addEventListener("pointerup", ev=>{ if (backdropPress !== null) backdropPress = backdropPress && ev.target === overlay; });
  overlay.addEventListener("pointercancel", ()=>{ backdropPress = null; });
  overlay.addEventListener("click", ev=>{
    const outside = ev.target === overlay && backdropPress !== false;
    backdropPress = null;
    if (outside && !overlay.inert) closeDupGroupDialog();
  });
  overlay.addEventListener("keydown", ev=>{
    if (overlay.hidden || overlay.inert) return;
    if (ev.key === "Escape"){ ev.preventDefault(); closeDupGroupDialog(); return; }
    if (ev.key !== "Tab") return;
    const buttons = overlay.querySelectorAll("button:not([disabled]):not([hidden])");
    if (!buttons.length) return;
    const first=buttons[0], last=buttons[buttons.length-1];
    if (ev.shiftKey && document.activeElement === first){ ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last){ ev.preventDefault(); first.focus(); }
  });
}
function openDupGroupDialog(groupKey){
  if (!dupTabVisible() || !dupRenderableGroups(dupCurrentReport).some(g=>g.groupKey === groupKey)) return;
  const overlay = el("dupDetailDialog");
  if (!overlay) return;
  cancelDupDialogExit();
  overlay.inert = false;
  dupDialogGroup = groupKey;
  bindDupGroupDialog();
  renderDupGroupDialog();
  overlay.hidden = false;
  el("dupDetailClose")?.focus();
}
function dupLocallyDeleted(row){ return row?.ok === true || row?.localDeleted === true; }
function dupDeletedRows(group){
  return [...dupRowResults.values()].filter(row => dupLocallyDeleted(row) && row.groupKey === group.groupKey && !group.files.some(f=>f.path === row.file.path));
}
function dupGroupMetric(group){
  return `${group.files.length} 个文件`;
}
function renderDupGroupDialog(){
  if (dupDialogGroup === null) return;
  const group = dupRenderableGroups(dupCurrentReport).find(g=>g.groupKey === dupDialogGroup);
  if (!group){ closeDupGroupDialog(); return; }
  const title=el("dupDetailTitle"), metric=el("dupDetailMetric"), rows=el("dupDetailRows");
  if (!title || !metric || !rows) return;
  title.textContent=dupMediaName(group.files);
  metric.textContent=dupGroupMetric(group);
  const active=typeof document !== "undefined" ? document.activeElement : null;
  const focusedPath=active && rows.contains(active) ? active.dataset.path : "";
  rows.innerHTML=group.files.map(file=>{
    const result=dupRowResults.get(file.path);
    return dupRenderFile(group.groupKey,file,dupLocallyDeleted(result) ? undefined : result);
  }).join("") + dupDeletedRows(group).map(row=>dupRenderFile(group.groupKey,row.file,row)).join("");
  if (focusedPath) {
    (Array.from(rows.querySelectorAll("button[data-path]")).find(b=>b.dataset.path === focusedPath) || el("dupDetailClose"))?.focus({preventScroll:true});
  }
}
function dupTabVisible(){
  const tab = el("tab-dup");
  return !!tab && tab.isConnected && !tab.hidden;
}
function setDupCloudResult(path, cloud, reason){
  const row = dupRowResults.get(path);
  if (!row?.ok || row.cloud !== "pending") return;
  row.cloud = cloud;
  row.reason = reason;
  if (!dupTabVisible()) return;
  const text = dupCloudFeedback(cloud,reason);
  for (const container of [el("tab-dup"),el("dupDetailDialog")]) {
    for (const span of container?.querySelectorAll("[data-cloud-path]") || []) {
      if (span.dataset.cloudPath === path) span.textContent = "已删除" + (text ? " · " + text : "");
    }
  }
}
function finishDupCloudPoll(path, state, cloud = "unknown", reason){
  if (dupCloudPolls.get(path) !== state) return;
  dupCloudPolls.delete(path);
  clearInterval(state.interval);
  clearTimeout(state.deadline);
  state.controller?.abort();
  setDupCloudResult(path,cloud,reason);
}
function stopDupCloudPolls(){
  for (const [path,state] of dupCloudPolls) finishDupCloudPoll(path,state);
}
function startDupCloudPoll(path){
  if (dupRowResults.get(path)?.cloud !== "pending" || dupCloudPolls.has(path)) return;
  if (!dupTabVisible()){ setDupCloudResult(path,"unknown"); return; }
  const state = {attempts:0,controller:null,stopAt:Date.now()+DUP_CLOUD_TIMEOUT};
  dupCloudPolls.set(path,state);
  async function tick(){
    if (dupCloudPolls.get(path) !== state) return;
    if (!dupTabVisible() || Date.now() >= state.stopAt){ finishDupCloudPoll(path,state); return; }
    if (state.controller) return;
    if (state.attempts >= DUP_CLOUD_ATTEMPTS){ finishDupCloudPoll(path,state); return; }
    state.attempts++;
    state.controller = new AbortController();
    try {
      const r = await call("dup_cloud_status","POST",{paths:[path]},state.controller.signal);
      if (dupCloudPolls.get(path) !== state) return;
      if (!dupTabVisible() || Date.now() >= state.stopAt){ finishDupCloudPoll(path,state); return; }
      const item = r?.success && Array.isArray(r.data?.items) ? r.data.items.find(x=>x.path === path) : null;
      if (["done","failed","unknown"].includes(item?.cloud)) finishDupCloudPoll(path,state,item.cloud,item.reason);
    } catch { /* 临时网络错误在总时限内继续查询 */ }
    finally { state.controller = null; }
  }
  state.interval = setInterval(tick,DUP_CLOUD_INTERVAL);
  state.deadline = setTimeout(()=>finishDupCloudPoll(path,state),DUP_CLOUD_TIMEOUT);
  void tick();
}

async function readDupReverseDelete(){
  const r = await call("get_config");
  const state = r?.success ? r.data?.strm_reverse_delete : null;
  return typeof state === "boolean" ? state : null;
}
function dupDeleteCopy(enabled, hasCoords){
  if (enabled === false) return "仅删除本地 1 个，网盘文件保留。";
  if (!hasCoords) return "仅删除本地 1 个；未记录网盘位置，网盘文件不动。";
  if (enabled === true) return "删除本地 1 个，网盘对应文件也会删除（可从 115 回收站找回）。";
  return "无法确认网盘是否保留，可能一并删除。";
}
function dupCloudFeedback(cloud, reason){
  if (cloud === "pending") return "网盘处理中…";
  if (cloud === "done") return reason || "网盘已删除";
  if (cloud === "failed") return "本地已删除，网盘仍在" + (reason ? "：" + reason : "");
  if (cloud === "unknown") return "网盘状态未知，请稍后刷新本页查看";
  if (cloud === "skipped") return reason?.includes("未确认") ? reason : "未记录网盘位置，网盘文件不动";
  return "";
}
function dupMediaName(files){
  const basename = f => String(f?.path || "").split(/[\\/]/).pop().replace(/\.strm$/i, "");
  const first = basename(files[0]) || "重复文件";
  return files.some(f => basename(f) !== first) ? `${first} 等 ${files.length} 个` : first;
}
function dupFeedbackHtml(result){
  if (!result) return '';
  if (!result.ok) return '<span class="dup-row-status err" role="status">' + (result.localDeleted ? '部分失败：' : '失败：') + esc(result.reason || "文件未删除") + '</span>';
  const cloud = dupCloudFeedback(result.cloud,result.reason);
  return '<div class="dup-row-status muted" role="status" data-cloud-path="' + escAttr(result.file.path) + '">已删除' + (cloud ? ' · ' + esc(cloud) : '') + '</div>';
}
function dupRenderFile(groupKey, file, result){
  const attrs = ' data-path="' + escAttr(file.path) + '" data-group="' + escAttr(groupKey) + '"';
  const button = '<button class="btn btn-sm btn-danger" type="button"' + attrs +
    ' onclick="withBusy(this,()=>runDupSingleDelete(this.dataset.path,this.dataset.group))">' + (result && !result.ok ? '重试' : '删除') + '</button>';
  const when = fmtDupTime(file.mtime);
  return '<div class="dup-member dup-file-row' + (dupLocallyDeleted(result) ? ' dup-row-moved' : '') + '">' +
    '<span class="dup-path" title="' + escAttr(file.path) + '">' + esc(file.path) + '</span>' +
    '<span class="muted dup-file-size">' + esc(fmtDupSize(file.size)) + '</span>' +
    '<span class="muted" title="' + escAttr(when) + '">' + esc(when) + '</span>' +
    '<div class="dup-file-actions"><small class="dup-coords" title="网盘文件位置是否已记录 ' + (file.hasCoords ? '✓' : '—') + '"><span>网盘状态</span> ' + (file.hasCoords ? '✓' : '—') + '</small>' +
     (dupLocallyDeleted(result) ? '' : button) + '</div>' + dupFeedbackHtml(result) + '</div>';
}
function dupRenderableGroups(report){
  return report?.schemaVersion === 2 && Array.isArray(report.groups)
    ? report.groups.filter(g => g && typeof g.groupKey === "string" && Array.isArray(g.files) && g.files.length >= 2) : [];
}
function renderDupOrphanLedger(orphan){
  const box = el("dupOrphanLedger"), note = el("dupOrphanLedgerNote"), list = el("dupOrphanLedgerSamples");
  if (!box || !note || !list) return;
  const count = orphan?.count;
  box.hidden = !Number.isSafeInteger(count) || count <= 0;
  if (box.hidden){ box.open = false; note.textContent = ""; list.innerHTML = ""; return; }
  note.textContent = `另有 ${count} 条记录对应的文件已不存在（可能已删除），不参与查重`;
  const samples = Array.isArray(orphan.samples) ? orphan.samples.filter(p=>typeof p === "string").slice(0,3) : [];
  list.innerHTML = samples.map(p=>'<li title="' + escAttr(p) + '">' + esc(p) + '</li>').join("");
}

/** 一键移除「文件已不存在」的失效记录：只删本地已消失的 .strm 账本条目，不动网盘 */
async function dismissDupOrphans() {
  const btn = el("dupOrphanPruneBtn"), out = el("dupOrphanPruneResult");
  if (btn && btn.disabled) return;
  const ok = await confirmAction({
    title: "删除失效记录",
    desc: "将删除「本地播放文件已不存在」的失效记录（不影响云端文件）。\n" +
      "可恢复：重新同步后，仍存在的文件会重新生成记录。\n" +
      "不会动：云端文件、排除清单、上传记录。",
    okText: "删除",
  });
  if (!ok) return;
  if (btn) { btn.disabled = true; btn.textContent = "正在清理…"; }
  try {
    const r = await call("dup_orphan_prune", "POST", { });
    if (!r || !r.success) {
      showErrorBar("dup", "清理失败：" + friendlyError(r, "请稍后重试"), "dupOrphan");
      return;
    }
    hideErrorBar("dup");
    const n = Number(r.data && r.data.removed) || 0;
    if (out) out.textContent = n > 0 ? "已移除 " + n + " 条" : "没有失效记录了";
    showToast(n > 0 ? "已移除 " + n + " 条失效记录" : "没有失效记录了", true);
    if (n > 0) {
      dupCurrentReport = null;   // 下次进入重新取报告
      const box = el("dupOrphanLedger");
      if (box) { box.hidden = true; box.open = false; }
      const list = el("dupOrphanLedgerSamples"); if (list) list.innerHTML = "";
    }
  } catch (e) {
    showErrorBar("dup", "清理失败：" + ((e && e.message) || "网络错误"), "dupOrphan");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "移除失效记录"; }
  }
}
/* ---- 排除清单（查重删除留下的"禁止重建"记录）：折叠区懒加载 + 单条移除 ---- */
let dupSuppressItems = [];
let dupSuppressTotal = 0;   // 排除清单总条数（清空弹窗显示影响面）
let dupSuppressLoaded = false;
function dupSuppressStateText(cloudDelete){
  const s = String(cloudDelete || "");
  if (s === "pending") return "网盘已排队";
  if (s === "staged") return "网盘未处理";
  if (s === "skipped") return "网盘未动";
  return "";
}
function dupSuppressShortPath(p){
  const s = String(p || "");
  return s.length <= 44 ? s : s.slice(0, 22) + "…" + s.slice(-21);
}
function renderDupSuppress(data){
  const box = el("dupSuppress"), note = el("dupSuppressNote");
  if (!box || !note) return;
  const items = Array.isArray(data && data.items) ? data.items : [];
  const total = Number.isFinite(Number(data && data.total)) ? Number(data.total) : items.length;
  dupSuppressItems = items;
  dupSuppressTotal = total;
  box.hidden = false;
  note.textContent = total > 0 ? "排除清单（" + total + " 条）" : "排除清单";
  const btn = el("dupSuppressClearBtn");
  if (btn) btn.disabled = items.length === 0;
  renderDupSuppressList();

}
function renderDupSuppressList(){
  const list = el("dupSuppressList"), count = el("dupSuppressCount");
  if (!list) return;
  const q = String((el("dupSuppressSearch") && el("dupSuppressSearch").value) || "").trim().toLowerCase();
  const all = Array.isArray(dupSuppressItems) ? dupSuppressItems : [];
  const shown = q ? all.filter((it) => String((it && it.path) || "").toLowerCase().indexOf(q) >= 0) : all;
  if (count) count.textContent = q ? ("匹配 " + shown.length + " / " + all.length + " 条") : "";
  if (!all.length){
    list.innerHTML = '<li class="muted" style="padding:var(--sp-1) 0">暂无排除记录</li>';
    return;
  }
  if (!shown.length){
    list.innerHTML = '<li class="muted" style="padding:var(--sp-1) 0">没有符合条件的记录</li>';
    return;
  }
  list.innerHTML = shown.map((it) => {
    const p = String((it && it.path) || "");
    const when = it && it.at ? fmtDupTime(Date.parse(it.at)) : "—";
    const state = dupSuppressStateText(it && it.cloudDelete);
    return '<li class="dup-member dup-file-row" data-suppress-path="' + escAttr(p) + '">' +
      '<span class="dup-path" title="' + escAttr(p) + '">' + esc(dupSuppressShortPath(p)) + '</span>' +
      '<span class="muted">' + esc(when) + '</span>' +
      '<span class="muted">' + esc(state) + '</span>' +
      '<div class="dup-file-actions"><button class="btn btn-sm btn-danger" type="button" data-path="' + escAttr(p) + '" onclick="removeDupSuppressEntry(this.dataset.path,this)">删除</button></div>' +
      '</li>';
  }).join("");
}
async function onDupSuppressToggle(node){
  if (!node || !node.open || dupSuppressLoaded) return;
  dupSuppressLoaded = true;
  const note = el("dupSuppressNote");
  if (note) note.textContent = "排除清单（加载中…）";
  try {
    const r = await call("dup_suppress");
    if (!r || !r.success) throw new Error(friendlyError(r, "读取排除清单失败"));
    dupSuppressItems = Array.isArray(r.data && r.data.items) ? r.data.items : [];
    renderDupSuppress({ total: r.data && r.data.total, items: dupSuppressItems });
  } catch (e){
    dupSuppressLoaded = false;
    if (note) note.textContent = "排除清单";
    const list = el("dupSuppressList");
    if (list) list.innerHTML = '<li class="err" style="padding:var(--sp-1) 0">读取失败：' + esc((e && e.message) || "网络错误") + '（收起后再展开可重试）</li>';
  }
}
async function clearDupSuppress(){
  if (!Array.isArray(dupSuppressItems) || dupSuppressItems.length === 0) return;
  const total = Number(dupSuppressTotal) || dupSuppressItems.length;
  const ok = await openPhraseDialog({
    title: "清空排除清单" + (total ? " · " + total + " 条" : ""),
    desc: "将清空排除清单" + (total ? "（当前 " + total + " 条）" : "") + "。\n" +
      "不会删除网盘文件，也不会还原任何已删内容。\n" +
      "不可恢复：清空后这些记录找不回来；相关文件可能在下次查重时重新出现并被提示删除。\n" +
      "请输入「清空」确认。",
    phrase: "清空",
    okText: "清空",
  });
  if (!ok) return;
  const r = await call("dup_suppress_clear", "POST", {});
  if (!r || !r.success){ showErrorBar("dup", "清空失败：" + friendlyError(r, "请稍后重试"), "dupSuppressClear"); return; }
  hideErrorBar("dup");
  dupSuppressItems = [];
  dupSuppressTotal = 0;
  const search = el("dupSuppressSearch"); if (search) search.value = "";
  renderDupSuppress({ total: 0, items: [] });
  showToast("已清空 " + ((r.data && r.data.cleared) || 0) + " 条排除记录", true);
}

async function removeDupSuppressEntry(path, btn){
  if (!path) return;
  const ok = await openPhraseDialog({
    title: "移除排除记录",
    desc: "移除后这条记录不再阻止重建：该文件可能在下次同步时被重新生成，下次查重会再次出现。\n不会删除网盘文件，也不会还原任何已删内容。\n操作不可撤销。",
    okText: "移除",
  });
  if (!ok) return;
  if (btn && btn.disabled) return;
  if (btn) btn.disabled = true;
  try {
    const r = await call("dup_suppress_remove", "POST", { path });
    if (!r || !r.success){
      showErrorBar("dup", "移除失败：" + friendlyError(r, "请稍后重试"), "dupSuppress");
      return;
    }
    hideErrorBar("dup");
    dupSuppressItems = dupSuppressItems.filter(it => String((it && it.path) || "") !== path);
    renderDupSuppress({ total: dupSuppressItems.length, items: dupSuppressItems });
    showToast("已移除 1 条排除记录", true);
  } catch (e){
    showErrorBar("dup", "移除失败：" + ((e && e.message) || "网络错误"), "dupSuppress");
  } finally {
    if (btn) btn.disabled = false;
  }
}
function renderDupReport(report){
  const box = el("dupGroups"), recent = el("dupRecent");
  if (!box) return;
  const valid = report?.schemaVersion === 2 && Array.isArray(report.groups);
  renderDupOrphanLedger(valid ? report.orphanLedger : null);
  if (!valid){
    dupCurrentReport = null;
    box.innerHTML = '<p class="empty-state">还没有查重结果。点「开始扫描」查找重复的 STRM。</p>';
    closeDupGroupDialog();
    dupGlobalSyncButton();
    return;
  }
  dupCurrentReport = report;
  box.innerHTML = dupRenderableGroups(report).map(g => {
    const name=dupMediaName(g.files), removed=dupDeletedRows(g).length;
    return '<button class="dup-card" type="button" tabindex="0" aria-haspopup="dialog" data-group="' + escAttr(g.groupKey) +
      '" onclick="openDupGroupDialog(this.dataset.group)"><span class="dup-card-name" title="' + escAttr(name) + '">' + esc(name) + '</span>' +
      '<span class="dup-card-note" title="' + escAttr(g.note || "") + '">' + esc(g.note || "") + '</span>' +
      '<span class="dup-metric">' + esc(dupGroupMetric(g)) + (removed ? '<small class="dup-deleted-count">已删 ' + removed + '</small>' : '') + '</span></button>';
  }).join("") || '<p class="empty-state">没有发现重复的 STRM（共检查 ' + (Number(report.scannedFiles) || 0) + ' 个）</p>';
  if (recent) recent.innerHTML = [...dupRowResults.values()].filter(dupLocallyDeleted)
    .map(row => dupRenderFile(row.groupKey,row.file,row)).join("");
  renderDupGroupDialog();
  dupGlobalSyncButton();
}
function dupRemoveFile(report, groupKey, path){
  return { ...report, groups: report.groups.flatMap(g => {
    if (g.groupKey !== groupKey) return [g];
    const files = g.files.filter(f => f.path !== path);
    return files.length <= 1 ? [] : [{ ...g,files,totalBytes:files.reduce((sum,f)=>sum+(Number(f.size) || 0),0) }];
  }) };
}
async function dupFadeGroup(node){
  if (!node || typeof node.animate !== "function" || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const css = getComputedStyle(node);
  const duration = parseFloat(css.getPropertyValue("--dur-fast")) || 160;
  const effect = node.animate([{opacity:1},{opacity:0}],{duration,easing:"ease-out",fill:"forwards"});
  await effect.finished.catch(() => {});
}
async function loadDupPage(){
  if (dupActionBusy) return;
  // B1：有缓存也照样请求一次 dup_report，覆盖别处（后台扫描/其他端）变化过的报告；
  // 请求失败时保留旧报告，避免闪烁/空态。
  const id = ++dupLoadId;
  try {
    const r = await call("dup_report");
    if (id === dupLoadId) {
      if (r?.success) renderDupReport(r.data);
      else if (dupCurrentReport) renderDupReport(dupCurrentReport);
      else renderDupReport(null);
    }
  } catch {
    if (id === dupLoadId) {
      if (dupCurrentReport) renderDupReport(dupCurrentReport);
      else renderDupReport(null);
    }
  }
}
async function runDupScan(afterRestore = false){
  if (dupActionBusy && !afterRestore) return;
  const id = ++dupLoadId;
  const box = el("dupGroups");
  if (!dupCurrentReport && box) box.innerHTML = '<div class="skeleton skeleton-line"></div>'.repeat(6);
  hideErrorBar("dup");
  try {
    const r = await call("dup_scan", "POST", {force:true});
    if (id !== dupLoadId) return;
    if (!r?.success || r.data?.schemaVersion !== 2){
      if (!dupCurrentReport) renderDupReport(null);
      showErrorBar("dup", "扫描失败：" + (r?.success ? "数据格式已更新，请刷新页面后重试" : friendlyError(r)), "dup");
      return;
    }
    renderDupReport(r.data);
  } catch(e) {
    if (id !== dupLoadId) return;
    if (!dupCurrentReport) renderDupReport(null);
    showErrorBar("dup", "扫描失败："+(e?.message || "网络错误"), "dup");
  }
}
/* ---- 查重处理队列：活跃项实时轮询；历史项状态一律以意图台账为准 ---- */
const DUP_QUEUE_INTERVAL = 2000;
let dupQueueTimer = null, dupQueueBusy = false, dupQueueLast = null, dupQueueError = "";
function dupQueueStateText(state, reason){
  const detail = String(reason || "");
  if (state === "queued") return "排队中";
  if (state === "deleting_local") return "正在删除本地";
  if (state === "waiting_cloud") return "等待网盘删除…";
  if (state === "done_both") return detail ? "完成（本地+网盘已删）· " + detail : "完成（本地+网盘已删）";
  if (state === "done_local") return detail ? "完成（仅删本地）· " + detail : "完成（仅删本地）";
  if (state === "failed") return detail ? "失败：" + detail : "失败";
  return detail ? "状态未知（" + detail + "）" : "状态未知";
}
function dupQueueShouldPoll(data){
  return !!data && data.active === true && dupTabVisible() &&
    !(typeof document !== "undefined" && document.hidden === true);
}
function stopDupQueuePoll(){
  if (dupQueueTimer){ clearInterval(dupQueueTimer); dupQueueTimer = null; }
}
function startDupQueuePoll(){
  if (dupQueueTimer) return;
  dupQueueTimer = setInterval(() => {
    if (!dupQueueShouldPoll(dupQueueLast)){ stopDupQueuePoll(); return; }
    void loadDupQueue();
  }, DUP_QUEUE_INTERVAL);
}
function dupQueueRow(it, done){
  const state = it && it.state ? it.state : "unknown";
  const cls = "dup-queue-row" + (done ? (it.ok === false || state === "failed" ? " is-failed" : " is-done") : "");
  const text = (it && it.text) || dupQueueStateText(state, it && it.reason);
  const when = it && it.at ? fmtDupWhen(Date.parse(it.at)) : "";
  return '<div class="' + cls + '"><span class="dup-queue-dot"></span><span class="dup-queue-state">' + esc(text) + '</span>' +
    '<span class="dup-path" title="' + escAttr((it && it.path) || "") + '">' + esc((it && it.path) || "") + '</span>' +
    '<span class="muted">' + esc(when) + '</span></div>';
}
function renderDupQueue(data){
  const box = el("dupAuditBox"), activeBox = el("dupQueueActive"), list = el("dupAuditList"),
    meta = el("dupQueueMeta"), note = el("dupQueueNote");
  if (!box) return;
  if (data) dupQueueLast = data;
  const view = dupQueueLast;
  box.hidden = false;
  if (activeBox){
    const items = view && Array.isArray(view.items) ? view.items : [];
    activeBox.innerHTML = items.length ? items.map(it => dupQueueRow(it, false)).join("")
      : '<p class="empty-state">当前没有正在处理的文件。</p>';
  }
  if (list){
    const rows = view && Array.isArray(view.history) ? view.history : [];
    list.innerHTML = rows.length ? rows.map(it => dupQueueRow(it, true)).join("")
      : '<p class="empty-state">还没有已完成记录</p>';
  }
  if (meta) meta.textContent = !view ? "刷新失败" : (view.active ? "处理中 · 每 2 秒自动刷新" : "已完成 · 已停止自动刷新");
  if (note){
    note.hidden = !dupQueueError;
    note.textContent = dupQueueError ? "列表刷新失败：" + dupQueueError + "（列表保留上次状态，不会误报完成）" : "";
  }
}
async function loadDupQueue(){
  if (dupQueueBusy) return;
  dupQueueBusy = true;
  try {
    const r = await call("dup_queue");
    if (!r?.success){ dupQueueError = friendlyError(r); renderDupQueue(null); return; }
    dupQueueError = "";
    renderDupQueue(r.data || {});
    if (dupQueueShouldPoll(dupQueueLast)) startDupQueuePoll(); else stopDupQueuePoll();
  } catch(e) {
    dupQueueError = e?.message || "网络错误";
    renderDupQueue(null);   // 保留上次列表与状态，绝不改成完成
  } finally {
    dupQueueBusy = false;
  }
}
/* 兼容旧调用点：原「操作日志」入口已并入处理队列（loadDupAudit 不再读审计快照）。 */
async function loadDupAudit(){ return loadDupQueue(); }
async function runDupSingleDelete(path, groupKey){
  if (dupActionBusy || el("dupScanBtn")?.getAttribute("aria-busy") === "true") return;
  const report = dupCurrentReport;
  const file = dupRenderableGroups(report).find(g=>g.groupKey === groupKey)?.files.find(f=>f.path === path);
  if (!file) return;
  dupActionBusy = true;
  ++dupLoadId;
  let submitted = false;
  try {
    const detail = el("dupDetailDialog"), fromDialog = dupDialogGroup === groupKey;
    const enabled = await readDupReverseDelete();
    if (fromDialog && dupDialogGroup !== groupKey) return;
    if (fromDialog && detail) detail.inert = true;
    let confirmed;
    try {
      confirmed = await openPhraseDialog({
        title:"删除 1 个 STRM", desc:dupDeleteCopy(enabled,file.hasCoords) + "\n" + path + "（" + fmtDupSize(file.size) + "）\n本地文件将直接删除，不可还原。", okText:"删除",
      });
    } finally {
      if (fromDialog && detail) detail.inert = false;
      if (fromDialog && dupDialogGroup === groupKey) {
        (Array.from(el("dupDetailRows")?.querySelectorAll("button[data-path]") || []).find(b=>b.dataset.path === path) || el("dupDetailClose"))?.focus({preventScroll:true});
      }
    }
    if (!confirmed || dupCurrentReport !== report) return;
    hideErrorBar("dup");
    submitted = true;
    const r = await call("dup_execute", "POST", {items:[{path,groupKey}]});
    const row = r?.success && Array.isArray(r.data?.results) ? r.data.results.find(x=>x.path === path) : null;
    if (row?.local !== "deleted"){
      dupRowResults.set(path,{file,groupKey,ok:false,reason:row?.reason || friendlyError(r)});
      renderDupReport(report);
      return;
    }
    dupRowResults.set(path,{file,groupKey,ok:row.ok,localDeleted:true,cloud:row.cloud,reason:row.reason});
    const next = dupRemoveFile(report,groupKey,path);
    if (!next.groups.some(g=>g.groupKey === groupKey)){
      await dupFadeGroup(dupCardNode(groupKey));
    }
    renderDupReport(next);
    if (row.ok && row.cloud === "pending") startDupCloudPoll(path);
    await loadDupAudit();
  } catch(e) {
    if (submitted) {
      dupRowResults.set(path,{file,groupKey,ok:false,reason:e?.message || "网络错误"});
      renderDupReport(dupCurrentReport || report);
    } else showErrorBar("dup", "读取配置失败：" + (e?.message || "网络错误"), "dup");
  } finally { dupActionBusy = false; }
}
/* 加载更早：before=当前最早 id；数据层 prepend，滚动位置保持不变。 */
async function loadEarlierLogs(){
  if (logEarlierLoading) return;
  const box = el("recordsTimeline");
  const first = logLoaded[0];
  if (!first || !first.id) return;
  logEarlierLoading = true;
  const btn = el("logEarlierBtn");
  if (btn) btn.disabled = true;
  try {
    let q = "records?scope=log&limit=2000&before=" + encodeURIComponent(first.id);
    const src = el("logSourceSel") ? el("logSourceSel").value : "";
    if (src) q += "&source=" + encodeURIComponent(src);
    const since = logRangeSince();
    if (since) q += "&since=" + encodeURIComponent(since);
    const r = await call(q);
    if (!r.success) return;
    const all = logItemsFromResponse(r);
    const idx = all.findIndex(it => it.id === first.id);
    const older = idx > 0
      ? all.slice(Math.max(0, idx - LOG_MAX_ROWS), idx)
      : all.filter(it => (it._ts || 0) < (first._ts || 0)).slice(-LOG_MAX_ROWS);
    const olderNew = older.filter(x => !isLegacyRecord(x));
    if (!olderNew.length){
      logHasEarlier = older.length > 0;
      logEarlierLegacyOnly = older.length > 0;
      renderLogStream();
      return;
    }
    const prevH = box ? box.scrollHeight : 0;
    const prevT = box ? box.scrollTop : 0;
    // 回看不裁剪：上限提到 3000，且把渲染窗口起点前置到 0，让更早条目真正进入 DOM。
    logLoaded = mergeLogItems(olderNew, logLoaded, LOG_LOOKBACK_LIMIT);
    timelineRenderFrom = 0;
    logHasEarlier = all.length >= 2000;
    logEarlierLegacyOnly = false;
    renderLogStream();
    if (box){
      logScrollGuardUntil = logNow() + 200;
      box.scrollTop = prevT + (box.scrollHeight - prevH);
    }
  } finally {
    logEarlierLoading = false;
    if (btn) btn.disabled = false;
  }
}
function histDateKey(ts){
  const d = new Date(Number(ts) || 0);
  if (!ts || isNaN(d.getTime())) return "";
  return d.getFullYear() + "-" + String(d.getMonth()+1).padStart(2,"0") + "-" + String(d.getDate()).padStart(2,"0");
}
function histHm(ts){
  const d = new Date(Number(ts) || 0);
  if (!ts || isNaN(d.getTime())) return "";
  return String(d.getHours()).padStart(2,"0") + ":" + String(d.getMinutes()).padStart(2,"0");
}
function histMd(ts){
  const d = new Date(Number(ts) || 0);
  if (!ts || isNaN(d.getTime())) return "";
  return (d.getMonth()+1) + "-" + d.getDate();
}
function histMdHm(ts){ const md = histMd(ts), hm = histHm(ts); return (md ? md + " " : "") + hm || "—"; }

/* ---- 一次性任务台 ---- */
// 复用既有的目录选择器：onceMode 说明这次选择是给哪张一次性卡片用的
let onceMode = null;
const onceSel = {
  strm:   { source_cid:"", source_name:"", target_dir:"" },
};
function toggleOnceCard(id){
  const card = el(id);
  card.hidden = !card.hidden;
  if (!card.hidden) renderOnceCards();
}
function pickOnce(kind, field){
  activeEditRef = null;
  activeStrmRef = null;
  onceMode = { kind, field };
  if (field === "src115" || field === "tgt115") openTargetPicker();
  else openSrcPicker();
}
function renderOnceCards(){
  const s = onceSel.strm;
  el("strmOnceSource").innerHTML = s.source_cid
    ? `<span class="mono">${esc(s.source_name || s.source_cid)}</span>` : `<span class="muted">未选择</span>`;
  el("strmOnceTarget").innerHTML = s.target_dir
    ? `<span class="mono">${esc(s.target_dir)}</span>` : `<span class="muted">未选择</span>`;
  el("strmOnceRunBtn").disabled = !(s.source_cid && s.target_dir);
}
async function runStrmOnce(){
  const s = onceSel.strm;
  if (!s.source_cid || !s.target_dir){
    await showNotice("生成一次需要两个目录：115 上的源目录、本地输出目录。\n缺哪个就点哪个「选择」。", "还差目录没选");
    return;
  }
  const okOnce = await confirmAction({
    title: "生成一次 STRM",
    desc: `源目录：${s.source_name || s.source_cid}\n输出目录：${s.target_dir}\n\n` +
      "只会跑这一次，不保存成配对。已有 STRM 会被更新，不会删除任何东西。",
    okText: "开始生成",
  });
  if (!okOnce) return;
  const btn = el("strmOnceRunBtn");
  btn.disabled = true;
  el("strmOnceResult").textContent = "生成中…（大目录可能较慢，请勿关闭页面）";
  tint("strmOnceResult");
  const r = await call("strm_once", "POST", {
    source_cid: s.source_cid, source_name: s.source_name, target_dir: s.target_dir,
  });
  btn.disabled = false;
  // 后端 success 已如实反映 errors，但前端再按 data.errors 兜底：只要本轮有错误就不涂绿、不宣称完成。
  const onceErrors = Number(r && r.data && r.data.errors) || 0;
  const onceOk = r.success === true && onceErrors === 0;
  el("strmOnceResult").textContent = r.message || (onceOk ? "生成完成" : "生成失败");
  tint("strmOnceResult", onceOk);
  showToast(el("strmOnceResult").textContent,onceOk);
  if (onceOk) hideErrorBar("strm");
  else showErrorBar("strm", r.message || "生成失败", "strmOnce");
}

/* ---- 工具 ---- */
async function copyLogDetail(btn){
  try {
    const detail = btn && btn.closest ? btn.closest(".ls-detail") : null;
    const raw = detail ? detail.querySelector(".ls-detail-row:last-child") : null;
    const text = raw ? String(raw.textContent || "").replace(/^原文\s*/, "").replace(/复制原文$/, "").trim() : "";
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) await navigator.clipboard.writeText(text);
    else {
      const ta = document.createElement("textarea");
      ta.value = text; document.body.appendChild(ta); ta.select();
      document.execCommand("copy"); document.body.removeChild(ta);
    }
    btn.textContent = "已复制";
    setTimeout(function(){ btn.textContent = "复制原文"; }, 1500);
  } catch (e) { showToast("复制失败，请手动选择文本", false); }
}
function fmtSize(n){ n=Number(n||0); if(!Number.isFinite(n)) n=0; if(n<1024) return n+" B"; const u=["KB","MB","GB","TB"]; let i=-1; do{n/=1024;i++;}while(n>=1024&&i<3); return n.toFixed(1)+" "+u[i]; }
function esc(s){ return escapeHtml(s, true); }
function escjs(s){ return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/\\/g,"\\\\").replace(/'/g,"\\'").replace(/"/g,'\\"'); }


// 旧脚本原本是经典脚本，顶层函数都在 window 上，供 inline handler 与日志页 v2 使用。
Object.assign(window, {
  call, el, refreshAuth, friendlyError, showErrorBar, hideErrorBar, retryErrorBar, withBusy,
  makeRowInteractive, bindPhraseDialog, openPhraseDialog, closePhraseDialog, setPhraseDialogPreview, syncPhraseDialogState, submitPhraseDialog, extListError,
  setFieldHint, validateField, bindLiveValidation, confirmDanger, showNotice, clearDupHistory, confirmAction, showToast,
  tint, testNotify, closeAcct, toggleAcctMenu, authStateOf, applyAuthStatus, clientTypeName, clientTypeHint,
  renderAccount, acctLogin, acctLogout, updateStatusCapsule, setAuth, themeMql, themePref, resolveTheme,
  applyTheme, setThemePref, initTheme, boot, captureLogView, enterRecords, validateDiskName, bindNameDialog,
  openNameDialog, submitNameDialog, closeNameDialog, renameRow, diskMkdirFlow, crumbSegments, renderDriveCrumb, gotoCrumb,
  bindDriveCrumb, refreshDrive, fmtMtime, fetchLink, closeLinkResult, copyLinkResult, enterDir, goUp,
  loadDirPreview, deleteItem, showQrErr, hideQrErr, renderQrCanvas, openQr, fetchQr, pollLogin,
  closeQr, activeEditMapping, escAttr, loadMappings, markMappingDraft, rollbackMappingDraft, discardMappingChanges, commitMappingDraft,
  gotoSettingsUpload, loadExtensions, updateDirtySummary, markDirty, clearDirty, saveAllCfg, normDirPath, dirsOverlap,
  uploadDeleteSourceOverlap, saveUploadCfg, toggleSigninCfg, saveSigninCfg, saveStrmCfg, renderStrmReverseBadge, renderLedgerWriteState, renderStrmDeleteStatus,
  strmPendingCounts, renderStrmPendingBadge, renderStrmLastRun, onStrmReverseToggle, openStrmPending, closeStrmPending, strmPendingRow, renderStrmPendingList,
  strmPendingAct, strmPendingRetryQueued, strmPendingForceCleanup, refreshStrmDeleteStatus, startStrmDeletePoll, stopStrmDeletePoll, saveRunCfg, saveNotifyCfg,
  saveAppCfg, restoreDefaultExtensions, renderMappingCards, mappingTargetTitle, paintMappingTarget, mappingRowEl, taskRowEl, renderTaskRows,
  refreshMappingStatusCells, saveMappingCard, refreshMappingCard, addMappingCard, sweep, uploadStatus, bumpStat, toggleFailures,
  jumpToUploadFailures, updateUploadFailBadge, refreshUploadFailures, retryUploadFailure, dismissUploadFailure, retryAllFailures, updateMainAction, onUploadMainAction,
  cancelTask, refreshWatchStatus, startWatchPolling, openSrcPicker, closeSrcPicker, loadSrcDirs, srcClick, srcGoUp,
  srcConfirm, openTargetPicker, closeTargetPicker, loadTargetDirs, targetDirClick, targetGoUp, targetConfirm, checkinNow,
  refreshSigninStatus, refreshSigninRange, activeStrmEdit, saveStrmBase, bindStrmBaseEdit, refreshStrmPage, loadStrmMappings, strmCardEl,
  refreshStrmCard, saveStrmCard, addStrmCard, strmJobTerminal, stopStrmJobPoll, resumeStrmJob, strmStateInfo, fmtRelativeTime,
  fmtStrmDuration, toggleStrmOverview, renderStrmOverview, strmJobSummary, renderStrmJob, pollStrmJob, finishStrmJob, cancelStrmJob,
  runStrmSync, loadSettings, setCfgCheck, setCfgSelect, loadAppSettings, saveCfgBool, hotfixMiniClick, hotfixMiniCheck,
  hotfixMiniApply, timelineWindowStart, recordLineHtml, escapeHtml, logItemsFromResponse, mergeLogItems, isLegacyRecord, logStreamItems,
  logLevelPass, logHourKey, logHourLabel, buildLogUnits, logLineHtml, logScrollAfterAppend, logNow, logFollowNext,
  logMeta, toggleLogGroup, logResultPass, setLogResult, setLogCategory, updateLogOverview, logFollowBtn, initLogFollow,
  logUnitHtml, copyLogUnits, computeLogAppend, logFilterActive, updateLogChrome, applyLogIncremental, renderLogStream, applyLogCompact,
  retransferRowHtml, loadRetransfer, loadProjectionCompare, switchProjection, rollbackProjection, reloadLogStream, setLogLevel, showLogFilterFailed,
  showLogProblems, toggleWarnPlus, clearLogFilters, logRangeSince, scrollLogToBottom, countFreshLogs, pollLog, renderCleanupSwitch,
  toggleCleanupAfterHotfix, clearLogs, fmtDupSize, fmtDupWhen, fmtDupTime, dupCardNode, cancelDupDialogExit, closeDupGroupDialog,
  dupGlobalPlanFor, dupGlobalSummaryCalc, dupGlobalSyncButton, openDupGlobalDialog, closeDupGlobalDialog, dupGlobalMatchesFilter, dupGlobalRender, dupGlobalExpand,
  dupGlobalSetKeep, dupGlobalSetFilter, dupGlobalUpdateFilterButtons, dupGlobalUpdateDanger, dupGlobalUpdateSummary, dupGlobalToggle, dupGlobalSelectAll, dupGlobalSelectClear,
  dupGlobalTrimToLimit, dupGlobalScopeChanged, dupGlobalSelectedItems, dupGlobalValidate, dupGlobalExecute, bindDupGlobalDialog, dupBatchVariant, dupBatchResScore,
  dupBatchDepth, dupBatchRecommend, dupBatchReason, dupBatchSelectedPaths, dupBatchRender, dupBatchUpdateMetric, dupBatchToggle, dupBatchRecompute,
  dupBatchScopeChanged, dupBatchValidate, openDupBatchDialog, closeDupBatchDialog, dupBatchExecute, dupBatchCodeText, bindDupBatchDialog, bindDupGroupDialog,
  openDupGroupDialog, dupLocallyDeleted, dupDeletedRows, dupGroupMetric, renderDupGroupDialog, dupTabVisible, setDupCloudResult, finishDupCloudPoll,
  stopDupCloudPolls, startDupCloudPoll, readDupReverseDelete, dupDeleteCopy, dupCloudFeedback, dupMediaName, dupFeedbackHtml, dupRenderFile,
  dupRenderableGroups, renderDupOrphanLedger, dismissDupOrphans, dupSuppressStateText, dupSuppressShortPath, renderDupSuppress, renderDupSuppressList, onDupSuppressToggle,
  clearDupSuppress, removeDupSuppressEntry, renderDupReport, dupRemoveFile, dupFadeGroup, loadDupPage, runDupScan, dupQueueStateText,
  dupQueueShouldPoll, stopDupQueuePoll, startDupQueuePoll, dupQueueRow, renderDupQueue, loadDupQueue, loadDupAudit, runDupSingleDelete,
  loadEarlierLogs, histDateKey, histHm, histMd, histMdHm, toggleOnceCard, pickOnce, renderOnceCards,
  runStrmOnce, copyLogDetail, fmtSize, esc, escjs,
});

/* ── 日志页 v2（对齐 Momo 日志页：分段筛选 + 卡片 + 4 列等宽 + 2s 增量） ── */
(function(){
  var items = [], lastId = 0, live = true, level = "all", source = "all", q = "", kind = "all";
  var auto = true, timer = null, loading = false;
  var serverTotal = 0;   // C2：后端 logs_list 的 total（日志账本真实条数），「全部日志」卡用它而不是本地缓冲长度
  function byId(id){ return document.getElementById(id); }
  var SRC_NAME = { SYSTEM:"系统", UPLOAD:"上传", STRM:"STRM", LINK:"取链", CONFIG:"配置", WATCH:"监听", CHECKIN:"签到", DUP:"查重", SYNC:"同步", RISK:"风控" };
  function srcName(s){ s=String(s||"SYSTEM").toUpperCase(); return SRC_NAME[s] || s; }
  // 运行/操作二维分类：手动触发的来源算「操作」，其余后台/自动任务算「运行」。
  var OP_SOURCES = { CONFIG:1, LINK:1, CHECKIN:1, DUP:1 };
  function kindOf(s){ return OP_SOURCES[String(s||"").toUpperCase()] ? "op" : "run"; }
  function lvColor(l){ l=String(l||"").toLowerCase(); return l==="debug" ? "opacity:.6" : l==="warn" ? "color:#d9a300" : l==="error" ? "color:#e5484d" : "color:#4c8dff"; }
  function fmtTime(ms){ var d=new Date(ms); function p(n){return String(n).padStart(2,"0");} return p(d.getHours())+":"+p(d.getMinutes())+":"+p(d.getSeconds()); }
  function esc(s){ return (window.escapeHtml ? window.escapeHtml(String(s==null?"":s)) : String(s==null?"":s).replace(/[&<>]/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;"}[c];})); }
  function filtered(){
    var n = q.trim().toLowerCase();
    return items.filter(function(e){
      var lv=(e.level||"").toLowerCase(); if (level==="all") { if (lv==="debug") return false; }
 else if (lv!==level) return false;
      if (source!=="all" && e.source!==source) return false;
      if (kind!=="all" && kindOf(e.source)!==kind) return false;
      if (n && e.message.toLowerCase().indexOf(n)<0) return false;
      return true;
    });
  }
  function syncAutoSwitch(){ var b=byId("lv2Auto"); if(!b) return; b.classList.toggle("is-on", !!auto); b.setAttribute("aria-checked", auto ? "true" : "false"); }
  function render(){
    var body = byId("lv2Body"); if(!body) return;
    if (loading && !items.length){
      var sk=""; for (var k=0;k<8;k++) sk += "<i></i>";
      body.innerHTML = '<div class="lv2-skeleton">'+sk+'</div>';
      return;
    }
    var list = filtered();
    byId("lv2Shown").textContent = list.length;
    byId("lv2Total").textContent = items.length;
    // 概览：DEBUG 是调试日志，不进「全部」及各统计卡；仍可通过 DEBUG 按钮单独查看。
    // 全部日志用后端 total；其余三卡按当前已加载的非 DEBUG 缓冲统计（口径见页脚）。
    var baseItems = items.filter(function(e){ return String((e && e.level)||"").toLowerCase()!=="debug"; });
    var cRun=0,cOp=0,cWarn=0;
    for (var j=0;j<baseItems.length;j++){
      var it=baseItems[j], lvx=String(it.level||"").toLowerCase();
      if (kindOf(it.source)==="op") cOp++; else cRun++;
      if (lvx==="warn"||lvx==="error") cWarn++;
    }
    var ov={ lv2OvTotal:Math.max(serverTotal, baseItems.length), lv2OvRun:cRun, lv2OvOp:cOp, lv2OvWarn:cWarn };
    for (var ovk in ov){ var oel=byId(ovk); if(oel) oel.textContent=ov[ovk]; }
    if (!list.length){
      var filtering = (q||level!=="all"||source!=="all");
      body.innerHTML = '<div class="lv2-empty"><span class="ico">' + (filtering ? "🔍" : "🧾") + '</span>' +
        (filtering ? '没有匹配的日志' : '暂无日志') +
        '<div class="sub">' + (filtering ? '试试放宽级别、来源或关键词' : '运行后产生的日志会显示在这里') + '</div>' +
        (filtering ? '<button class="btn btn-sm" id="lv2Reset" style="margin-top:8px">清除筛选</button>' : '') + '</div>';
      var r=byId("lv2Reset"); if(r) r.onclick=function(){ q=""; level="all"; source="all"; kind="all"; byId("lv2Search").value=""; setSeg("lv2Level","all"); setSeg("lv2Source","all"); setSeg("lv2Kind","all"); render(); };
      return;
    }
    var html = "";
    for (var i=0;i<list.length;i++){
      var e=list[i];
      html += '<div class="lv2-row" data-id="'+e.id+'">'
        + '<span class="lv2-time">'+fmtTime(e.time)+'</span>'
        + '<span class="lv2-lv lv-'+esc(String(e.level||"info").toLowerCase())+'">'+esc(String(e.level||"INFO").toUpperCase())+'</span>'
        + '<span class="lv2-src" title="'+esc(e.source||"SYSTEM")+'"><i class="lv2-kind-dot '+kindOf(e.source)+'"></i>'+esc(srcName(e.source))+'</span>'
        + '<span class="lv2-msg">'+esc(e.message) + (e.reason_code && String(e.message).indexOf("reason_code") < 0 ? '（reason_code=' + esc(e.reason_code) + '）' : '')+'</span>';
      html += '</div>';
    }
    body.innerHTML = html;
    if (auto && live) body.scrollTop = body.scrollHeight;
  }
  function setSeg(id, v){ var box=byId(id); if(!box) return; Array.prototype.forEach.call(box.children,function(b){ b.classList.toggle("on", b.getAttribute("data-v")===v); }); }
  function fetchLogs(initial){
    if (loading) return; loading=true;
    var params = "?since=" + (initial ? 0 : lastId) + "&limit=500";
    Promise.resolve(window.call ? window.call("logs_list"+params,"GET") : null).then(function(r){
      loading=false;
      if(!r || !r.success || !r.data) return;
      var d=r.data;
      if (typeof d.total==="number") serverTotal=d.total;
      if (d.degraded) byId("lv2Degraded").hidden=false;
      if (typeof d.latestId==="number" && d.latestId < lastId){ lastId=0; items=[]; return fetchLogs(true); }
      var list=d.items||[];
      if (initial) items=list;
      else if (list.length) items=items.concat(list);
      if (items.length>1500) items=items.slice(-1500);
      if (list.length) lastId=Math.max(lastId, list[list.length-1].id);
      else if (!lastId && typeof d.latestId==="number") lastId=d.latestId;
      render();
    }).catch(function(){ loading=false; });
  }
  function startPoll(){ if(timer) clearInterval(timer); timer=setInterval(function(){ if(live) fetchLogs(false); }, 2000); }
  function init(){
    if(!byId("lv2Root")) return;
    // 隐藏旧日志 DOM（保留旧脚本不报错）
    var old=document.querySelector("#tab-records > .records-stack"); if(old) old.style.display="none";
    var kindBox=byId("lv2Kind"); if(kindBox) kindBox.onclick=function(ev){ var b=ev.target.closest("button"); if(!b) return; kind=b.getAttribute("data-v"); setSeg("lv2Kind",kind); render(); };
    byId("lv2Level").onclick=function(ev){ var b=ev.target.closest("button"); if(!b) return; level=b.getAttribute("data-v"); setSeg("lv2Level",level); render(); };
    byId("lv2Source").onclick=function(ev){ var b=ev.target.closest("button"); if(!b) return; source=b.getAttribute("data-v"); setSeg("lv2Source",source); render(); };
    var searchTimer=null;
    byId("lv2Search").oninput=function(){ var v=this.value; clearTimeout(searchTimer); searchTimer=setTimeout(function(){ q=v; render(); }, 150); };
    window.lv2ToggleAuto=function(){ auto=!auto; syncAutoSwitch(); if(auto){ render(); var b=byId("lv2Body"); if(b) b.scrollTop=b.scrollHeight; } };
    byId("lv2Body").onscroll=function(){ var el=this; var atBottom=el.scrollHeight-el.scrollTop-el.clientHeight<32; auto=atBottom; syncAutoSwitch(); };
    byId("lv2LiveBtn").onclick=function(){ live=!live; this.textContent=live?"暂停":"继续"; byId("lv2Badge").textContent=live?"LIVE":"已暂停"; if(live) fetchLogs(false); };
    byId("lv2ExportBtn").onclick=function(){
      var text=filtered().map(function(e){ return new Date(e.time).toISOString()+" ["+e.level.toUpperCase()+"] ["+e.source+"] "+e.message; }).join("\n");
      var a=document.createElement("a"); a.href=URL.createObjectURL(new Blob([text],{type:"text/plain;charset=utf-8"})); a.download="p115-logs-"+new Date().toISOString().slice(0,19).replace(/[:T]/g,"-")+".log"; a.click(); setTimeout(function(){URL.revokeObjectURL(a.href);},2000);
    };
    byId("lv2ClearBtn").onclick=function(){
      var go = function(){ return Promise.resolve(window.call ? window.call("logs_clear","POST",{from:"页面"}) : null).then(function(r){ if(r&&r.success){ items=[]; lastId=0; render(); if(window.showToast) showToast("日志已清空，审计记录已写入",true); } }); };
      if (window.confirmAction) { window.confirmAction({ title:"清空日志", desc:"清空内存缓冲与 logs/app.log 当前内容；历史 .legacy 文件不会被删除，且不可恢复。", okText:"清空" }).then(function(ok){ if(ok) go(); }); }
      else if (window.confirm("清空日志缓冲？历史源文件不会被删除。")) { go(); }
    };
    fetchLogs(true); startPoll();
  }
  if (document.readyState==="loading") document.addEventListener("DOMContentLoaded", init); else init();
})();

// 在 Vue 挂载 DOM 之后启动应用；只启动一次。
let __p115BootStarted = false;
function __p115StartBoot() {
  if (__p115BootStarted) return;
  __p115BootStarted = true;
  boot();
}
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", __p115StartBoot, { once: true });
} else {
  __p115StartBoot();
}
