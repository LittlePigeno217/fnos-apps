<template>
  <div id="qrOverlay" class="qr-overlay" :hidden="!qrLogin.visible">
    <div class="qr-card" role="dialog" aria-modal="true" aria-label="115 扫码登录">
      <button class="qr-close" aria-label="关闭" @click="closeQr">✕</button>
      <h3>115 扫码登录</h3>
      <div id="qrMethods" class="qr-methods" role="group" aria-label="登录方式">
        <button
          v-for="m in methods"
          :key="m.ct"
          :data-ct="m.ct"
          :class="{ on: qrLogin.clientType === m.ct }"
          @click="selectQrMethod(m.ct)"
        >{{ m.label }}</button>
      </div>
      <div class="qr-box">
        <canvas id="qrCanvas" ref="canvasRef" width="248" height="248" :style="{ display: qrLogin.canvasVisible ? 'block' : 'none' }"></canvas>
        <div id="qrLoading" class="qr-loading" :style="{ display: qrLogin.loadingVisible ? 'block' : 'none' }">{{ qrLogin.loadingText }}</div>
      </div>
      <p id="qrErr" class="err" :hidden="!qrLogin.errText">{{ qrLogin.errText }}</p>
      <p id="qrHint" class="qr-hint muted">{{ qrLogin.hint }}</p>
      <div class="qr-foot">
        <button class="btn" @click="closeQr">取消</button>
        <button id="qrRefresh" class="btn" @click="fetchQr">刷新二维码</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { qrLogin, setQrCanvas, closeQr, fetchQr, selectQrMethod } from '../composables/useQrLogin'

const canvasRef = ref(null)
const methods = [
  { ct: 'alipaymini', label: '支付宝' },
  { ct: 'wechatmini', label: '微信' },
  { ct: '115android', label: '安卓' },
  { ct: '115ios', label: 'iOS' },
  { ct: 'web', label: '网页' },
  { ct: '115ipad', label: 'PAD' },
  { ct: 'tv', label: 'TV' },
]

onMounted(() => {
  setQrCanvas(canvasRef.value)
})
</script>
