import { api } from './client'

export interface ToolUse { name: string; input: Record<string, unknown> }
export interface ListingDraft { commodity: string; quantity: string | number; unit: string; price: string | number; currency: string; place: string; variety?: string }
export interface InquiryDraft { listing_id: string; message: string; offer_price: number | null; listing: { commodity: string; place: string; price: number; unit: string; currency: string } }
/** A draft the assistant prepared. Nothing is saved until the user approves it. */
export interface ChatAction { id: string; kind: string; status: 'pending' | 'approved' | 'rejected' | 'expired'; draft: ListingDraft | InquiryDraft; listing_id: string | null }
export interface ChatMessage { role: 'user' | 'assistant'; content: string; tools?: ToolUse[] | null; sources?: { source: string; url?: string }[] | null; unverified?: string[] | null; action?: ChatAction | null }
export interface SessionRow { id: number; title: string; country: string; updated_at: string }

export const assistantStatus = () => api<{ configured: boolean; daily_limit: number }>('/api/assistant/status')
export const listSessions = () => api<SessionRow[]>('/api/assistant/sessions')
export const loadSession = (id: number) => api<{ id: number; title: string; messages: ChatMessage[] }>(`/api/assistant/sessions/${id}`)
export const decideAction = (id: string, approved: boolean) =>
  api<{ status: 'approved' | 'rejected'; listing_id: string | null; answer: string; sources: { source: string; url?: string }[]; unverified: string[] }>(
    `/api/assistant/actions/${id}/decide`, { method: 'POST', body: JSON.stringify({ approved }) })
export const deleteSession = (id: number) => api<void>(`/api/assistant/sessions/${id}`, { method: 'DELETE' })

export interface StreamHandlers {
  onSession: (id: number) => void
  onTool: (t: ToolUse) => void
  onToken: (text: string) => void   // the safe start of the answer, before it has been fully checked
  onReset: () => void               // the first draft is being redone: drop what was shown
  onAnswer: (a: { text: string; sources: { source: string; url?: string }[]; unverified: string[]; action?: ChatAction | null }) => void
  onError: (message: string) => void
}

/** POST then read the server-sent events by hand (EventSource cannot POST). */
export async function streamChat(body: { message: string; country: string; language: string; session_id: number | null }, h: StreamHandlers) {
  const res = await fetch('/api/assistant/chat', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  if (!res.ok || !res.body) {
    const d = await res.json().catch(() => ({}))
    h.onError(typeof d?.detail === 'string' ? d.detail : 'Something went wrong')
    return
  }
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += dec.decode(value, { stream: true })
    let i: number
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, i)
      buf = buf.slice(i + 2)
      const ev = /^event: (.*)$/m.exec(block)?.[1]
      const data = /^data: (.*)$/m.exec(block)?.[1]
      if (!ev || !data) continue
      const d = JSON.parse(data)
      if (ev === 'session') h.onSession(d.id)
      else if (ev === 'tool') h.onTool(d)
      else if (ev === 'token') h.onToken(d.text)
      else if (ev === 'reset') h.onReset()
      else if (ev === 'answer') h.onAnswer(d)
      else if (ev === 'error') h.onError(d.message)
    }
  }
}
