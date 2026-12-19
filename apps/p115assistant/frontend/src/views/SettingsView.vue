<template>
  <section id="tab-settings" class="pane" :hidden="!active">
    <div class="tab-stack settings-stack">
      <div class="page-head"><p class="page-desc">运行、连接、上传与清理规则都集中在这里。</p></div>

      <div class="settings-group ui-card">
        <header>运行</header>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">主题 <span class="pill neutral" style="font-size:10px;margin-left:var(--sp-2)">即时生效，无需保存</span></div>
            <div class="setting-desc">亮色 / 暗色 / 跟随系统；跟随系统时随系统自动切换。</div>
          </div>
          <div class="setting-control">
            <div id="themePick" class="theme-pick" role="group" aria-label="主题">
              <button
                v-for="p in THEME_PREFS"
                :key="p"
                type="button"
                :data-theme-pref="p"
                :aria-pressed="String(themePref === p)"
                @click="setThemePref(p)"
              >{{ p === 'light' ? '亮色' : p === 'dark' ? '暗色' : '跟随系统' }}</button>
            </div>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">应用启用</div>
            <div class="setting-desc">关闭后不再自动登录、上传、签到和同步文件</div>
          </div>
          <div class="setting-control">
            <label class="switch" title="应用启用">
              <input id="cfgEnabled" type="checkbox" :checked="settingsForm.cfgEnabled" @change="onRunChange" />
              <span class="track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">播放代理端口</div>
            <div class="setting-desc">播放地址对外使用的端口，默认 3667。外网播放需在路由器上放行该端口。</div>
          </div>
          <div class="setting-control">
            <input
              id="relayPortInput"
              class="input mono"
              type="text"
              placeholder="3667"
              style="width:96px"
              :value="settingsForm.relayPort"
              :aria-invalid="fieldHints.relayPortInput ? 'true' : 'false'"
              @input="settingsForm.relayPort = $event.target.value"
              @change="markDirty('settings')"
              @blur="validateField('relayPortInput', settingsForm.relayPort)"
              @keydown.enter.prevent="saveAppCfg()"
            />
            <p class="field-hint" :hidden="!fieldHints.relayPortInput">{{ fieldHints.relayPortInput }}</p>
          </div>
        </div>
        <div class="setting-row save-row">
          <span class="grow"></span>
          <span id="runCfgStatus" class="muted" :style="{ color: fieldStatusColor.settings }">{{ areaStatusText('settings') }}</span>
          <button id="runSaveBtn" class="btn" :class="{ primary: isDirty('settings') }" :disabled="busy.run" :aria-busy="busy.run ? 'true' : undefined" @click="onSaveRun">保存运行</button>
        </div>
      </div>

      <div class="settings-group ui-card">
        <header>通知</header>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">飞书通知</div>
            <div class="setting-desc">上传、签到、风控事件推送到飞书机器人</div>
          </div>
          <div class="setting-control">
            <label class="switch" title="飞书通知">
              <input id="cfgFeishuEnabled" type="checkbox" :checked="settingsForm.cfgFeishuEnabled" @change="onNotifyChange" />
              <span class="track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">飞书机器人地址</div>
            <div class="setting-desc">机器人地址，已配置就留空不改</div>
          </div>
          <div class="setting-control" style="flex:0 1 260px;min-width:0">
            <input
              id="feishuWebhook"
              class="input"
              type="password"
              placeholder="已配置请留空"
              style="width:100%"
              :value="settingsForm.feishuWebhook"
              :aria-invalid="fieldHints.feishuWebhook ? 'true' : 'false'"
              @input="settingsForm.feishuWebhook = $event.target.value"
              @change="markDirty('notify')"
              @blur="validateField('feishuWebhook', settingsForm.feishuWebhook)"
              @keydown.enter.prevent="saveAppCfg()"
            />
            <p class="field-hint" :hidden="!fieldHints.feishuWebhook">{{ fieldHints.feishuWebhook }}</p>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">签到结果通知</div>
            <div class="setting-desc">签到结束后推送结果，需先打开「飞书通知」并填好机器人地址</div>
          </div>
          <div class="setting-control">
            <label class="switch" title="签到结果通知">
              <input id="checkinNotify" type="checkbox" :checked="checkinNotify" @change="onNotifyChange" />
              <span class="track"></span>
            </label>
          </div>
        </div>
        <ErrorBar host="settings" />
        <div class="setting-row save-row">
          <span class="grow"></span>
          <span id="appCfgStatus" class="muted" :style="{ color: fieldStatusColor.notify }">{{ areaStatusText('notify') }}</span>
          <button id="testNotifyBtn" class="btn" :disabled="settingsForm.testNotifyBusy" @click="testNotify">{{ settingsForm.testNotifyBusy ? '发送中…' : '发送测试通知' }}</button>
          <button id="appSaveBtn" class="btn" :class="{ primary: isDirty('notify') }" :disabled="busy.notify" :aria-busy="busy.notify ? 'true' : undefined" @click="onSaveNotify">保存通知</button>
        </div>
      </div>

      <div id="advUploadExt" class="settings-group ui-card">
        <header>上传</header>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">附属文件</div>
            <div class="setting-desc">一起上传字幕、海报等附属文件</div>
          </div>
          <div class="setting-control">
            <label class="switch" title="附属文件">
              <input id="uploadIncludeSidecars" type="checkbox" :checked="settingsForm.uploadIncludeSidecars" @change="onUploadChange" />
              <span class="track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label" title="每传一个文件停多久、每批传几个，用来降低被限速的风险">上传节奏</div>
            <div class="setting-desc">每传一个文件停多久、每批传几个，用来降低被限速的风险</div>
          </div>
          <div class="setting-control">
            <select id="upRisk" v-model="settingsForm.upRisk" title="每传一个文件停多久、每批传几个，用来降低被限速的风险" @change="markDirty('upload')">
              <option value="conservative">保守（6 秒/个 · 5 个/批）</option>
              <option value="balanced">平衡（3 秒/个 · 10 个/批）</option>
              <option value="aggressive">激进（1.5 秒/个 · 20 个/批）</option>
            </select>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label" title="与「上传节奏」分开设置，互不影响">115 访问频率</div>
            <div class="setting-desc">与「上传节奏」分开设置，互不影响</div>
          </div>
          <div class="setting-control">
            <select id="rateLimit" v-model="settingsForm.rateLimit" title="与「上传节奏」分开设置，互不影响" @change="markDirty('upload')">
              <option value="conservative">保守（最慢）</option>
              <option value="balanced">均衡（推荐）</option>
              <option value="fast">激进（最快）</option>
            </select>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">媒体扩展名</div>
            <div class="setting-desc">哪些后缀的文件会上传并生成 STRM，用英文逗号分隔</div>
          </div>
          <div class="setting-control" style="flex:0 1 260px;min-width:0">
            <input
              id="mediaExtensions"
              class="input mono"
              type="text"
              placeholder=".mp4,.mkv,.ts,.iso,…"
              style="width:100%"
              :value="settingsForm.mediaExtensions"
              :aria-invalid="fieldHints.mediaExtensions ? 'true' : 'false'"
              @input="settingsForm.mediaExtensions = $event.target.value"
              @change="markDirty('upload')"
              @blur="validateField('mediaExtensions', settingsForm.mediaExtensions)"
              @keydown.enter.prevent="saveUploadCfg()"
            />
            <p class="field-hint" :hidden="!fieldHints.mediaExtensions">{{ fieldHints.mediaExtensions }}</p>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">附属文件扩展名</div>
            <div class="setting-desc">配合「附属文件」开关生效：这些后缀会一起上传、一起生成 STRM</div>
          </div>
          <div class="setting-control" style="flex:0 1 260px;min-width:0">
            <input
              id="sidecarExtensions"
              class="input mono"
              type="text"
              placeholder=".nfo,.jpg,.jpeg,.png,.srt,.ass,…"
              style="width:100%"
              :value="settingsForm.sidecarExtensions"
              :aria-invalid="fieldHints.sidecarExtensions ? 'true' : 'false'"
              @input="settingsForm.sidecarExtensions = $event.target.value"
              @change="markDirty('upload')"
              @blur="validateField('sidecarExtensions', settingsForm.sidecarExtensions)"
              @keydown.enter.prevent="saveUploadCfg()"
            />
            <p class="field-hint" :hidden="!fieldHints.sidecarExtensions">{{ fieldHints.sidecarExtensions }}</p>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">身份冲突</div>
            <div class="setting-desc">可以和「联动删网盘」同时打开：正在重传的文件会被跳过，等传完再处理</div>
          </div>
          <div class="setting-control">
            <select id="upConflict" v-model="settingsForm.upConflict" @change="markDirty('upload')">
              <option value="ask">先询问（挂清单）</option>
              <option value="adopt">采用远端</option>
              <option value="reupload">重传覆盖</option>
            </select>
          </div>
        </div>
        <MappingManager />
        <div class="setting-row save-row">
          <span class="grow"></span>
          <span id="advExtResult" class="muted" :style="{ color: settingsForm.advExtColor }">{{ settingsForm.advExtResult }}</span>
          <button class="btn" @click="restoreDefaultExtensions">恢复默认</button>
          <span id="uploadCfgStatus" class="muted" :style="{ color: fieldStatusColor.upload }">{{ areaStatusText('upload') }}</span>
          <button v-if="hasMappingDraft" id="mappingDiscardBtn" class="btn btn-sm" @click="discardMappingChanges">放弃配对改动</button>
          <button id="uploadSaveBtn" class="btn" :class="{ primary: isDirty('upload') }" :disabled="busy.upload" :aria-busy="busy.upload ? 'true' : undefined" @click="onSaveUpload">保存上传</button>
        </div>
      </div>

      <div id="strmGenGroup" class="settings-group ui-card adv-card strm-card">
        <header>STRM</header>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">播放地址</div>
            <div class="setting-desc">STRM 里用的地址，不填会自动检测。只需填地址，端口沿用「播放代理端口」</div>
          </div>
          <div class="setting-control" style="flex:0 1 320px;min-width:0;flex-wrap:wrap">
            <input
              id="strmBaseUrl"
              class="input mono"
              type="text"
              placeholder="留空自动检测"
              title="留空自动检测；公网播放填外网可访问地址，如 https://nas.example.com"
              style="width:100%"
              :value="strmBaseUrl"
              :aria-invalid="fieldHints.strmBaseUrl ? 'true' : 'false'"
              @input="onBaseUrlInput"
              @change="markDirty('strm')"
              @blur="validateField('strmBaseUrl', strmBaseUrl)"
              @keydown.enter.prevent="saveStrmCfg()"
            />
            <p class="field-hint" :hidden="!fieldHints.strmBaseUrl">{{ fieldHints.strmBaseUrl }}</p>
            <div id="strmRelayHint" class="muted" style="font-size:12px">{{ strmRelayHint }}</div>
            <div id="strmOutboundHint" class="muted" style="font-size:12px">{{ strmOutboundHint }}</div>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">上传后生成 STRM</div>
            <div class="setting-desc">上传完会在各自的输出目录放一个很小的 STRM。</div>
          </div>
          <div class="setting-control">
            <label class="switch" title="上传后生成 STRM">
              <input id="upGenStrm" type="checkbox" :checked="settingsForm.upGenStrm" @change="onStrmChange" />
              <span class="track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">上传后删除本地文件</div>
            <div class="setting-desc">删掉本地源文件且无法找回。本地目录不能与输出目录重叠，否则会反复上传</div>
          </div>
          <div class="setting-control">
            <label class="switch" title="上传后删除本地文件">
              <input id="upDelSrc" type="checkbox" :checked="settingsForm.upDelSrc" @change="onStrmChange" />
              <span class="track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">只生成新增</div>
            <div class="setting-desc">开启：只处理新增和改过的并清理多余 STRM；关闭：只补齐缺失，不清理。</div>
          </div>
          <div class="setting-control">
            <label class="switch" title="只生成新增">
              <input id="strmIncremental" type="checkbox" :checked="strmIncremental" @change="onStrmFlagChange('inc', $event)" />
              <span class="track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">复制字幕和海报</div>
            <div class="setting-desc">把字幕、海报和简介一起复制过去，播放器能直接认。</div>
          </div>
          <div class="setting-control">
            <label class="switch" title="复制字幕和海报">
              <input id="strmAddSubtitles" type="checkbox" :checked="strmAddSubtitles" @change="onStrmFlagChange('sub', $event)" />
              <span class="track"></span>
            </label>
          </div>
        </div>
        <ErrorBar host="strm" />
        <div class="setting-row save-row">
          <span class="grow"></span>
          <span id="strmCfgStatus" class="muted" :style="{ color: fieldStatusColor.strm }">{{ areaStatusText('strm') }}</span>
          <button id="strmSaveBtn" class="btn" :class="{ primary: isDirty('strm') }" :disabled="busy.strm" :aria-busy="busy.strm ? 'true' : undefined" @click="onSaveStrm">保存 STRM</button>
        </div>
      </div>

      <div class="settings-group ui-card danger-zone">
        <header>删除与清理</header>
        <div id="strmReverseRow" class="setting-row strm-guard">
          <div class="setting-main">
            <div
              class="strm-reverse-head"
              title="删掉本地 STRM，网盘对应的媒体文件和它的字幕、海报会一起删（进 115 回收站，能找回）；同目录的剧集封面只在这个目录一集不剩时才清；程序自己删的会跳过。"
            >
              <span class="strm-reverse-title">联动删网盘</span>
              <span id="strmReverseBadge" class="pill" :class="strmReverseState.badgeCls" :title="reverseBadgeTitle">{{ strmReverseState.badgeText }}</span>
            </div>
            <div id="strmReverseDesc" class="muted strm-reverse-desc">{{ strmReverseState.desc }}</div>
            <div class="strm-pending-line">
              <button
                id="strmPendingBtn"
                :class="strmPendingButton.cls"
                :disabled="strmPendingButton.disabled"
                @click="openStrmPending"
              >{{ strmPendingButton.text }}</button>
            </div>
            <div id="strmLastRun" class="muted strm-last-run" :title="strmLastRunText">{{ strmLastRunText }}</div>
          </div>
          <div class="setting-control">
            <label class="switch" title="开：删本地 STRM 时同时删网盘对应文件（进 115 回收站，可找回）；关：只记日志不动网盘">
              <input id="strmReverseSwitch" type="checkbox" :checked="strmReverseState.switchOn" @change="onReverseSwitch" />
              <span class="track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">热更后自动清理备份</div>
            <div class="setting-desc">每次热更重启后自动删掉过期备份（热更备份留最近 5 份、手动备份留最近 3 份）和明确没用的遗留文件（旧日志、旧版本标记、旧安装包）。<b>只删备份，绝不碰数据文件。</b></div>
          </div>
          <div class="setting-control">
            <label class="switch" title="热更后自动清理备份">
              <input id="cleanupAfterHotfix" type="checkbox" :checked="settingsForm.cleanupAfterHotfix" @change="onCleanupToggle" />
              <span class="track"></span>
            </label>
          </div>
        </div>
      </div>

      <div class="settings-group ui-card">
        <header>关于</header>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">版本</div>
            <div class="setting-desc"><span id="appVersion">{{ settingsForm.appVersion }}</span></div>
          </div>
          <div class="setting-control">
            <button
              id="hotfixMiniBtn"
              class="btn btn-sm"
              title="检查并应用功能更新（免 fpk）"
              :disabled="hotfixState.btnDisabled"
              @click="hotfixMiniClick"
            >{{ hotfixState.btnText }}</button>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div id="hotfixMiniStatus" class="setting-desc muted" :hidden="!hotfixState.statusVisible">{{ hotfixState.statusText }}</div>
          </div>
        </div>
      </div>

      <div id="settingsSaveBar" class="settings-savebar" :hidden="dirtySummary.count === 0">
        <span id="settingsDirtyHint" class="muted">{{ dirtySummary.hint }}</span>
        <span class="grow"></span>
        <button
          id="saveAllBtn"
          class="btn primary"
          type="button"
          :disabled="dirtySummary.count === 0 || saveAllBusy"
          :aria-busy="saveAllBusy ? 'true' : undefined"
          @click="saveAllCfg"
        >{{ saveAllBusy ? '正在保存…' : dirtySummary.saveLabel }}</button>
      </div>
    </div>
  </section>
</template>

<script setup>
import { reactive, watch, computed } from 'vue'
import ErrorBar from '../components/ErrorBar.vue'
import MappingManager from '../components/MappingManager.vue'
import { THEME_PREFS, themePref, setThemePref } from '../composables/useTheme'
import {
  settingsForm,
  hotfixState,
  saveRunCfg,
  saveNotifyCfg,
  saveAppCfg,
  saveUploadCfg,
  saveStrmCfg,
  saveAllCfg,
  restoreDefaultExtensions,
  testNotify,
  toggleCleanupAfterHotfix,
  hotfixMiniClick,
} from '../composables/useSettings'
import { strmBaseUrl, strmRelayHint, strmOutboundHint, strmIncremental, strmAddSubtitles } from '../composables/useStrm'
import { checkinNotify } from '../composables/useSignin'
import {
  isDirty,
  markDirty,
  dirtySummary,
  saveAllBusy,
  fieldStatusColor,
  areaStatusText,
} from '../composables/useDirty'
import { fieldHints, validateField } from '../composables/useValidation'
import { hasMappingDraft, discardMappingChanges } from '../composables/useMappings'
import {
  strmReverseState,
  strmPendingButton,
  strmLastRunText,
  onStrmReverseToggle,
  openStrmPending,
} from '../composables/useStrmDelete'

defineProps({ active: { type: Boolean, default: false } })

const busy = reactive({ run: false, notify: false, upload: false, strm: false })

async function withBusy(key, fn) {
  if (busy[key]) return
  busy[key] = true
  try {
    await fn()
  } finally {
    busy[key] = false
  }
}

function onRunChange(ev) {
  settingsForm.cfgEnabled = ev.target.checked
  markDirty('settings')
}
function onNotifyChange(ev) {
  if (ev.target.id === 'cfgFeishuEnabled') settingsForm.cfgFeishuEnabled = ev.target.checked
  else checkinNotify.value = ev.target.checked
  markDirty('notify')
}
function onUploadChange(ev) {
  settingsForm.uploadIncludeSidecars = ev.target.checked
  markDirty('upload')
}
function onStrmChange(ev) {
  if (ev.target.id === 'upGenStrm') settingsForm.upGenStrm = ev.target.checked
  else settingsForm.upDelSrc = ev.target.checked
  markDirty('strm')
}
function onStrmFlagChange(which, ev) {
  if (which === 'inc') strmIncremental.value = ev.target.checked
  else strmAddSubtitles.value = ev.target.checked
  markDirty('strm')
}

function onBaseUrlInput(ev) {
  strmBaseUrl.value = ev.target.value
}

function onSaveRun() {
  return withBusy('run', () => saveRunCfg())
}
function onSaveNotify() {
  return withBusy('notify', () => saveNotifyCfg())
}
function onSaveUpload() {
  return withBusy('upload', () => saveUploadCfg())
}
function onSaveStrm() {
  return withBusy('strm', () => saveStrmCfg())
}

const reverseBadgeTitle = computed(() => strmReverseState.value.enabled
  ? '联动删网盘已启用：删本地 STRM 会连带处理网盘（115 回收站能找回）'
  : '联动删网盘已关闭：删本地 STRM 不动网盘')

async function onReverseSwitch(ev) {
  const target = ev.target
  const want = target.checked === true
  const ok = await onStrmReverseToggle(want)
  if (!ok) target.checked = !want
  else target.checked = strmReverseState.value.switchOn
}

async function onCleanupToggle(ev) {
  const target = ev.target
  const on = target.checked === true
  await toggleCleanupAfterHotfix(on)
  target.checked = settingsForm.cleanupAfterHotfix
}

watch(
  () => dirtySummary.value.count,
  (n) => {
    if (typeof document !== 'undefined' && document.body) {
      document.body.classList.toggle('has-savebar', n > 0)
    }
  },
  { immediate: true }
)
</script>
