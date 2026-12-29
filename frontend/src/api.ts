export class SignedOut extends Error {}

export async function post(path: string, body: object = {}): Promise<void> {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (response.ok) return
  const { detail } = await response.json().catch(() => ({ detail: undefined }))
  const message = typeof detail === 'string' ? detail : `server error ${response.status}`
  throw response.status === 401 ? new SignedOut(message) : new Error(message)
}

export async function isSignedIn(): Promise<boolean> {
  const response = await fetch('/api/session')
  if (!response.ok) throw new Error(`server error ${response.status}`)
  return (await response.json()).authenticated
}
