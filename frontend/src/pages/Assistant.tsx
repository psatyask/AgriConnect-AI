import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { ArrowUp, BarChart3, BookOpen, Check, CloudSun, Copy, History, ListChecks, Sprout, Store, Trash2, TrendingUp, X } from 'lucide-react'
import { useRegion } from '../context/RegionContext'
import { useLanguage } from '../context/LanguageContext'
import { useAuth } from '../context/AuthContext'
import { assistantStatus, decideAction, deleteSession, listSessions, loadSession, streamChat, type ChatAction, type ChatMessage, type InquiryDraft, type ListingDraft } from '../api/assistant'
import { ApiError } from '../api/client'
import { HeroPattern } from '../components/art/Decor'
import { Markdown } from '../components/assistant/Markdown'
import { btnPrimary } from '../components/ui'

const TOOL_KEYS = ['list_markets', 'get_prices', 'compare_markets', 'price_history', 'get_forecast', 'get_signal', 'list_signals', 'web_search', 'weather_current', 'weather_forecast', 'search_knowledge', 'draft_listing', 'find_listings', 'draft_inquiry']
const line = { borderColor: 'var(--border)' }

/** The assistant's face: a small leaf on forest green. */
function Avatar({ pulse = false }: { pulse?: boolean }) {
  return (
    <span aria-hidden className={`flex size-7 shrink-0 items-center justify-center rounded-full sm:size-8 ${pulse ? 'animate-pulse' : ''}`} style={{ background: 'var(--forest-surface)' }}>
      <Sprout size={17} color="#84cc16" />
    </span>
  )
}

/** The approval card: the exact draft, and two buttons. Nothing is saved until Approve. */
function DraftCard({ action, busy, onDecide }: { action: ChatAction; busy: boolean; onDecide: (approved: boolean) => void }) {
  const { t } = useTranslation()
  const unitName = (u: string) => t(`units.${u}`, { defaultValue: u })
  const money = (n: number | string, cur: string, u: string) => `${Number(n).toLocaleString()} ${cur} / ${unitName(u)}`
  const listingRows = (d: ListingDraft): [string, string][] => [
    [t('assistant.draft.crop'), d.commodity], [t('assistant.draft.quantity'), `${Number(d.quantity).toLocaleString()} ${unitName(d.unit)}`],
    [t('assistant.draft.price'), money(d.price, d.currency, d.unit)], [t('assistant.draft.place'), d.place || '-'],
  ]
  const inquiryRows = (d: InquiryDraft): [string, string][] => [
    [t('assistant.draft.listing'), `${d.listing.commodity}, ${d.listing.place || '-'}`], [t('assistant.draft.asking'), money(d.listing.price, d.listing.currency, d.listing.unit)],
    ...(d.offer_price != null ? [[t('assistant.draft.offer'), money(d.offer_price, d.listing.currency, d.listing.unit)] as [string, string]] : []),
  ]
  const offer = action.kind === 'send_inquiry'      // a buyer's message to a farmer; anything else is a farmer's listing
  const rows: [string, string][] = offer ? inquiryRows(action.draft as InquiryDraft) : listingRows(action.draft as ListingDraft)
  return (
    <div className="mt-3 max-w-md rounded-xl border p-4" style={{ borderColor: 'var(--color-brand)', background: 'var(--bg)' }} aria-label={t(offer ? 'assistant.draft.offerTitle' : 'assistant.draft.title')}>
      <div className="mb-3 flex items-center justify-between gap-3">
        <span className="flex items-center gap-2 font-display font-extrabold"><ListChecks size={18} aria-hidden style={{ color: 'var(--link)' }} />{t(offer ? 'assistant.draft.offerTitle' : 'assistant.draft.title')}</span>
        <span className="rounded-full border px-2.5 py-0.5 text-xs font-medium" style={line}>{t(`assistant.draft.${action.status}`)}</span>
      </div>
      <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1.5 text-sm">
        {rows.map(([k, v]) => <div key={k} className="contents"><dt style={{ color: 'var(--muted)' }}>{k}</dt><dd className="text-right font-medium">{v}</dd></div>)}
      </dl>
      {offer && <p className="mt-3 whitespace-pre-wrap rounded-lg border px-3 py-2 text-sm" style={line}>{(action.draft as InquiryDraft).message}</p>}
      {action.status === 'pending' && (
        <>
          <p className="mt-3 text-xs" style={{ color: 'var(--muted)' }}>{t(offer ? 'assistant.draft.offerNote' : 'assistant.draft.note')}</p>
          <div className="mt-3 flex gap-2">
            <button type="button" className={btnPrimary} disabled={busy} onClick={() => onDecide(true)}>{t(offer ? 'assistant.draft.approveOffer' : 'assistant.draft.approve')}</button>
            <button type="button" className="min-h-11 rounded-xl border px-4 text-sm font-semibold hover:bg-brand/10" style={line} disabled={busy} onClick={() => onDecide(false)}>{t('assistant.draft.reject')}</button>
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
  const [partial, setPartial] = useState('')   // the answer so far, while it is being written
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [text, setText] = useState('')
  const [listOpen, setListOpen] = useState(false)   // phones: the chat list is a panel over the chat, not a block below it
  const [copied, setCopied] = useState(-1)
  const end = useRef<HTMLDivElement>(null)
  useEffect(() => { end.current?.scrollIntoView?.({ block: 'end' }) }, [msgs, live])

  const reset = () => { setSid(null); setMsgs([]); setError(''); setLive([]); setListOpen(false) }
  useEffect(reset, [region.code])

  const send = useCallback(async (message: string) => {
    const m = message.trim()
    if (!m || busy) return
    setBusy(true); setError(''); setLive([]); setPartial(''); setText('')
    setMsgs((x) => [...x, { role: 'user', content: m }])
    await streamChat({ message: m, country: region.code, language: language.code, session_id: sid }, {
      onSession: setSid,
      onTool: (tool) => setLive((x) => [...x, tool.name]),
      onToken: (tok) => setPartial((x) => x + tok),
      onReset: () => setPartial(''),
      onAnswer: (a) => { setPartial(''); setMsgs((x) => [...x, { role: 'assistant', content: a.text, sources: a.sources, unverified: a.unverified, action: a.action }]) },
      onError: setError,
    }).catch(() => setError(t('assistant.failed')))
    setBusy(false); setLive([]); setPartial('')
    qc.invalidateQueries({ queryKey: ['assistant-sessions'] })
  }, [busy, region.code, language.code, sid, qc, t])

  const open = async (id: number) => { const s = await loadSession(id); setSid(id); setMsgs(s.messages); setError(''); setListOpen(false) }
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
  const copy = async (i: number, content: string) => {
    try { await navigator.clipboard.writeText(content); setCopied(i); setTimeout(() => setCopied(-1), 1500) } catch { /* clipboard blocked: nothing to do */ }
  }

  const firstName = (user?.name || '').split(' ')[0]
  const prompts: [typeof BarChart3, string, string][] = [
    [BarChart3, t('assistant.prompts.price'), t('assistant.q1')], [Store, t('assistant.prompts.compare'), t('assistant.q2')],
    [TrendingUp, t('assistant.prompts.forecast'), t('assistant.q3')], [BookOpen, t('assistant.prompts.guides'), t('assistant.q4')],
  ]

  const body = loading ? null : !user ? (
    <p className="p-6 text-sm">{t('assistant.signIn')} <Link className="underline" to="/login">{t('nav.login')}</Link></p>
  ) : status.data && !status.data.configured ? (
    <p className="m-6 rounded-xl border p-4 text-sm" style={line}>{t('assistant.notConfigured')}</p>
  ) : (
    <>
      <div className="flex-1 overflow-y-auto px-3 py-4 sm:px-6 sm:py-5" aria-live="polite">
        <div className="mx-auto flex min-h-full max-w-3xl flex-col gap-5">
          {msgs.length === 0 && (
            <div className="my-auto py-4">
              <h2 className="font-display text-xl font-extrabold sm:text-3xl">{firstName ? t('assistant.greeting', { name: firstName }) : t('assistant.greetingAnon')}</h2>
              <div className="mt-4 grid gap-2.5 sm:mt-6 sm:grid-cols-2 sm:gap-3">
                {prompts.map(([Icon, label, q]) => (
                  <button key={label} type="button" onClick={() => send(q)}
                    className="group flex items-start gap-3 rounded-xl border p-3 text-left sm:min-h-24 sm:p-4 transition-colors hover:border-brand hover:bg-brand/5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-lime" style={line}>
                    <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-brand/10" style={{ color: 'var(--link)' }}><Icon size={18} aria-hidden /></span>
                    <span><span className="block text-xs font-semibold" style={{ color: 'var(--muted)' }}>{label}</span><span className="mt-0.5 block text-sm font-medium">{q}</span></span>
                  </button>
                ))}
              </div>
              <p className="mt-4 text-xs sm:hidden" style={{ color: 'var(--muted)' }}>{t('assistant.limits')}</p>
            </div>
          )}
          {msgs.map((m, i) => m.role === 'user' ? (
            <div key={i} className="ml-auto w-fit max-w-[88%] whitespace-pre-wrap rounded-2xl rounded-br-md px-3.5 py-2.5 text-[15px] sm:max-w-[85%] sm:px-4 text-white" style={{ background: 'var(--forest-surface)' }}>{m.content}</div>
          ) : (
            <div key={i} className="flex gap-2.5 sm:gap-3">
              <Avatar />
              <div className="min-w-0 flex-1">
                <Markdown text={m.content} />
                {m.action && <DraftCard action={m.action} busy={deciding === m.action.id} onDecide={(ok) => decide(m.action!.id, ok)} />}
                {m.unverified && m.unverified.length > 0 && (
                  <p role="alert" className="mt-3 rounded-lg border px-3 py-2 text-xs" style={{ borderColor: 'var(--down)', color: 'var(--down)' }}>{t('assistant.unverified', { figures: m.unverified.join(', ') })}</p>
                )}
                {m.sources && m.sources.length > 0 && (
                  <div className="mt-3 flex flex-wrap items-center gap-1.5 text-xs" style={{ color: 'var(--muted)' }}>
                    <span className="font-medium">{t('assistant.sources')}</span>
                    {m.sources.map((s) => s.url && /^https?:\/\//.test(s.url)
                      ? <a key={s.url} href={s.url} target="_blank" rel="noopener noreferrer" className="max-w-full truncate rounded-full border px-2.5 py-0.5 underline-offset-2 hover:underline" style={{ ...line, color: 'var(--link)' }} title={s.url}>{s.source}</a>
                      : <span key={s.source} className="rounded-full border px-2.5 py-0.5" style={line}>{s.source}</span>)}
                  </div>
                )}
                <div className="mt-2 flex flex-wrap items-center gap-3 text-xs" style={{ color: 'var(--muted)' }}>
                  <button type="button" className="inline-flex min-h-8 items-center gap-1.5 rounded-md px-1.5 hover:bg-brand/10" onClick={() => copy(i, m.content)} aria-label={t('assistant.copy')}>
                    {copied === i ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}{copied === i ? t('assistant.copied') : t('assistant.copy')}
                  </button>
                  {m.tools && m.tools.length > 0 && <span>{t('assistant.lookedUp')}: {[...new Set(m.tools.map((x) => toolLabel(x.name)))].join(' · ')}</span>}
                </div>
              </div>
            </div>
          ))}
          {busy && (
            <div className="flex gap-2.5 sm:gap-3" role="status">
              <Avatar pulse />
              <div className="pt-1.5">
                <div className="mb-2 flex flex-wrap gap-1.5">
                  {live.map((n, i) => <span key={i} className="inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs" style={line}><Check size={12} aria-hidden style={{ color: 'var(--link)' }} />{toolLabel(n)}</span>)}
                </div>
                {partial && <Markdown text={partial} />}
                <span className="inline-flex items-center gap-1.5 text-sm" style={{ color: 'var(--muted)' }}><span className="dot" /><span className="dot" /><span className="dot" /><span className="ml-1">{t('assistant.working')}</span></span>
              </div>
            </div>
          )}
          {error && <p role="alert" className="text-sm" style={{ color: 'var(--down)' }}>{error}</p>}
          <div ref={end} />
        </div>
      </div>
      <div className="border-t px-3 pb-3 pt-2.5 sm:px-6 sm:pt-3" style={line}>
        <form className="mx-auto flex max-w-3xl items-center gap-2 rounded-2xl border py-1.5 pl-4 pr-1.5 focus-within:border-brand focus-within:ring-2 focus-within:ring-brand/20" style={{ ...line, background: 'var(--bg)' }}
          onSubmit={(e) => { e.preventDefault(); void send(text) }}>
          <input value={text} onChange={(e) => setText(e.target.value)} maxLength={1000} disabled={busy}
            className="min-h-10 min-w-0 flex-1 text-ellipsis bg-transparent text-base outline-none sm:text-[15px]"
            placeholder={t('pages.askPlaceholder')} aria-label={t('pages.askPlaceholder')} />
          <button className="flex size-10 items-center justify-center rounded-xl bg-brand text-white transition-opacity hover:opacity-90 disabled:opacity-40" disabled={busy || !text.trim()} aria-label={t('pages.send')}>
            <ArrowUp size={18} aria-hidden />
          </button>
        </form>
        <p className="mx-auto mt-2 hidden max-w-3xl text-center text-xs sm:block" style={{ color: 'var(--muted)' }}>{t('assistant.limits')}</p>
      </div>
    </>
  )

  const chatList = (
    <>
      <button type="button" className={`${btnPrimary} w-full`} onClick={reset}>+ {t('pages.newChat')}</button>
      <p className="mb-1 mt-4 px-2 text-xs font-semibold" style={{ color: 'var(--muted)' }}>{t('assistant.chats')}</p>
      <div className="max-h-[50vh] space-y-0.5 overflow-y-auto">
        {(sessions.data ?? []).length === 0 && <p className="px-2 py-2 text-xs" style={{ color: 'var(--muted)' }}>{t('assistant.noChats')}</p>}
        {(sessions.data ?? []).map((c) => (
          <div key={c.id} className={`group flex items-center gap-1 rounded-lg px-2 text-sm ${c.id === sid ? 'bg-brand/10 font-semibold' : 'hover:bg-brand/5'}`}>
            <button type="button" className="min-h-11 min-w-0 flex-1 truncate text-left" onClick={() => open(c.id)}>{c.title}</button>
            <button type="button" aria-label={t('assistant.delete', { title: c.title })} className="rounded p-2 opacity-50 hover:opacity-100 focus-visible:opacity-100 md:p-1.5 md:opacity-0 md:group-hover:opacity-70" onClick={() => remove(c.id)}><Trash2 size={14} aria-hidden /></button>
          </div>
        ))}
      </div>
    </>
  )

  const scope: [typeof BarChart3, string][] = [[BarChart3, t('assistant.scope.prices')], [TrendingUp, t('assistant.scope.forecasts')], [CloudSun, t('assistant.scope.weather')], [BookOpen, t('assistant.scope.guides')]]
  return (
    <main className="mx-auto grid max-w-6xl gap-5 px-3 py-3 sm:px-4 md:grid-cols-[250px_1fr] md:py-6">
      <aside className="hidden h-fit min-w-0 rounded-2xl border p-3 md:sticky md:top-36 md:block" style={{ background: 'var(--card)', ...line }}>{chatList}</aside>
      <section className="relative flex h-[calc(100dvh-11rem)] min-h-[440px] min-w-0 flex-col overflow-hidden rounded-2xl border shadow-sm md:h-[calc(100dvh-13rem)] md:min-h-[560px]" style={{ background: 'var(--card)', ...line }}>
        <header className="relative flex items-center gap-x-3 gap-y-2 px-3.5 py-3 text-white sm:flex-wrap sm:gap-x-4 sm:px-5 sm:py-4" style={{ background: 'var(--forest-surface)' }}>
          <HeroPattern />
          <span className="relative flex size-8 shrink-0 items-center justify-center rounded-full bg-white/10 sm:size-10"><Sprout size={20} color="#84cc16" aria-hidden /></span>
          <div className="relative min-w-0 flex-1">
            <h1 className="truncate font-display text-base font-extrabold leading-tight sm:text-lg">{t('assistant.title')}</h1>
            <p className="hidden text-xs text-white/70 sm:block">{t('assistant.subtitle')}</p>
          </div>
          <ul className="relative hidden flex-wrap gap-1.5 sm:flex">
            {scope.map(([Icon, label]) => <li key={label} className="inline-flex items-center gap-1 rounded-full bg-white/10 px-2.5 py-1 text-xs"><Icon size={12} aria-hidden />{label}</li>)}
            <li className="inline-flex items-center rounded-full border border-white/20 px-2.5 py-1 text-xs">{region.flag} {region.code} · {language.native}</li>
          </ul>
          <button type="button" className="relative inline-flex min-h-10 shrink-0 items-center gap-1.5 rounded-xl bg-white/10 px-3 text-sm font-medium hover:bg-white/20 md:hidden"
            aria-expanded={listOpen} aria-controls="chat-list-panel" onClick={() => setListOpen(!listOpen)}>
            {listOpen ? <X size={16} aria-hidden /> : <History size={16} aria-hidden />}{t('assistant.chats')}
          </button>
        </header>
        {listOpen && (
          <div id="chat-list-panel" className="absolute inset-x-0 bottom-0 top-[56px] z-20 overflow-y-auto p-3 md:hidden" style={{ background: 'var(--card)' }}>{chatList}</div>
        )}
        {body}
      </section>
    </main>
  )
}
