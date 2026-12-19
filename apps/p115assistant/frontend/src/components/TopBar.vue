<template>
  <div class="topbar">
    <span class="grow"></span>
    <span id="statusCapsule" class="status-capsule" :hidden="capsule.hidden" aria-label="运行状态">
      <span id="capTask" class="cap-seg cap-task" :hidden="capsule.taskHidden">{{ capsule.taskText }}</span>
      <span id="capRisk" class="cap-seg cap-warn" :hidden="capsule.riskHidden">{{ capsule.riskText }}</span>
    </span>
    <div id="acctBox" ref="acctBox" class="acct">
      <button
        id="acctBtn"
        class="acct-btn"
        aria-haspopup="true"
        :aria-expanded="String(acctOpen)"
        :title="account.btnTitle"
        :aria-label="account.fullName || account.btnTitle"
        @click.stop="toggleAcctMenu"
      >
        <span id="acctAvatar" class="acct-avatar" aria-hidden="true">{{ account.avatar }}</span>
        <span id="acctLabel" class="acct-label" :title="account.fullName">{{ account.label }}</span>
        <span class="acct-caret" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>
        </span>
      </button>
      <div id="acctMenu" class="acct-menu" :hidden="!acctOpen">
        <div class="acct-head">
          <div id="acctName" class="acct-name" :title="account.fullName">{{ account.name }}</div>
          <div id="acctSub" class="acct-sub">{{ account.sub }}</div>
          <div id="acctClientLine" class="acct-sub" :hidden="!account.ctName" :title="account.ctHint">{{ account.ctLine }}</div>
        </div>
        <button class="acct-item" @click="onLogin">登录 / 切换账号</button>
        <button class="acct-item acct-danger" @click="onLogout">退出登录</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted } from 'vue'
import { capsule } from '../composables/useStatusCapsule'
import { account, acctLogout } from '../composables/useAuth'
import { openQr } from '../composables/useQrLogin'

const acctOpen = ref(false)
const acctBox = ref(null)

function toggleAcctMenu() {
  acctOpen.value = !acctOpen.value
}

function closeAcct() {
  acctOpen.value = false
}

function onLogin() {
  closeAcct()
  openQr()
}

async function onLogout() {
  closeAcct()
  await acctLogout()
}

function onDocClick(ev) {
  const box = acctBox.value
  if (box && !box.contains(ev.target)) closeAcct()
}

function onDocKeydown(ev) {
  if (ev.key === 'Escape') closeAcct()
}

onMounted(() => {
  document.addEventListener('click', onDocClick)
  document.addEventListener('keydown', onDocKeydown)
})
onUnmounted(() => {
  document.removeEventListener('click', onDocClick)
  document.removeEventListener('keydown', onDocKeydown)
})
</script>