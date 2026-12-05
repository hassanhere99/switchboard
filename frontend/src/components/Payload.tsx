import { formatMoney } from '../format'

function display(key: string, value: unknown): string {
  if (key.endsWith('_cents') && typeof value === 'number') return formatMoney(value)
  return typeof value === 'string' ? value : JSON.stringify(value)
}

export function Payload({ data }: { data: Record<string, unknown> }) {
  return (
    <dl className="payload">
      {Object.entries(data).map(([key, value]) => (
        <div key={key}>
          <dt>{key.replace(/_cents$/, '').replaceAll('_', ' ')}</dt>
          <dd className={key.endsWith('_id') || key.endsWith('_cents') ? 'mono' : undefined}>
            {display(key, value)}
          </dd>
        </div>
      ))}
    </dl>
  )
}
