export type RunEventBody =
  | { type: 'run.started'; payload: { attempt: number } }
  | { type: 'run.resumed'; payload: { attempt: number } }
  | { type: 'agent.routed'; payload: { route: string; reason: string } }
  | { type: 'tool.called'; payload: { tool: string; args: Record<string, unknown>; tool_call_id: string } }
  | { type: 'tool.result'; payload: { tool: string; tool_call_id: string; ok: boolean; summary: string } }
  | { type: 'approval.requested'; payload: { approval_id: string; action: string; payload: Record<string, unknown> } }
  | { type: 'approval.decided'; payload: { approval_id: string; approved: boolean; reason: string } }
  | { type: 'message.created'; payload: { message_id: string; role: string } }
  | { type: 'run.completed'; payload: { status: string } }
  | { type: 'run.failed'; payload: { error: string } }

export type RunEvent = RunEventBody & { id: number; created_at: string }

export const TERMINAL_EVENTS: ReadonlySet<string> = new Set(['run.completed', 'run.failed'])
