import type { Run } from './api'

export function formatMoney(cents: number, currency = 'USD'): string {
  return new Intl.NumberFormat('en-US', { style: 'currency', currency }).format(cents / 100)
}

export function formatTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export function shortId(id: string): string {
  return id.slice(0, 8)
}

export function labelOf(status: string): string {
  return status.replace('_', ' ')
}

export function formatDuration(startedAt: string, finishedAt: string): string {
  const ms = new Date(finishedAt).getTime() - new Date(startedAt).getTime()
  return ms < 1000 ? `${Math.max(ms, 0)} ms` : `${(ms / 1000).toFixed(1)} s`
}

export function formatRunStats(run: Run): string {
  const parts = [
    `${(run.input_tokens + run.output_tokens).toLocaleString('en-US')} tokens`,
    `$${run.cost_usd.toFixed(4)}`,
  ]
  if (run.started_at && run.finished_at) parts.push(formatDuration(run.started_at, run.finished_at))
  return parts.join(' · ')
}
