import { labelOf } from '../format'

export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge badge-${status}`}>{labelOf(status)}</span>
}
