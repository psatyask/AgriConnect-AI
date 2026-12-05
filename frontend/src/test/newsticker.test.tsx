import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { AppProviders } from '../context/AppProviders'
import NewsTicker from '../components/NewsTicker'

const ITEMS = [
  { title: 'USDA announces program sign-up', source: 'USDA', url: 'https://www.usda.gov/a', published: '2026-12-03T15:00:00+00:00' },
  { title: 'Older release', source: 'USDA', url: 'https://www.usda.gov/b', published: null },
]

const show = (news: () => Response | Promise<Response>) => {
  window.localStorage.setItem('agri.country', 'US')
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.startsWith('/api/news')) return news()
    return { ok: false, status: 404, json: async () => ({}) } as Response
  }))
  render(<AppProviders><MemoryRouter><NewsTicker /></MemoryRouter></AppProviders>)
}

afterEach(() => { vi.unstubAllGlobals(); window.localStorage.clear() })

describe('news ticker', () => {
  it('shows real headlines as links that open in a new tab, labelled News and not Demo', async () => {
    show(() => ({ ok: true, status: 200, json: async () => ({ items: ITEMS }) }) as Response)
    const link = (await screen.findAllByRole('link', { name: /USDA announces program sign-up — USDA/ }))[0]
    expect(link).toHaveAttribute('href', 'https://www.usda.gov/a')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link.getAttribute('rel')).toContain('noopener')
    expect(link.textContent).toMatch(/Dec 3/)                      // the published day is shown
    expect(screen.getByText(/^News · US$/)).toBeInTheDocument()
    expect(screen.queryByText(/demo/i)).toBeNull()
  })

  it('falls back to the labelled demo headlines when the server has none or cannot be reached', async () => {
    show(() => ({ ok: true, status: 200, json: async () => ({ items: [] }) }) as Response)
    expect((await screen.findAllByText(/Demo headline/))[0]).toBeInTheDocument()
    expect(screen.getByText(/Demo news · US/)).toBeInTheDocument()
  })

  it('also falls back to demo when the request fails', async () => {
    show(() => { throw new Error('offline') })
    expect((await screen.findAllByText(/Demo headline/))[0]).toBeInTheDocument()
  })
})
