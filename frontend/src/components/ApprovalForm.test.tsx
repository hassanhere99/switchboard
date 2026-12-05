import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../api'
import { ApprovalForm } from './ApprovalForm'

vi.mock('../api')

function renderForm() {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ApprovalForm approvalId="a1" />
    </QueryClientProvider>,
  )
}

describe('ApprovalForm', () => {
  beforeEach(() => {
    vi.mocked(api.decideApproval).mockReset()
  })

  it('cannot decide without a reason', async () => {
    renderForm()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Reason'), '   ')
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(api.decideApproval).not.toHaveBeenCalled()
  })

  it('sends the decision with the trimmed reason', async () => {
    vi.mocked(api.decideApproval).mockResolvedValue({} as api.Approval)
    renderForm()
    await userEvent.type(screen.getByLabelText('Reason'), ' within policy ')
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith('a1', { approved: true, reason: 'within policy' }))
  })

  it('can reject and shows an API error', async () => {
    vi.mocked(api.decideApproval).mockRejectedValue(new Error('approval not found or already decided'))
    renderForm()
    await userEvent.type(screen.getByLabelText('Reason'), 'too large')
    await userEvent.click(screen.getByRole('button', { name: 'Reject' }))
    expect(await screen.findByText('approval not found or already decided')).toBeInTheDocument()
    expect(api.decideApproval).toHaveBeenCalledWith('a1', { approved: false, reason: 'too large' })
  })
})
