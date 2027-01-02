import { el } from './dom.js'
export function hierarchy(rows, parent, exclude) {
  const ids = new Set(rows.map((r) => r.id))
  const children = new Map()
  for (const row of rows) {
    const key = ids.has(row[parent]) ? row[parent] : null
    if (!children.has(key)) children.set(key, [])
    children.get(key).push(row)
  }
  const ordered = []
  function walk(id, depth) {
    for (const row of children.get(id) || []) {
      if (row.id === exclude) continue
      ordered.push([row, depth])
      walk(row.id, depth + 1)
    }
  }
  walk(null, 0)
  return ordered
}

export function detailEditor(container, columns, rows) {
  const box = el('fieldset')
  box.append(el('legend', '明细'))
  const lines = el('div')
  const add = el('button', '添加明细')
  add.type = 'button'
  function append(row) {
    const line = el('section', '', 'line')
    if (row.id != null) line.dataset.id = row.id
    for (const [name, column] of Object.entries(columns)) {
      const label = el('label', column.title)
      const input = el(column.type === 'boolean' ? 'select' : 'input')
      if (column.type === 'boolean') {
        if (column.nullable) input.add(new Option('无', ''))
        input.add(new Option('是', 'true'))
        input.add(new Option('否', 'false'))
      } else {
        input.type = column.type
        input.step = 'any'
      }
      input.dataset.column = name
      input.required = !column.nullable
      input.value = row[name] ?? input.value
      label.append(input)
      line.append(label)
    }
    const remove = el('button', '移除')
    remove.type = 'button'
    remove.onclick = () => line.remove()
    line.append(remove)
    lines.append(line)
  }
  for (const row of rows) append(row)
  add.onclick = () => append({})
  box.append(lines, add)
  container.append(box)
  return () =>
    Array.from(lines.children, (line) => {
      const item = line.dataset.id ? { id: line.dataset.id } : {}
      for (const field of line.querySelectorAll('[data-column]')) {
        item[field.dataset.column] = field.value === '' ? null : field.value
      }
      return item
    })
}


export function permissionTree(container, grants, selected, menus) {
  const groups = new Map()
  for (const permission of grants) {
    const [name, action] = permission.split(':')
    if (!groups.has(name)) {
      const group = el('fieldset')
      const menu = menus.find(m => m.code === name)
      group.append(el('legend', menu?.name || name))
      groups.set(name, group)
      container.append(group)
    }
    const label = el('label')
    const input = el('input')
    input.type = 'checkbox'
    input.name = 'permissions'
    input.value = permission
    input.checked = selected.includes(permission)
    const titles = {read:'查看',write:'编辑',delete:'删除',configure:'配置',status:'启停',run:'执行',revoke:'强制下线'}
    label.append(input, titles[action] || action)
    label.title = permission
    groups.get(name).append(label)
  }
}
