export async function encryptPassword(publicKey, password) {
  const rsa = await crypto.subtle.importKey(
    'spki',
    Uint8Array.from(atob(publicKey), (c) => c.charCodeAt(0)),
    { name: 'RSA-OAEP', hash: 'SHA-256' },
    false,
    ['wrapKey'],
  )
  const aes = await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, true, ['encrypt'])
  const iv = crypto.getRandomValues(new Uint8Array(12))
  const wrapped = await crypto.subtle.wrapKey('raw', aes, rsa, 'RSA-OAEP')
  const ciphertext = await crypto.subtle.encrypt(
    { name: 'AES-GCM', iv },
    aes,
    new TextEncoder().encode(password),
  )
  return [wrapped, iv, ciphertext]
    .map((v) => btoa(String.fromCharCode(...new Uint8Array(v))))
    .join('.')
}
