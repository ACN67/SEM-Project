<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { api, errorText } from '../api/client.js'
import KbWorkspace from '../components/KbWorkspace.vue'

const credential = ref('')
const authenticated = ref(false)
const busy = ref(true)
const error = ref('')
const controller = new AbortController()

async function authenticate(login) {
  busy.value = true
  error.value = ''
  try {
    if (login) {
      await api.adminLogin(credential.value)
      authenticated.value = true
    } else {
      authenticated.value = (await api.adminSession(controller.signal)).authenticated
    }
  } catch (cause) {
    error.value = cause.status === 401
      ? (cause.message?.includes('来源') ? cause.message : '管理员凭据无效，请核对后重试。')
      : errorText(cause)
  } finally {
    credential.value = ''
    busy.value = false
  }
}

function leave(expired) {
  authenticated.value = false
  error.value = expired ? '管理会话已失效，请重新登录。' : ''
}

onMounted(() => authenticate(false))
onUnmounted(() => controller.abort())
</script>

<template>
  <KbWorkspace v-if="authenticated" @leave="leave" />
  <form v-else class="panel kb-gate kb-stack" @submit.prevent="authenticate(true)">
    <h1>知识库管理</h1>
    <p class="muted">仅知识库管理员可在此维护权威资料。系统会自动检索已入库的资料，普通用户可直接<a href="#/new">新建报告</a>。</p>
    <label>管理员凭据<input v-model="credential" type="password" autocomplete="current-password" required :disabled="busy"></label>
    <p v-if="error" role="alert" class="notice danger">{{ error }}</p>
    <button class="button primary" :disabled="busy">{{ busy ? '正在验证会话…' : '登录' }}</button>
  </form>
</template>
