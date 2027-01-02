export const $ = (selector) => document.querySelector(selector)
export const el = (tag, text = '', cls = '') => {
  const item = document.createElement(tag)
  item.textContent = text
  item.className = cls
  return item
}
