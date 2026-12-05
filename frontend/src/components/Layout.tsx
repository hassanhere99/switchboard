import { useQuery, useQueryClient } from '@tanstack/react-query'
import { NavLink, Outlet } from 'react-router'
import { listApprovals } from '../api'
import { getApiKey, signOut } from '../auth'

export function Layout() {
  const pending = useQuery({
    queryKey: ['approvals', 'pending'],
    queryFn: () => listApprovals('pending'),
    refetchInterval: 5000,
  })
  const count = pending.data?.length ?? 0
  const queryClient = useQueryClient()
  const leave = () => {
    signOut()
    queryClient.clear()
  }

  return (
    <>
      <header className="topbar">
        <span className="brand">Switchboard</span>
        <nav>
          <NavLink to="/tickets">Tickets</NavLink>
          <NavLink to="/approvals">
            Approvals
            {count > 0 && <span className="count" aria-label={`${count} pending`}>{count}</span>}
          </NavLink>
        </nav>
        {getApiKey() && (
          <button type="button" className="signout" onClick={leave}>
            Sign out
          </button>
        )}
      </header>
      <main>
        <Outlet />
      </main>
    </>
  )
}
