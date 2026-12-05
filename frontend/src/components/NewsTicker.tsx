import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Pause, Play } from 'lucide-react'
import { api } from '../api/client'
import { useLanguage } from '../context/LanguageContext'
import { useRegion } from '../context/RegionContext'
import { getDemo } from '../data/demo'

interface Headline { title: string; source: string; url: string; published: string | null }

/**
 * News ticker. Shows real headlines from the server (official feeds, see backend/app/news.py) when there are any for the country.
 * Otherwise it shows the demo headlines, clearly labelled as demo. Pauses on hover/focus and via the button;
 * reduced-motion users get a static, scrollable row.
 */
export default function NewsTicker() {
  const { t } = useTranslation()
  const { region } = useRegion()
  const { language } = useLanguage()
  const [paused, setPaused] = useState(false)
  const live = useQuery({ queryKey: ['news', region.code], queryFn: () => api<{ items: Headline[] }>(`/api/news?country=${region.code}`), staleTime: 10 * 60_000, retry: false })
  const real = live.data?.items ?? []
  const demo = getDemo(region.code)

  const day = (iso: string | null) => (iso ? new Intl.DateTimeFormat(language.code, { month: 'short', day: 'numeric' }).format(new Date(iso)) : '')
  const items = real.length
    ? real.map((n) => ({ text: `${n.title} — ${n.source}${n.published ? ` · ${day(n.published)}` : ''}`, url: n.url }))
    : (demo?.news ?? []).map((n) => ({ text: `${n.title} — ${n.source} · ${n.time}`, url: '' }))
  const seconds = Math.max(30, Math.round(items.reduce((sum, i) => sum + i.text.length, 0) / 9))   // about 9 characters a second, so long headlines stay readable
  const label = real.length ? t('news.label') : t('demo.news')

  return (
    <div className="sticky top-[57px] z-30 border-b bg-forest text-sm text-white" aria-label={label}>
      <div className="mx-auto flex max-w-6xl items-center gap-3 px-4 py-2">
        <span className="shrink-0 rounded-md bg-lime px-2 py-0.5 text-[11px] font-bold uppercase text-forest">
          {label} · {region.code}
        </span>
        <div className="ticker-viewport min-w-0 flex-1 overflow-hidden motion-reduce:overflow-x-auto" tabIndex={-1}>
          {items.length ? (
            <ul className="ticker-track flex w-max gap-10" data-paused={paused} style={{ animationDuration: `${seconds}s`, animationPlayState: paused ? 'paused' : undefined }}>
              {[...items, ...items].map((n, i) => (
                <li key={i} className="whitespace-nowrap" aria-hidden={i >= items.length}>
                  {n.url ? (
                    <a href={n.url} target="_blank" rel="noopener noreferrer" tabIndex={i >= items.length ? -1 : 0}
                      className="underline-offset-2 hover:underline focus-visible:underline">{n.text}</a>
                  ) : (
                    <a href="#" onClick={(e) => e.preventDefault()} tabIndex={i >= items.length ? -1 : 0}
                      className="underline-offset-2 hover:underline focus-visible:underline">{n.text}</a>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <span>{t('demo.notice')}</span>
          )}
        </div>
        <button className="flex min-h-9 min-w-9 shrink-0 items-center justify-center rounded-lg border border-white/30"
          onClick={() => setPaused(!paused)} aria-pressed={paused} aria-label={paused ? 'Resume news ticker' : 'Pause news ticker'}>
          {paused ? <Play size={14} aria-hidden /> : <Pause size={14} aria-hidden />}
        </button>
      </div>
    </div>
  )
}
