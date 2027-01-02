import { api } from './api.js'
export async function sendFile(file, shared = false) {
  const size = 2 * 1024 * 1024
  if (file.size <= 5 * 1024 * 1024) {
    const data = new FormData()
    data.set('file', file)
    return api('files?shared=' + shared, 'POST', data)
  }
  const key = await api('files/parts', 'POST', { name: file.name, size: file.size, shared })
  for (let i = 0; i * size < file.size; i++) {
    const data = new FormData()
    data.set('file', file.slice(i * size, (i + 1) * size))
    await api('files/parts/' + key + '/' + i, 'PUT', data)
  }
  return api('files/parts/' + key + '/complete', 'POST', {})
}
