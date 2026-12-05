import { useState, type FormEvent } from 'react'
import { setApiKey } from '../auth'

export function KeyPrompt({ rejected, onKey }: { rejected: boolean; onKey: () => void }) {
  const [key, setKey] = useState('')

  const submit = (e: FormEvent) => {
    e.preventDefault()
    onKey()
    setApiKey(key.trim())
  }

  return (
    <main>
      <form className="panel stack key-prompt" onSubmit={submit}>
        <h2>API key</h2>
        <p className="muted">Enter the key for this Switchboard server. It is kept for this browser tab only.</p>
        {rejected && <p role="alert" className="error-text">That key was not accepted.</p>}
        <label>
          Key
          <input type="password" value={key} onChange={(e) => setKey(e.target.value)} autoFocus required />
        </label>
        <button type="submit" className="primary" disabled={!key.trim()}>
          Continue
        </button>
      </form>
    </main>
  )
}
