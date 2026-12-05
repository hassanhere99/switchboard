import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const fetchMock = vi.fn()

function respond(status: number, body: unknown = []) {
  return Promise.resolve(new Response(JSON.stringify(body), { status }))
}

// A server that only accepts one key.
function serverWithKey(valid: string) {
  fetchMock.mockImplementation((_url: string, init?: RequestInit) => {
    const sent = (init?.headers as Record<string, string>).authorization
    return sent === `Bearer ${valid}` ? respond(200) : respond(401, { detail: 'invalid or missing API key' })
  })
}

// The key state lives in module scope, so each test loads the app fresh, like a new tab.
async function load() {
  vi.resetModules()
  const [{ App }, api, auth] = await Promise.all([import('./App'), import('./api'), import('./auth')])
  return { App, api, auth }
}

describe('API key', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockReset()
    sessionStorage.clear()
  })
  afterEach(() => vi.unstubAllGlobals())

  it('prompts after a 401, keeps the key for the session and sends it on later requests', async () => {
    serverWithKey('good')
    const { App, api } = await load()
    render(<App />)
    await userEvent.type(await screen.findByLabelText('Key'), 'good')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))

    expect(await screen.findByRole('heading', { name: 'New ticket' })).toBeInTheDocument()
    expect(sessionStorage.getItem('switchboard.apiKey')).toBe('good')
    const lastRequest = fetchMock.mock.calls.at(-1)?.[1] as RequestInit
    expect(lastRequest.headers).toMatchObject({ authorization: 'Bearer good' })
    expect(api.runEventsUrl('r1')).toBe('/api/runs/r1/events?token=good')
  })

  it('asks again, with a message, when the stored key is rejected', async () => {
    serverWithKey('good')
    sessionStorage.setItem('switchboard.apiKey', 'bad')
    const { App } = await load()
    render(<App />)
    expect(await screen.findByRole('alert')).toHaveTextContent('not accepted')
    expect(sessionStorage.getItem('switchboard.apiKey')).toBeNull()
  })

  it('does not prompt when the server needs no key', async () => {
    fetchMock.mockImplementation(() => respond(200))
    const { App } = await load()
    render(<App />)
    expect(await screen.findByRole('heading', { name: 'New ticket' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Sign out' })).not.toBeInTheDocument()
  })

  it('signs out by forgetting the key', async () => {
    serverWithKey('good')
    sessionStorage.setItem('switchboard.apiKey', 'good')
    const { App, api } = await load()
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: 'Sign out' }))

    expect(await screen.findByLabelText('Key')).toBeInTheDocument()
    expect(sessionStorage.getItem('switchboard.apiKey')).toBeNull()
    expect(api.runEventsUrl('r1')).toBe('/api/runs/r1/events')
  })
})
