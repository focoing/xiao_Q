const BASE = '/api'

export async function fetchHistory(sessionId) {
  const res = await fetch(`${BASE}/history/${sessionId}`)
  const data = await res.json()
  return data.messages
}

export async function clearHistory(sessionId) {
  await fetch(`${BASE}/history/${sessionId}`, { method: 'DELETE' })
}

export async function streamChat(sessionId, message, onChunk) {
  const res = await fetch(`${BASE}/chat`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sessionId, message }),
  })
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n\n')
    buffer = lines.pop()
    for (const line of lines) {
      if (!line.startsWith('data: ')) continue
      try {
        const payload = JSON.parse(line.slice(6))
        if (payload.done) return
        if (payload.content) onChunk(payload.content)
      } catch (e) {}
    }
  }
}
