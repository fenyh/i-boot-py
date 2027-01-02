let session = new AbortController()
export function invalidate() {
  session.abort()
  session = new AbortController()
}
export async function api(path, method = 'GET', data) {
  const { signal } = session
  const headers = {}
  if (sessionStorage.token) headers.Authorization = 'Bearer ' + sessionStorage.token
  const multipart = data instanceof FormData
  if (data && !multipart) headers['Content-Type'] = 'application/json'
  const res = await fetch('/api/' + path, {
    method, signal,
    headers,
    body: multipart ? data : JSON.stringify(data),
  })
  if (res.ok && res.headers.has('content-disposition')) return res.blob()
  const result = await res.json()
  signal.throwIfAborted()
  if (!res.ok) {
    if (res.status === 401 && path !== 'auth/login') window.dispatchEvent(new Event('expired'))
    const issue = result.data?.[0]
    throw new Error(
      issue?.field ? issue.field + ' · ' + issue.reason : result.msg + ' (' + result.code + ')',
    )
  }
  return result.data
}
