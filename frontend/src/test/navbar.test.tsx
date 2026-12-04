import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { AppProviders } from '../context/AppProviders'
import Navbar from '../components/Navbar'

function mockMe(me: unknown) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const json = (status: number, body: unknown) => ({ ok: status < 400, status, json: async () => body }) as Response
    if (url === '/api/auth/me') return me ? json(200, me) : json(401, {})
    if (url === '/api/config') return json(200, { googleClientId: null })
    return json(404, {})
  }))
}
const page = () => render(<AppProviders><MemoryRouter><Navbar /></MemoryRouter></AppProviders>)

beforeEach(() => { window.localStorage.clear() })
afterEach(() => { vi.unstubAllGlobals() })

test('a signed-in farmer sees Dashboard in the main navigation, pointing at the farmer dashboard', async () => {
  mockMe({ id: '1', email: 'f@x.com', name: 'Farah', picture: null, role: 'farmer' })
  page()
  const link = await screen.findByRole('link', { name: 'Dashboard' })
  expect(link).toHaveAttribute('href', '/dashboard/farmer')
})

test('buyers and signed-out visitors do not get a Dashboard link in the main navigation', async () => {
  mockMe({ id: '2', email: 'b@x.com', name: 'Ben', picture: null, role: 'buyer' })
  page()
  await screen.findByText('Ben')
  expect(screen.queryByRole('link', { name: 'Dashboard' })).toBeNull()
})

test('signed-out visitors see no Dashboard link', async () => {
  mockMe(null)
  page()
  await screen.findAllByRole('link', { name: /sign in|log in|login/i })
  expect(screen.queryByRole('link', { name: 'Dashboard' })).toBeNull()
})

test('the Knowledge Explorer is gone from the navigation', async () => {
  mockMe(null)
  page()
  await screen.findByRole('link', { name: 'Marketplace' })
  expect(screen.queryByRole('link', { name: /knowledge/i })).toBeNull()
})
