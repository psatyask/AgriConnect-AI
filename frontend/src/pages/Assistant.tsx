import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { useRegion } from '../context/RegionContext'
import { useLanguage } from '../context/LanguageContext'
import { useAuth } from '../context/AuthContext'
import { getDemo } from '../data/demo'
import { assistantStatus, decideAction, deleteSession, listSessions, loadSession, streamChat, type ChatAction, type ChatMessage } from '../api/assistant'
import { ApiError } from '../api/client'
import { Card, DemoBadge, EmptyRegion, btnPrimary } from '../components/ui'

const TOOL_KEYS = ['list_markets', 'get_prices', 'compare_markets', 'price_history', 'get_forecast', 'get_signal', 'list_signals', 'web_search', 'weather_current', 'weather_forecast', 'search_knowledge', 'draft_listing']

/** The approval card: the exact draft, and two buttons. Nothing is saved until Approve. */
function DraftCard({ action, busy, onDecide }: { action: ChatAction; busy: boolean; onDecide: (approved: boolean) => void }) {
  const { t } = useTranslation()
  const d = action.draft
  const unit = t(`units.${d.unit}`, { defaultValue: d.unit })
  const rows: [string, string][] = [
    [t('assistant.draft.crop'), d.commodity], [t('assistant.draft.quantity'), `${Number(d.quantity).toLocaleString()} ${unit}`],
    [t('assistant.draft.price'), `${Number(d.price).toLocaleString()} ${d.currency} / ${unit}`], [t('assistant.draft.place'), d.place || '-'],
  ]
  return (
    <div className="mt-3 rounded-xl border p-3" style={{ borderColor: 'var(--border)' }} aria-label={t('assistant.draft.title')}>
      <div className="mb-2 flex items-center justify-between">
        <span className="font-medium">{t('assistant.draft.title')}</span>
        <span className="rounded-full border px-2 py-0.5 text-xs" style={{ borderColor: 'var(--border)' }}>{t(`assistant.draft.${action.status}`)}</span>
      </div>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        {rows.map(([k, v]) => <div key={k} className="contents"><dt style={{ color: 'var(--muted)' }}>{k}</dt><dd className="text-right">{v}</dd></div>)}
      </dl>
      {action.status === 'pending' && (
        <>
          <p className="mt-2 text-xs" style={{ color: 'var(--muted)' }}>{t('assistant.draft.note')}</p>
          <div className="mt-3 flex gap-2">
            <button type="button" className={btnPrimary} disabled={busy} onClick={() => onDecide(true)}>{t('assistant.draft.approve')}</button>
            <button type="button" className="rounded-xl border px-3 py-2 text-sm" style={{ borderColor: 'var(--border)' }} disabled={busy} onClick={() => onDecide(false)}>{t('assistant.draft.reject')}</button>
          </div>
        </>
      )}
    </div>
  )
}

export function Assistant() {
  const { t } = useTranslation()
  const { region } = useRegion()
  const { language } = useLanguage()
  const { user, loading } = useAuth()
  const qc = useQueryClient()
  const status = useQuery({ queryKey: ['assistant-status', user?.id], queryFn: assistantStatus, enabled: !!user, retry: false })
  const sessions = useQuery({ queryKey: ['assistant-sessions', user?.id], queryFn: listSessions, enabled: !!user, retry: false })
  const [sid, setSid] = useState<number | null>(null)
  const [msgs, setMsgs] = useState<ChatMessage[]>([])
  const [live, setLive] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [text, setText] = useState('')
  const end = useRef<HTMLDivElement>(null)
  useEffect(() => { end.current?.scrollIntoView?.({ block: 'end' }) }, [msgs, live])

  const reset = () => { setSid(null); setMsgs([]); setError(''); setLive([]) }
  useEffect(reset, [region.code])

  const send = useCallback(async (message: string) => {
    const m = message.trim()
    if (!m || busy) return
    setBusy(true); setError(''); setLive([]); setText('')
    setMsgs((x) => [...x, { role: 'user', content: m }])
    await streamChat({ message: m, country: region.code, language: language.code, session_id: sid }, {
      onSession: setSid,
      onTool: (tool) => setLive((x) => [...x, tool.name]),
      onAnswer: (a) => setMsgs((x) => [...x, { role: 'assistant', content: a.text, sources: a.sources, unverified: a.unverified, action: a.action }]),
      onError: setError,
    }).catch(() => setError(t('assistant.failed')))
    setBusy(false); setLive([])
    qc.invalidateQueries({ queryKey: ['assistant-sessions'] })
  }, [busy, region.code, language.code, sid, qc, t])

  const open = async (id: number) => { const s = await loadSession(id); setSid(id); setMsgs(s.messages); setError('') }
  const remove = async (id: number) => { await deleteSession(id); if (id === sid) reset(); qc.invalidateQueries({ queryKey: ['assistant-sessions'] }) }
  const [deciding, setDeciding] = useState('')
  /** Approve or reject a draft. The server writes only on approve; the answer it sends back is added to the chat. */
  const decide = async (actionId: string, approved: boolean) => {
    setDeciding(actionId); setError('')
    const mark = (status: ChatAction['status'], listing_id: string | null = null) =>
      setMsgs((x) => x.map((m) => (m.action?.id === actionId ? { ...m, action: { ...m.action, status, listing_id } } : m)))
    try {
      const r = await decideAction(actionId, approved)
      mark(r.status, r.listing_id)
      setMsgs((x) => [...x, { role: 'assistant', content: r.answer, sources: r.sources, unverified: r.unverified }])
    } catch (e) {
      if (e instanceof ApiError && e.status === 410) mark('expired')
      setError(e instanceof ApiError ? e.message : t('assistant.failed'))
    }
    setDeciding('')
  }
  const toolLabel = (n: string) => (TOOL_KEYS.includes(n) ? t(`assistant.tool.${n}`) : n)

  const body = loading ? null : !user ? (
    <p className="text-sm">{t('assistant.signIn')} <Link className="underline" to="/login">{t('nav.login')}</Link></p>
  ) : status.data && !status.data.configured ? (
    <p className="rounded-xl border p-4 text-sm" style={{ borderColor: 'var(--border)' }}>{t('assistant.notConfigured')}</p>
  ) : (
    <>
      <div className="flex-1 space-y-3 overflow-y-auto" aria-live="polite">
        {msgs.length === 0 && (
          <div className="space-y-3">
            <p className="text-sm" style={{ color: 'var(--muted)' }}>{t('assistant.intro')}</p>
            <div className="flex flex-wrap gap-2">
              {(['q1', 'q2', 'q3'] as const).map((k) => (
                <button key={k} type="button" onClick={() => send(t(`assistant.${k}`))} className="rounded-full border px-3 py-1 text-xs" style={{ borderColor: 'var(--border)' }}>{t(`assistant.${k}`)}</button>
              ))}
            </div>
          </div>
        )}
        {msgs.map((m, i) => m.role === 'user' ? (
          <div key={i} className="ml-auto w-fit max-w-[85%] rounded-2xl bg-forest px-4 py-3 text-sm text-white">{m.content}</div>
        ) : (
          <div key={i} className="max-w-[90%] rounded-2xl p-4 text-sm" style={{ background: 'var(--bg)' }}>
            <p className="whitespace-pre-wrap">{m.content}</p>
            {m.action && <DraftCard action={m.action} busy={deciding === m.action.id} onDecide={(ok) => decide(m.action!.id, ok)} />}
            {m.unverified && m.unverified.length > 0 && (
              <p role="alert" className="mt-2 text-xs" style={{ color: 'var(--down)' }}>{t('assistant.unverified', { figures: m.unverified.join(', ') })}</p>
            )}
            {m.sources && m.sources.length > 0 && <p className="mt-2 text-xs" style={{ color: 'var(--muted)' }}>{t('assistant.sources')}: {m.sources.map((s) => s.source).join('; ')}</p>}
          </div>
        ))}
        {busy && (
          <div className="max-w-[90%] rounded-2xl p-4 text-sm" style={{ background: 'var(--bg)' }}>
            {live.map((n, i) => <span key={i} className="mr-2 inline-block rounded-full border px-2 py-0.5 text-xs" style={{ borderColor: 'var(--border)' }}>{toolLabel(n)}</span>)}
            <span style={{ color: 'var(--muted)' }}>{t('assistant.working')}</span>
          </div>
        )}
        {error && <p role="alert" className="text-sm" style={{ color: 'var(--down)' }}>{error}</p>}
        <div ref={end} />
      </div>
      <p className="text-xs" style={{ color: 'var(--muted)' }}>{t('assistant.limits')}</p>
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void send(text) }}>
        <input value={text} onChange={(e) => setText(e.target.value)} maxLength={1000} disabled={busy}
          className="min-h-11 flex-1 rounded-xl border bg-transparent px-3 text-sm" style={{ borderColor: 'var(--border)' }}
          placeholder={t('pages.askPlaceholder')} aria-label={t('pages.askPlaceholder')} />
        <button className={btnPrimary} disabled={busy || !text.trim()}>{t('pages.send')}</button>
      </form>
    </>
  )

  return (
    <main className="mx-auto grid max-w-6xl gap-5 px-4 py-8 md:grid-cols-[240px_1fr]">
      <Card className="h-fit space-y-2">
        <button type="button" className={`${btnPrimary} w-full`} onClick={reset}>+ {t('pages.newChat')}</button>
        {(sessions.data ?? []).map((s) => (
          <div key={s.id} className={`flex items-center gap-1 rounded-lg px-3 py-2 text-sm ${s.id === sid ? 'bg-brand/10' : ''}`}>
            <button type="button" className="min-w-0 flex-1 truncate text-left" onClick={() => open(s.id)}>{s.title}</button>
            <button type="button" aria-label={t('assistant.delete', { title: s.title })} className="text-xs opacity-60" onClick={() => remove(s.id)}>✕</button>
          </div>
        ))}
      </Card>
      <Card className="flex min-h-[520px] flex-col gap-4">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="rounded-lg border px-2 py-1" style={{ borderColor: 'var(--border)' }}>{region.flag} {region.code}</span>
          <span className="rounded-lg border px-2 py-1" style={{ borderColor: 'var(--border)' }}>{language.native}</span>
        </div>
        {body}
      </Card>
    </main>
  )
}

export function Knowledge() {
  const { t } = useTranslation()
  const { region } = useRegion()
  const g = getDemo(region.code)?.graph
  const nodes = g ? [[g.disease, 'AFFECTED_BY'], [g.market, 'SOLD_AT'], [g.soil, 'SUITABLE_FOR'], [g.program, 'APPLIES_TO']] : []
  const pos = [[110, 70], [490, 70], [110, 270], [490, 270]]
  return (
    <main className="mx-auto max-w-6xl px-4 py-8">
      <div className="mb-5 flex items-center gap-3"><h1 className="font-display text-3xl font-extrabold">{t('nav.knowledge')}</h1><DemoBadge /></div>
      {g ? (
        <Card>
          <svg viewBox="0 0 600 340" className="w-full" role="img" aria-label={`${g.crop}: ${nodes.map((n) => n[0]).join(', ')}`}>
            {nodes.map(([name, rel], i) => (
              <g key={name}>
                <line x1="300" y1="170" x2={pos[i][0]} y2={pos[i][1]} stroke="currentColor" opacity=".4" />
                <text x={(300 + pos[i][0]) / 2} y={(170 + pos[i][1]) / 2 - 4} textAnchor="middle" fontSize="10" fill="currentColor" opacity=".7">{rel}</text>
                <circle cx={pos[i][0]} cy={pos[i][1]} r="38" fill="#1d4ed8" opacity=".85" />
                <text x={pos[i][0]} y={pos[i][1] + 4} textAnchor="middle" fontSize="11" fill="#fff">{name}</text>
              </g>
            ))}
            <circle cx="300" cy="170" r="46" fill="#15803d" /><text x="300" y="175" textAnchor="middle" fontSize="13" fill="#fff">{g.crop}</text>
          </svg>
          <p className="text-xs" style={{ color: 'var(--muted)' }}>Demo graph, not from the knowledge base. Real nodes will show sources, page numbers and confidence.</p>
        </Card>
      ) : <EmptyRegion />}
    </main>
  )
}
