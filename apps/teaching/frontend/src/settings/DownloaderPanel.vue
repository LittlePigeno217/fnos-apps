<script setup>
/**
 * 下载器配置 — 全部本地持有。
 *
 * 契约：
 *   GET    /api/downloaders/manage      列表（密码脱敏）
 *   POST   /api/downloaders             新增
 *   PUT    /api/downloaders/{id}        更新（缺省字段不改）
 *   DELETE /api/downloaders/{id}        删除
 *   POST   /api/downloaders/{id}/test   测试连通性（真登录一次）
 *
 * 为什么本地化
 * -----------
 * 之前 qB 的地址/账号/密码从 MP 的 PostgreSQL 读，移植给别人时对方必须
 * 装 MP + 装 bridge 插件才能用。搬到本地后，填个地址就能跑。
 */
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import Sheet from '../components/Sheet.vue'
import ConfirmDialog from '../components/ConfirmDialog.vue'

const loading = ref(true)
const list = ref([])
const saving = ref(false)
const testing = ref({})

const showEdit = ref(false)
const showDel = ref(false)
const delTarget = ref(null)
const deleting = ref(false)
const editing = ref(null)
const form = ref({})
const showPwd = ref(false)

onMounted(load)

async function load() {
  loading.value = true
  try {
    const d = await api.downloadersManage()
    list.value = d.downloaders || []
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}

const TYPE_LABEL = {
  qbittorrent: 'qBittorrent',
  transmission: 'Transmission',
}

const defaultOne = computed(() => list.value.find((d) => d.is_default))

function openCreate() {
  editing.value = null
  form.value = {
    name: '',
    type: 'qbittorrent',
    host: '',
    username: '',
    password: '',
    is_default: list.value.length === 0,
    enabled: true,
  }
  showPwd.value = false
  showEdit.value = true
}

function openEdit(d) {
  editing.value = d
  form.value = {
    name: d.name,
    type: d.type,
    host: d.host,
    username: d.username,
    password: '',       // 空 = 不改
    is_default: !!d.is_default,
    enabled: !!d.enabled,
  }
  showPwd.value = false
  showEdit.value = true
}

async function save() {
  const f = form.value
  if (!f.name.trim()) return toast('名称不能为空', 'err')
  if (!f.host.trim()) return toast('地址不能为空', 'err')

  const payload = {
    name: f.name.trim(),
    type: f.type,
    host: f.host.trim(),
    username: f.username.trim(),
    is_default: !!f.is_default,
    enabled: !!f.enabled,
  }
  // 密码留空表示不改，避免「改个名字把密码清空」
  if ((f.password || '').trim()) payload.password = f.password.trim()

  saving.value = true
  try {
    if (editing.value) {
      await api.downloaderUpdate(editing.value.id, payload)
      toast('已保存', 'ok')
    } else {
      await api.downloaderCreate(payload)
      toast('已新增', 'ok')
    }
    showEdit.value = false
    await load()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    saving.value = false
  }
}

function askRemove(d) {
  delTarget.value = d
  showDel.value = true
}

async function doRemove() {
  const d = delTarget.value
  if (!d) return
  deleting.value = true
  try {
    await api.downloaderDelete(d.id)
    toast('已删除', 'ok')
    showDel.value = false
    delTarget.value = null
    await load()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    deleting.value = false
  }
}

function cancelRemove() {
  showDel.value = false
  delTarget.value = null
}

async function test(d) {
  testing.value = { ...testing.value, [d.id]: true }
  try {
    const r = await api.downloaderTest(d.id)
    toast(r.version ? `连接成功（qB ${r.version}）` : '连接成功', 'ok')
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    testing.value = { ...testing.value, [d.id]: false }
  }
}
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <div class="stat-bar">
        <span>共 {{ list.length }} 个下载器</span>
        <span v-if="defaultOne" class="stat-on">默认：{{ defaultOne.name }}</span>
        <span v-else class="stat-warn">未设默认</span>
      </div>

      <div class="toolbar">
        <button class="add-btn" @click="openCreate">+ 新增下载器</button>
      </div>

      <div v-if="!list.length" class="empty">
        还没有下载器，点「+ 新增下载器」添加
      </div>

      <div v-else class="card">
        <div v-for="d in list" :key="d.id" class="dl-row">
          <div class="dl-main" @click="openEdit(d)">
            <div class="dl-name">
              {{ d.name }}
              <span class="dl-type">{{ TYPE_LABEL[d.type] || d.type }}</span>
              <span v-if="d.is_default" class="badge badge-def">默认</span>
              <span v-if="!d.enabled" class="badge badge-off">已停用</span>
            </div>
            <div class="dl-host">{{ d.host }}</div>
            <div class="dl-badges">
              <span class="badge" :class="d.has_password ? 'badge-ok' : 'badge-warn'">
                {{ d.has_password ? '密码已配置' : '未配置密码' }}
              </span>
              <span v-if="d.username" class="badge badge-user">{{ d.username }}</span>
            </div>
          </div>
          <div class="dl-actions">
            <button
              class="mini-btn"
              :disabled="testing[d.id]"
              @pointerdown.stop
              @pointerup.stop
              @click.stop="test(d)"
            >
              <span v-if="testing[d.id]" class="spin-xs" />
              {{ testing[d.id] ? '测试中' : '测试' }}
            </button>
            <button
              class="mini-btn is-danger"
              @pointerdown.stop
              @pointerup.stop
              @click.stop="askRemove(d)"
            >
              删除
            </button>
          </div>
        </div>
      </div>

      <div class="note">
        密码加密存储，界面只显示是否已配置。<br />
        「测试」会真登录一次，能验证地址和密码是否正确。
      </div>
    </template>

    <Sheet
      :model-value="showEdit"
      :title="editing ? '编辑下载器' : '新增下载器'"
      @update:model-value="showEdit = $event"
    >
      <div class="form">
        <label class="field">
          <span class="field-label">名称</span>
          <input v-model="form.name" class="input" placeholder="如：QB" />
        </label>

        <label class="field">
          <span class="field-label">类型</span>
          <select v-model="form.type" class="input">
            <option value="qbittorrent">qBittorrent</option>
            <option value="transmission">Transmission</option>
          </select>
        </label>

        <label class="field">
          <span class="field-label">地址</span>
          <input v-model="form.host" class="input" placeholder="http://192.168.1.100:8085" />
        </label>

        <label class="field">
          <span class="field-label">用户名</span>
          <input v-model="form.username" class="input" placeholder="admin" />
        </label>

        <label class="field">
          <span class="field-label">密码</span>
          <div class="secret-wrap">
            <input
              v-model="form.password"
              class="input"
              :type="showPwd ? 'text' : 'password'"
              :placeholder="editing?.has_password ? '已配置，留空不改' : '未配置'"
            />
            <button class="eye" @click="showPwd = !showPwd">
              {{ showPwd ? '隐藏' : '显示' }}
            </button>
          </div>
        </label>

        <div class="switches">
          <label class="switch-row">
            <input v-model="form.is_default" type="checkbox" />
            <span>设为默认下载器</span>
          </label>
          <label class="switch-row">
            <input v-model="form.enabled" type="checkbox" />
            <span>启用</span>
          </label>
        </div>
      </div>

      <div class="sheet-actions">
        <button class="btn btn-ghost" @click="showEdit = false">取消</button>
        <button class="btn btn-primary" :disabled="saving" @click="save">
          <span v-if="saving" class="dl-spin" />
          {{ saving ? '保存中…' : '保存设置' }}
        </button>
      </div>
    </Sheet>

    <ConfirmDialog
      :model-value="showDel"
      title="删除下载器"
      :message="delTarget ? `确定删除「${delTarget.name}」？` : ''"
      detail="删除后该下载器配置将从本机移除，此操作不可撤销。"
      confirm-text="删除"
      danger
      :loading="deleting"
      @update:model-value="showDel = $event"
      @confirm="doRemove"
      @cancel="cancelRemove"
    />
  </div>
</template>

<style scoped>
.panel {
  padding: 4px 0 24px;
}

.stat-bar {
  display: flex;
  justify-content: space-between;
  padding: 0 4px 10px;
  font-size: var(--fs-footnote);
  color: var(--tx-3);
}
.stat-on {
  color: var(--ok);
  font-weight: 600;
}
.stat-warn {
  color: var(--warn, #ff9f0a);
  font-weight: 600;
}

.toolbar {
  margin-bottom: 10px;
}
.add-btn {
  width: 100%;
  min-height: 42px;
  border-radius: var(--r-m);
  background: var(--ac);
  color: #fff;
  font-size: var(--fs-callout);
  font-weight: 600;
  border: none;
}

.empty {
  padding: 28px 16px;
  text-align: center;
  color: var(--tx-4);
  font-size: var(--fs-footnote);
}

.card {
  background: var(--bg-2);
  border-radius: var(--r-l);
  overflow: hidden;
}

.dl-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 14px;
  border-bottom: 1px solid var(--bd);
}
.dl-row:last-child {
  border-bottom: none;
}

.dl-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
  cursor: pointer;
}

.dl-name {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--tx-1);
  flex-wrap: wrap;
}

.dl-type {
  font-size: var(--fs-caption2);
  font-weight: 500;
  color: var(--ac-2);
  background: var(--ac-dim);
  padding: 1px 6px;
  border-radius: var(--r-full);
  white-space: nowrap;
}

.dl-host {
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dl-badges {
  display: flex;
  gap: 6px;
  margin-top: 3px;
  flex-wrap: wrap;
}
.badge {
  font-size: var(--fs-caption2);
  padding: 1px 6px;
  border-radius: var(--r-full);
}
.badge-ok {
  color: var(--ok);
  background: rgba(48, 209, 88, 0.14);
}
.badge-warn {
  color: var(--warn, #ff9f0a);
  background: rgba(255, 159, 10, 0.14);
}
.badge-def {
  color: var(--ac-2);
  background: var(--ac-dim);
}
.badge-off {
  color: var(--tx-4);
  background: rgba(255, 255, 255, 0.06);
}
.badge-user {
  color: var(--tx-3);
  background: rgba(255, 255, 255, 0.06);
}

.dl-actions {
  display: flex;
  flex-direction: column;
  gap: 5px;
  flex: none;
}
.mini-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-width: 52px;
  min-height: 30px;
  padding: 0 8px;
  border-radius: var(--r-s);
  font-size: var(--fs-caption2);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  white-space: nowrap;
}
.mini-btn.is-danger {
  color: var(--err);
  border-color: rgba(255, 69, 58, 0.3);
}
.mini-btn:disabled {
  opacity: 0.6;
}

.spin-xs {
  width: 9px;
  height: 9px;
  border: 1.2px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: sp 0.7s linear infinite;
}
@keyframes sp {
  to {
    transform: rotate(360deg);
  }
}

.note {
  margin-top: 14px;
  padding: 11px 13px;
  border-radius: var(--r-m);
  background: var(--bg-2);
  font-size: var(--fs-caption1);
  line-height: 1.55;
  color: var(--tx-3);
}
.note b {
  color: var(--tx-2);
}

.form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.field-label {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.input {
  width: 100%;
  min-height: var(--touch-min, 44px);
  padding: 0 12px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: var(--bg-2);
  color: var(--tx-1);
  font-size: var(--fs-body);
  box-sizing: border-box;
}
.input:focus {
  outline: none;
  border-color: var(--ac);
}

.secret-wrap {
  display: flex;
  gap: 6px;
}
.secret-wrap .input {
  flex: 1;
  min-width: 0;
}
.eye {
  flex: none;
  padding: 0 10px;
  min-height: var(--touch-min, 44px);
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  font-size: var(--fs-caption1);
  white-space: nowrap;
}

.switches {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 4px;
}
.switch-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-callout);
  color: var(--tx-2);
}
.switch-row input {
  width: 18px;
  height: 18px;
}

.sheet-actions {
  display: flex;
  gap: 10px;
  margin-top: 18px;
}
.sheet-actions .btn {
  flex: 1;
  min-height: var(--touch-min, 44px);
}

.dl-spin {
  width: 11px;
  height: 11px;
  flex: none;
  border: 1.5px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: sp 0.7s linear infinite;
}
</style>
