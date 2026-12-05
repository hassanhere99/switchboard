import { useEffect, useState } from 'react'
import { runEventsUrl, type RunStatus } from './api'
import { TERMINAL_EVENTS, type RunEvent } from './events'

// A new connection replays the run's events from the start, so events are keyed by id. The server
// ends the stream when the run pauses or finishes, and EventSource would reconnect forever, so a
// stream is closed on a terminal event or shortly after the run stops being in progress. The delay
// lets a stream that was just superseded deliver the events emitted right before the change.
const CLOSE_DELAY_MS = 2000

export function useRunEvents(runId: string | undefined, status: RunStatus | undefined): RunEvent[] {
  const [state, setState] = useState<{ runId?: string; events: RunEvent[] }>({ events: [] })
  const active = status === 'queued' || status === 'running'

  useEffect(() => {
    if (!runId) return
    const source = new EventSource(runEventsUrl(runId))
    source.onmessage = (message: MessageEvent<string>) => {
      const event = { ...JSON.parse(message.data), id: Number(message.lastEventId) } as RunEvent
      setState((prev) => {
        const known = prev.runId === runId ? prev.events : []
        if (known.some((e) => e.id === event.id)) return prev
        return { runId, events: [...known, event].sort((a, b) => a.id - b.id) }
      })
      if (TERMINAL_EVENTS.has(event.type)) source.close()
    }
    const close = () => source.close()
    const idle = active ? undefined : window.setTimeout(close, CLOSE_DELAY_MS)
    return () => {
      window.clearTimeout(idle)
      window.setTimeout(close, CLOSE_DELAY_MS)
    }
  }, [runId, active])

  return state.runId === runId ? state.events : []
}
