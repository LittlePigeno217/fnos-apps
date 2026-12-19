<template>
  <header class="topbar">
    <span class="page-crumb">115网盘助手</span>
    <span class="page-crumb-sep" aria-hidden="true">/</span>
    <h1 id="pageTitle" class="page-title">{{ TITLES[activeTab] }}</h1>
    <span class="grow"></span>
    <span id="statusCapsule" class="status-capsule" :hidden="capsule.hidden">
      <span id="capWatch" class="cap-seg cap-on" :hidden="capsule.watchHidden">{{ capsule.watchText }}</span>
      <span id="capUpload" class="cap-seg" :hidden="capsule.uploadHidden">{{ capsule.uploadText }}</span>
      <span id="capRisk" class="cap-seg cap-warn" :hidden="capsule.riskHidden">{{ capsule.riskText }}</span>
    </span>
    <div id="acctBox" ref="acctBox" class="acct">
      <button
        id="acctBtn"
        class="acct-btn"
        aria-haspopup="true"
        :aria-expanded="String(acctOpen)"
        :title="account.btnTitle"
        @click.stop="toggleAcctMenu"
      >
        <span id="acctAvatar" class="acct-avatar">{{ account.avatar }}</span>
        <span id="acctLabel" class="acct-label" :title="account.fullName">{{ account.label }}</span>
        <span
          id="acctCtBadge"
          class="badge neutral acct-ct"
          :hidden="!account.ctName"
          :title="account.ctHint"
        >{{ account.ctName }}</span>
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
  </header>
</template>

<script setup>
import { ref, onMounted, onUnmounted } from 'vue'
import { activeTab, TITLES } from '../composables/useAppState'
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
