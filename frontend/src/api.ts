import { getApiKey, rejectApiKey } from './auth'

export type TicketStatus = 'open' | 'awaiting_approval' | 'escalated' | 'resolved' | 'failed'
export type RunStatus = 'queued' | 'running' | 'awaiting_approval' | 'succeeded' | 'failed'
export type ApprovalStatus = 'pending' | 'approved' | 'rejected'

export interface Customer {
  id: string
  email: string
  name: string
  plan: 'free' | 'pro' | 'enterprise'
}

export interface Message {
  id: string
  ticket_id: string
  role: 'customer' | 'agent' | 'system'
  content: string
  run_id: string | null
  created_at: string
}

export interface Run {
  id: string
  ticket_id: string
  status: RunStatus
  attempts: number
  error: string | null
  input_tokens: number
  output_tokens: number
  cost_usd: number
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface Ticket {
  id: string
  customer_id: string
  subject: string
  status: TicketStatus
  created_at: string
  updated_at: string
}

export interface TicketDetail extends Ticket {
  messages: Message[]
  latest_run: Run | null
}

export interface TicketCreate {
  customer_email: string
  subject: string
  message: string
}

export interface Approval {
  id: string
  run_id: string
  ticket_id: string
  action: string
  payload: Record<string, unknown>
  status: ApprovalStatus
  decision_reason: string | null
  decided_by: string | null
  decided_at: string | null
  created_at: string
}

export interface Decision {
  approved: boolean
  reason: string
}

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const key = getApiKey()
  const headers = {
    ...(init?.body ? { 'content-type': 'application/json' } : {}),
    ...(key ? { authorization: `Bearer ${key}` } : {}),
  }
  const response = await fetch(`/api${path}`, { ...init, headers })
  if (!response.ok) {
    if (response.status === 401) rejectApiKey(key)
    let detail = response.statusText
    try {
      const body: unknown = await response.json()
      if (typeof body === 'object' && body !== null && 'detail' in body) {
        detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
      }
    } catch {
      // Not a JSON error body (for example a proxy error page); keep the status text.
    }
    throw new ApiError(response.status, detail)
  }
  return (await response.json()) as T
}

const post = (body: unknown): RequestInit => ({ method: 'POST', body: JSON.stringify(body) })

export const listCustomers = () => request<Customer[]>('/customers')

export const listTickets = (status?: TicketStatus) =>
  request<Ticket[]>(`/tickets${status ? `?status=${status}` : ''}`)

export const getTicket = (id: string) => request<TicketDetail>(`/tickets/${id}`)

export const createTicket = (body: TicketCreate) =>
  request<{ ticket: Ticket; run: Run }>('/tickets', post(body))

export const addMessage = (ticketId: string, content: string) =>
  request<{ message: Message; run: Run }>(`/tickets/${ticketId}/messages`, post({ content }))

export const getRun = (id: string) => request<Run>(`/runs/${id}`)

export const listApprovals = (status?: ApprovalStatus) =>
  request<Approval[]>(`/approvals${status ? `?status=${status}` : ''}`)

export const decideApproval = (id: string, decision: Decision) =>
  request<Approval>(`/approvals/${id}/decision`, post(decision))

// EventSource cannot set headers, so the stream takes the key as a query parameter.
export const runEventsUrl = (runId: string) => {
  const key = getApiKey()
  return `/api/runs/${runId}/events${key ? `?token=${encodeURIComponent(key)}` : ''}`
}
