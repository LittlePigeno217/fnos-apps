<template>
  <section id="tab-settings" class="pane" :hidden="!active">
    <div class="tab-stack settings-stack">
      <div class="page-head page-head-settings">
        <div class="page-ident">
          <div class="page-ident-text">
            <span class="page-role">设置</span>
            <p class="page-desc">主题、通知与更新</p>
          </div>
        </div>
      </div>

      <div class="settings-layout">

        <div class="settings-groups">
          <div id="settingsGroupRun" class="settings-group ui-card">
            <header>通用</header>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">主题</div>
                <div class="setting-desc">即时生效</div>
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
                <div class="setting-desc">关闭后停止自动上传、签到与同步</div>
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
                <div class="setting-desc">默认 3667；外网播放需在路由器放行</div>
              </div>
              <div class="setting-control">
                <input
                  id="relayPortInput"
                  class="input mono input-port"
                  type="text"
                  placeholder="3667"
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
              <button id="runSaveBtn" class="btn" :class="{ primary: isDirty('settings') }" :disabled="busy.run" :aria-busy="busy.run ? 'true' : undefined" @click="onSaveRun">保存</button>
            </div>
          </div>

          <div id="settingsGroupNotify" class="settings-group ui-card">
            <header>通知</header>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">飞书通知</div>
                <div class="setting-desc">上传、签到、风控事件推送到飞书</div>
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
                <div class="setting-desc">已配置请留空</div>
              </div>
              <div class="setting-control setting-control-wide">
                <input
                  id="feishuWebhook"
                  class="input"
                  type="password"
                  placeholder="已配置请留空"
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
                <div class="setting-desc">需先开启飞书通知并填地址</div>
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
              <button id="appSaveBtn" class="btn" :class="{ primary: isDirty('notify') }" :disabled="busy.notify" :aria-busy="busy.notify ? 'true' : undefined" @click="onSaveNotify">保存</button>
            </div>
          </div>

          <div id="settingsGroupAbout" class="settings-group ui-card">
            <header>系统与更新</header>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">版本</div>
                <div class="setting-desc"><span id="appVersion">{{ settingsForm.appVersion }}</span></div>
              </div>
              <div class="setting-control hotfix-actions">
                <button
                  id="hotfixNotesBtn"
                  class="btn btn-sm"
                  title="查看更新内容"
                  @click="openHotfixNotes"
                >更新内容</button>
                <button
                  id="hotfixMiniBtn"
                  class="btn btn-sm"
                  title="检查并应用功能更新"
                  :disabled="hotfixState.btnDisabled"
                  @click="hotfixMiniClick"
                >{{ hotfixState.btnText }}</button>
              </div>
            </div>
            <div class="setting-row" :hidden="!hotfixState.statusVisible">
              <div class="setting-main">
                <div id="hotfixMiniStatus" class="setting-desc muted">{{ hotfixState.statusText }}</div>
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">热更后自动清理备份</div>
                <div class="setting-desc">清理过期备份与旧文件，只删备份，不动数据</div>
              </div>
              <div class="setting-control">
                <label class="switch" title="热更后自动清理备份">
                  <input id="cleanupAfterHotfix" type="checkbox" :checked="settingsForm.cleanupAfterHotfix" @change="onCleanupToggle" />
                  <span class="track"></span>
                </label>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
      <UpdateNotesDialog
        :open="hotfixNotesState.open"
        :versions="hotfixNotesState.versions"
        :from-version="hotfixNotesState.fromVersion"
        :to-version="hotfixNotesState.toVersion"
        :mode="hotfixNotesState.mode"
        :versions-between="hotfixNotesState.versionsBetween"
        :notes-url="hotfixNotesState.notesUrl"
        @update:open="hotfixNotesState.open = $event"
      />
  </section>
</template>

<script setup>
import { reactive, onMounted } from 'vue'
import ErrorBar from '../components/ErrorBar.vue'
import { THEME_PREFS, themePref, setThemePref } from '../composables/useTheme'
import UpdateNotesDialog from '../components/UpdateNotesDialog.vue'
import {
  settingsForm,
  hotfixState,
  hotfixNotesState,
  openHotfixNotes,
  showPendingWhatsNew,
  saveRunCfg,
  saveAppCfg,
  saveNotifyCfg,
  testNotify,
  toggleCleanupAfterHotfix,
  hotfixMiniClick,
} from '../composables/useSettings'
import { checkinNotify } from '../composables/useSignin'
import {
  isDirty,
  markDirty,
  fieldStatusColor,
  areaStatusText,
} from '../composables/useDirty'
import { fieldHints, validateField } from '../composables/useValidation'

defineProps({ active: { type: Boolean, default: false } })

onMounted(() => {
  showPendingWhatsNew()
})

const busy = reactive({ run: false, notify: false })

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

function onSaveRun() {
  return withBusy('run', () => saveRunCfg())
}
function onSaveNotify() {
  return withBusy('notify', () => saveNotifyCfg())
}

async function onCleanupToggle(ev) {
  const target = ev.target
  const on = target.checked === true
  await toggleCleanupAfterHotfix(on)
  target.checked = settingsForm.cleanupAfterHotfix
}
</script>