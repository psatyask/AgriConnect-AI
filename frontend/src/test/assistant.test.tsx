import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { AppProviders } from '../context/AppProviders'
import { Assistant } from '../pages/Assistant'

const ME = { id: '1', email: 'a@x.com', name: 'A', picture: null, role: 'farmer' }
const sse = (events: [string, unknown][]) => events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join('')

function mockApi(opts: { me?: unknown; configured?: boolean; chat?: string }) {
  const calls: { url: string; body?: string }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, body: init?.body as string | undefined })
    const json = (status: number, body: unknown) => ({ ok: status < 400, status, json: async () => body }) as Response
    if (url === '/api/auth/me') return opts.me ? json(200, opts.me) : json(401, {})
    if (url === '/api/config') return json(200, { googleClientId: null })
    if (url === '/api/assistant/status') return json(200, { configured: opts.configured ?? true, daily_limit: 60 })
    if (url === '/api/assistant/sessions') return json(200, [])
    if (url === '/api/assistant/chat') {
      const enc = new TextEncoder().encode(opts.chat ?? '')
      let sent = false
      return { ok: true, status: 200, body: { getReader: () => ({ read: async () => (sent ? { done: true, value: undefined } : ((sent = true), { done: false, value: enc })) }) } } as unknown as Response
    }
    return json(404, {})
  }))
  return calls
}
const page = () => render(<AppProviders><MemoryRouter><Assistant /></MemoryRouter></AppProviders>)

beforeEach(() => { window.localStorage.clear() })
afterEach(() => { vi.unstubAllGlobals() })

test('signed-out visitors are asked to sign in and no chat box is shown', async () => {
  mockApi({})
  page()
  expect(await screen.findByText(/sign in to use the assistant/i)).toBeInTheDocument()
  expect(screen.queryByRole('textbox')).toBeNull()
})

test('when the server has no model key it says so instead of showing a broken chat', async () => {
  mockApi({ me: ME, configured: false })
  page()
  expect(await screen.findByText(/not switched on for this server/i)).toBeInTheDocument()
  expect(screen.queryByRole('textbox')).toBeNull()
})

test('a question shows tool chips while working, then the answer with its source', async () => {
  const calls = mockApi({ me: ME, chat: sse([['session', { id: 7 }], ['tool', { name: 'compare_markets', input: {} }],
    ['answer', { text: 'Guntur is cheapest at 2,200 INR per quintal.', sources: [{ source: 'Agmarknet (Government of India)' }], unverified: [] }], ['done', {}]]) })
  page()
  await userEvent.type(await screen.findByRole('textbox'), 'cheapest tomato?{Enter}')
  expect(await screen.findByText(/Guntur is cheapest/)).toBeInTheDocument()
  expect(screen.getByText(/Agmarknet \(Government of India\)/)).toBeInTheDocument()
  expect(screen.queryByRole('alert')).toBeNull()
  const sent = JSON.parse(calls.find((c) => c.url === '/api/assistant/chat')!.body!)
  expect(sent).toMatchObject({ message: 'cheapest tomato?', country: 'IN', session_id: null })
})

test('figures the server could not match to data are flagged to the reader', async () => {
  mockApi({ me: ME, chat: sse([['answer', { text: 'It will hit 3,100.', sources: [], unverified: ['3,100'] }], ['done', {}]]) })
  page()
  await userEvent.type(await screen.findByRole('textbox'), 'price?{Enter}')
  expect(await screen.findByRole('alert')).toHaveTextContent('3,100')
})

test('a server error is shown and the box is usable again', async () => {
  mockApi({ me: ME, chat: sse([['error', { message: 'The assistant could not answer right now. Please try again.' }], ['done', {}]]) })
  page()
  await userEvent.type(await screen.findByRole('textbox'), 'hi there{Enter}')
  expect(await screen.findByRole('alert')).toHaveTextContent(/could not answer/)
  await waitFor(() => expect(screen.getByRole('textbox')).toBeEnabled())
})

const DRAFT = { id: 'a1', kind: 'create_listing', status: 'pending', listing_id: null, draft: { commodity: 'tomato', quantity: '500', unit: 'quintal', price: '2200', currency: 'INR', place: 'Guntur' } }

test('a draft listing shows an approval card, and approving sends the decision and adds the confirmation', async () => {
  const calls = mockApi({ me: ME, chat: sse([['answer', { text: 'I drafted this listing. Nothing is saved until you approve it.', sources: [], unverified: [], action: DRAFT }], ['done', {}]]) })
  const base = globalThis.fetch as unknown as (u: string, i?: RequestInit) => Promise<Response>
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/assistant/actions/a1/decide') {
      calls.push({ url, body: init?.body as string })
      return { ok: true, status: 200, json: async () => ({ status: 'approved', listing_id: 'L1', answer: 'Your listing is created.', sources: [], unverified: [] }) } as Response
    }
    return base(url, init)
  }))
  page()
  await userEvent.type(await screen.findByRole('textbox'), 'list my tomatoes{Enter}')
  expect(await screen.findByText('Draft listing')).toBeInTheDocument()
  expect(screen.getByText('Waiting for you')).toBeInTheDocument()
  expect(calls.some((c) => c.url.includes('/decide'))).toBe(false)         // nothing sent until a click
  await userEvent.click(screen.getByRole('button', { name: 'Approve listing' }))
  expect(await screen.findByText('Your listing is created.')).toBeInTheDocument()
  expect(screen.getByText('Approved')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Approve listing' })).toBeNull()
  expect(JSON.parse(calls.find((c) => c.url.includes('/decide'))!.body!)).toEqual({ approved: true })
})

test('an expired draft is marked expired and the reason is shown', async () => {
  mockApi({ me: ME, chat: sse([['answer', { text: 'Draft ready.', sources: [], unverified: [], action: DRAFT }], ['done', {}]]) })
  const base = globalThis.fetch as unknown as (u: string, i?: RequestInit) => Promise<Response>
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) =>
    url.includes('/decide') ? ({ ok: false, status: 410, json: async () => ({ detail: 'This draft expired. Ask the assistant again.' }) } as Response) : base(url, init)))
  page()
  await userEvent.type(await screen.findByRole('textbox'), 'list my tomatoes{Enter}')
  await userEvent.click(await screen.findByRole('button', { name: 'Reject' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(/expired/)
  expect(screen.getByText('Expired')).toBeInTheDocument()
})

test('the empty chat greets the user by first name and shows four prompt cards that send the question when clicked', async () => {
  const calls = mockApi({ me: ME, chat: sse([['answer', { text: 'ok', sources: [], unverified: [] }], ['done', {}]]) })
  page()
  expect(await screen.findByRole('heading', { name: 'Hi A, what would you like to know?' })).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: /How many days before harvest can raw manure be applied/ }))
  const sent = JSON.parse(calls.find((c) => c.url === '/api/assistant/chat')!.body!)
  expect(sent.message).toBe('How many days before harvest can raw manure be applied?')
})

test('answers are rendered as formatted text, not raw markdown symbols', async () => {
  mockApi({ me: ME, chat: sse([['answer', { text: 'It is **120 days** before harvest.\n\n- keep records\n- use compost', sources: [], unverified: [] }], ['done', {}]]) })
  page()
  await userEvent.type(await screen.findByRole('textbox'), 'manure?{Enter}')
  expect((await screen.findByText('120 days')).tagName).toBe('STRONG')
  expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(expect.arrayContaining(['keep records', 'use compost']))
  expect(screen.queryByText(/\*\*/)).toBeNull()
})

test('an answer can be copied and the button confirms it', async () => {
  const writeText = vi.fn(async () => {})
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
  mockApi({ me: ME, chat: sse([['answer', { text: 'Guntur is cheapest.', sources: [], unverified: [] }], ['done', {}]]) })
  page()
  await userEvent.type(await screen.findByRole('textbox'), 'cheapest?{Enter}')
  await userEvent.click(await screen.findByRole('button', { name: 'Copy answer' }))
  expect(writeText).toHaveBeenCalledWith('Guntur is cheapest.')
  expect(await screen.findByText('Copied')).toBeInTheDocument()
})

const OFFER = { id: 'o1', kind: 'send_inquiry', status: 'pending', listing_id: null, inquiry_id: null,
  draft: { listing_id: 'L1', message: 'Hello, I am interested in your tomatoes.', offer_price: 2100, listing: { commodity: 'tomato', place: 'Guntur', price: 2200, unit: 'quintal', currency: 'INR' } } }

test('an offer draft shows the listing, the asking price, the offer and the exact message, and sends nothing until approved', async () => {
  const calls = mockApi({ me: ME, chat: sse([['answer', { text: 'Your message is ready.', sources: [], unverified: [], action: OFFER }], ['done', {}]]) })
  page()
  await userEvent.type(await screen.findByRole('textbox'), 'message the guntur farmer{Enter}')
  expect(await screen.findByText('Message to farmer')).toBeInTheDocument()
  expect(screen.getByText('tomato, Guntur')).toBeInTheDocument()
  expect(screen.getByText('2,200 INR / quintal')).toBeInTheDocument()
  expect(screen.getByText('2,100 INR / quintal')).toBeInTheDocument()
  expect(screen.getByText('Hello, I am interested in your tomatoes.')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Send message' })).toBeInTheDocument()
  expect(calls.some((c) => c.url.includes('/decide'))).toBe(false)
})

test('words of the answer appear as they arrive and the checked answer replaces them', async () => {
  mockApi({ me: ME, chat: sse([['token', { text: 'Guntur reported ' }], ['answer', { text: 'Guntur reported 2,200 per quintal.', sources: [], unverified: [] }], ['done', {}]]) })
  page()
  await userEvent.type(await screen.findByRole('textbox'), 'tomato price{Enter}')
  expect(await screen.findByText('Guntur reported 2,200 per quintal.')).toBeInTheDocument()
  expect(screen.queryByText(/^Guntur reported $/)).toBeNull()      // the draft is gone, only the checked answer remains
})

test('web sources are links that open in a new tab, and non-web sources stay plain text', async () => {
  mockApi({ me: ME, chat: sse([['answer', { text: 'From the web.', sources: [{ source: 'Agmarknet' }, { source: 'Organic guide', url: 'https://example.org/a' }, { source: 'Bad', url: 'javascript:alert(1)' }], unverified: [] }], ['done', {}]]) })
  page()
  await userEvent.type(await screen.findByRole('textbox'), 'organic{Enter}')
  const link = await screen.findByRole('link', { name: 'Organic guide' })
  expect(link).toHaveAttribute('href', 'https://example.org/a')
  expect(link).toHaveAttribute('target', '_blank')
  expect(link.getAttribute('rel')).toContain('noopener')
  expect(screen.queryByRole('link', { name: 'Bad' })).toBeNull()
  expect(screen.getByText('Agmarknet').tagName).toBe('SPAN')
})
