import { useSyncExternalStore } from 'react'

const STORAGE_KEY = 'switchboard.apiKey'

interface AuthState {
  key: string | null
  // Set once the API has answered 401 or the user signed out; shows the key prompt. Stays false
  // for a deployment without keys, which never answers 401.
  prompt: boolean
  rejected: boolean
}

let state: AuthState = { key: sessionStorage.getItem(STORAGE_KEY), prompt: false, rejected: false }
const listeners = new Set<() => void>()

function update(next: AuthState) {
  state = next
  listeners.forEach((listener) => listener())
}

export const getApiKey = () => state.key

export function setApiKey(key: string) {
  sessionStorage.setItem(STORAGE_KEY, key)
  update({ key, prompt: false, rejected: false })
}

export function signOut() {
  sessionStorage.removeItem(STORAGE_KEY)
  update({ key: null, prompt: true, rejected: false })
}

// `usedKey` is the key the failed request was sent with: a late 401 for an old key must not
// throw away a key the user has entered since.
export function rejectApiKey(usedKey: string | null) {
  if (usedKey !== state.key) return
  sessionStorage.removeItem(STORAGE_KEY)
  update({ key: null, prompt: true, rejected: usedKey !== null })
}

export function useAuth(): AuthState {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => state,
  )
}
