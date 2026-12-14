<script setup>
import { nextTick, onMounted, ref } from 'vue'
import { clearHistory, fetchHistory, streamChat } from './api'

const sessionId = 'default'
const messages = ref([])
const input = ref('')
const sending = ref(false)
const listRef = ref(null)

onMounted(async () => {
  messages.value = await fetchHistory(sessionId)
})

async function send() {
  const text = input.value.trim()
  if (!text || sending.value) return
  input.value = ''
  sending.value = true
  messages.value.push({ role: 'user', content: text })
  messages.value.push({ role: 'assistant', content: '' })
  await nextTick()
  scrollToBottom()
  try {
    await streamChat(sessionId, text, (chunk) => {
      messages.value[messages.value.length - 1].content += chunk
      scrollToBottom()
    })
  } finally {
    sending.value = false
    scrollToBottom()
  }
}

async function resetChat() {
  if (!confirm('确定要清空所有聊天记录吗？')) return
  await clearHistory(sessionId)
  messages.value = []
}

function scrollToBottom() {
  const el = listRef.value
  if (el) el.scrollTop = el.scrollHeight
}
</script>

<template>
  <div class="chat-page">
    <header class="chat-header">
      <span class="avatar">Q</span>
      <span class="name">小Q</span>
      <button class="reset-btn" @click="resetChat">清空记录</button>
    </header>

    <div ref="listRef" class="chat-list">
      <div
        v-for="(msg, i) in messages"
        :key="i"
        class="bubble-row"
        :class="msg.role"
      >
        <div class="bubble">
          {{ msg.content }}
          <span v-if="msg.role === 'assistant' && !msg.content && sending" class="dots">
            ●●●
          </span>
        </div>
      </div>
    </div>

    <footer class="chat-input">
      <textarea
        v-model="input"
        placeholder="跟小Q说点什么..."
        rows="1"
        @keydown.enter.exact.prevent="send"
      ></textarea>
      <button :disabled="sending || !input.trim()" @click="send">发送</button>
    </footer>
  </div>
</template>

<style scoped>
.chat-page {
  max-width: 640px;
  height: 100%;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  background: rgba(255, 255, 255, 0.75);
  backdrop-filter: blur(10px);
}

.chat-header {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 18px;
  border-bottom: 1px solid rgba(0, 0, 0, 0.06);
}

.avatar {
  width: 38px;
  height: 38px;
  border-radius: 50%;
  background: linear-gradient(135deg, #7c9df1, #f18ca0);
  color: #fff;
  font-weight: bold;
  display: flex;
  align-items: center;
  justify-content: center;
}

.name {
  font-size: 17px;
  font-weight: 600;
  color: #333;
}

.reset-btn {
  margin-left: auto;
  border: none;
  background: transparent;
  color: #999;
  font-size: 13px;
  cursor: pointer;
}

.reset-btn:hover {
  color: #e57373;
}

.chat-list {
  flex: 1;
  overflow-y: auto;
  padding: 20px 16px;
}

.bubble-row {
  display: flex;
  margin-bottom: 14px;
}

.bubble-row.user {
  justify-content: flex-end;
}

.bubble {
  max-width: 78%;
  padding: 10px 14px;
  border-radius: 16px;
  font-size: 15px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.bubble-row.assistant .bubble {
  background: #fff;
  border-bottom-left-radius: 4px;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.08);
  color: #333;
}

.bubble-row.user .bubble {
  background: linear-gradient(135deg, #7c9df1, #6a8ef0);
  border-bottom-right-radius: 4px;
  color: #fff;
}

.dots {
  animation: blink 1s infinite;
  letter-spacing: 2px;
}

@keyframes blink {
  0%,
  100% {
    opacity: 0.3;
  }
  50% {
    opacity: 1;
  }
}

.chat-input {
  display: flex;
  gap: 10px;
  padding: 12px 16px;
  border-top: 1px solid rgba(0, 0, 0, 0.06);
}

.chat-input textarea {
  flex: 1;
  resize: none;
  border: none;
  outline: none;
  border-radius: 12px;
  padding: 10px 14px;
  font-size: 15px;
  font-family: inherit;
  background: #fff;
  box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.08);
}

.chat-input button {
  border: none;
  border-radius: 12px;
  padding: 0 22px;
  background: linear-gradient(135deg, #7c9df1, #6a8ef0);
  color: #fff;
  font-size: 15px;
  cursor: pointer;
}

.chat-input button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
