import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { decideApproval } from '../api'

export function ApprovalForm({ approvalId }: { approvalId: string }) {
  const queryClient = useQueryClient()
  const [reason, setReason] = useState('')
  const decide = useMutation({
    mutationFn: (approved: boolean) => decideApproval(approvalId, { approved, reason: reason.trim() }),
    onSettled: () => queryClient.invalidateQueries(),
  })
  const missingReason = reason.trim() === ''

  return (
    <form className="approval-form" onSubmit={(e) => e.preventDefault()}>
      <input
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        placeholder="Reason (required)"
        aria-label="Reason"
        required
      />
      <button type="button" className="primary" disabled={missingReason || decide.isPending} onClick={() => decide.mutate(true)}>
        Approve
      </button>
      <button type="button" className="danger" disabled={missingReason || decide.isPending} onClick={() => decide.mutate(false)}>
        Reject
      </button>
      {decide.isError && <p className="error-text">{decide.error.message}</p>}
    </form>
  )
}
