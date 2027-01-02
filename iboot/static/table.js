import { $, el } from './dom.js'
import { api } from './api.js'
import { hierarchy } from './form.js'

export function renderTable(rows, current, labels, guard, actions) {
  if (!rows.length)
    return $('#grid').replaceChildren(
      el(
        'div',
        current.id === 'assistant' ? '点击提问，按已授权的字段统计数据' : '暂无记录',
        'empty',
      ),
    )
  const table = el('table'),
    head = table.createTHead().insertRow(),
    body = table.createTBody()
  const fields = Object.keys(rows[0]).filter(f => !current.path.startsWith('catalog/') || f === 'id' || current.fields.includes(f))
  for (const f of fields) head.append(el('th', current.spec?.fields[f]?.title || labels[f] || f))
  if (current.id !== 'metrics') head.append(el('th', '操作'))
  const parent = fields.find((k) => current.spec?.fields[k]?.widget === 'tree')
  const ordered = parent ? hierarchy(rows, parent) : rows.map((row) => [row, 0])
  for (const [row, depth] of ordered) {
    const tr = body.insertRow()
    for (const f of fields) {
      const v = row[f],
        cell = tr.insertCell()
      cell.textContent =
        v === true
          ? '是'
          : v === false
            ? '否'
            : typeof v === 'object' && v
              ? JSON.stringify(v)
              : (v ?? '—')
      if (current.id === 'users' && ['last_login_at', 'suspended_until'].includes(f) && v)
        cell.textContent = new Date(v).toLocaleString()
      const spec = current.spec?.fields[f]
      if (spec?.options)
        cell.textContent =
          spec.options.find(([key]) => String(key) === String(v))?.[1] ?? cell.textContent
      if (['image', 'attachment'].includes(spec?.widget) && /^files\/\d+$/.test(v)) {
        const show = el('button', spec.widget === 'image' ? '预览' : '下载')
        show.onclick = guard(async () => {
          const blob = await api(current.path + '/' + row.id + '/attachment/' + f)
          const url = URL.createObjectURL(blob)
          if (spec.widget === 'image') {
            const img = el('img')
            img.src = url
            img.style.maxWidth = '180px'
            cell.replaceChildren(img)
          } else {
            const link = el('a')
            link.href = url
            link.download = 'attachment'
            link.click()
          }
          setTimeout(() => URL.revokeObjectURL(url), 30000)
        })
        cell.replaceChildren(show)
      }
      if (parent && f === fields[0]) {
        cell.style.paddingLeft = 14 + depth * 22 + 'px'
        if (depth) cell.prepend('↳ ')
      }
      if (f === 'details' && current.spec?.detail) cell.textContent = v + ' 条明细'
      cell.title = cell.textContent
    }
    if (current.id === 'metrics') continue
    const tools = tr.insertCell()
    const action = (title, fn, cls = '') => {
      const btn = el('button', title, cls)
      btn.onclick = guard(fn)
      tools.append(btn)
    }
    actions(row, action)
  }
  $('#grid').replaceChildren(table)
}
