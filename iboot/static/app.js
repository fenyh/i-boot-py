const $ = (selector) => document.querySelector(selector)
const el = (tag, text = '', cls = '') => {
  const item = document.createElement(tag)
  item.textContent = text
  item.className = cls
  return item
}
const questions = []
let timer,
  current,
  page,
  puzzle,
  profile,
  pages,
  serial = 0
const notify = (message) => {
  clearTimeout(timer)
  $('#toast').textContent = message
  $('#toast').hidden = false
  timer = setTimeout(() => ($('#toast').hidden = true), 4000)
}
const guard =
  (fn) =>
  async (...args) => {
    try {
      await fn(...args)
    } catch (e) {
      notify(e.message)
    }
  }
async function api(path, method = 'GET', data) {
  const headers = {}
  if (sessionStorage.token) headers.Authorization = 'Bearer ' + sessionStorage.token
  const multipart = data instanceof FormData
  if (data && !multipart) headers['Content-Type'] = 'application/json'
  const res = await fetch('/api/' + path, {
    method,
    headers,
    body: multipart ? data : JSON.stringify(data),
  })
  if (res.ok && res.headers.has('content-disposition')) return res.blob()
  const result = await res.json()
  if (!res.ok) {
    if (res.status === 401 && path !== 'auth/login') await signOut()
    const issue = result.data?.[0]
    throw new Error(
      issue?.field ? issue.field + ' · ' + issue.reason : result.msg + ' (' + result.code + ')',
    )
  }
  return result.data
}
async function encryptPassword(publicKey, password) {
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

async function challenge() {
  puzzle = await api('auth/captcha?graphic=true')
  $('#puzzle').hidden = !puzzle
  $('#puzzle span').textContent = puzzle?.question || ''
  if (puzzle?.image) {
    const img = el('img')
    img.src = puzzle.image
    img.alt = puzzle.question
    img.title = '点击刷新'
    img.onclick = guard(challenge)
    $('#puzzle span').replaceChildren(img)
  }
  $('#puzzle input').value = ''
}
async function signOut() {
  clearAssistant()
  sessionStorage.removeItem('token')
  $('dialog').close()
  $('main').hidden = true
  $('#login').hidden = false
  $('#credentials').reset()
  $('#grid').replaceChildren()
  await challenge()
}
$('#credentials').onsubmit = async (e) => {
  e.preventDefault()
  const body = Object.fromEntries(new FormData(e.target))
  if (puzzle) body.challenge = puzzle.key
  else delete body.answer
  try {
    const publicKey = await api('auth/key')
    if (publicKey) body.password = await encryptPassword(publicKey, body.password)
    sessionStorage.token = (await api('auth/login', 'POST', body)).access_token
    $('#credentials output').textContent = ''
    e.target.reset()
    await start()
  } catch (err) {
    $('#credentials output').textContent = err.message
    await challenge()
  }
}
$('#logout').onclick = guard(async () => {
  try {
    await api('auth/logout', 'POST')
  } finally {
    await signOut()
  }
})
$('#toggle').onclick = () => $('aside').classList.toggle('open')
$('article').addEventListener('click', (e) => {
  if (e.target.id !== 'toggle') $('aside').classList.remove('open')
})
const labels = {
  id: '编号',
  sku: 'SKU',
  name: '名称',
  price: '价格',
  role: '主角色',
  additional_roles: '附加角色',
  suspended_until: '停用至（本地时间）',
  username: '账号',
  user_id: '用户编号',
  enabled: '启用',
  password: '密码',
  department_id: '部门',
  post_id: '岗位',
  parent_id: '上级',
  permissions: '权限',
  value: '内容',
  code: '编码',
  position: '排序',
  created: '时间',
  action: '操作',
  trace: '追踪 ID',
  status: '状态码',
  expires_at: '过期时间',
  size: '字节',
  owner: '上传人',
  cron: 'Cron (UTC)',
  description: '说明',
  parameter: '参数',
  started: '开始时间',
  success: '成功',
  result: '结果',
  resource: '资源地址',
  mode: '模式',
  requests: '次数',
  seconds: '窗口秒数',
  file: '文件',
  question: '问题',
  key: 'API Key',
  group: '分组',
}
const can = (name, action = 'read') => profile.permissions.includes(name + ':' + action)
async function start() {
  profile = await api('auth/me')
  const options = await api('console')
  $('#account').textContent = profile.username + ' · ' + profile.role
  pages = []
  const add = (id, title, fields = '', extra = {}) => {
    const permission = extra.permission || id
    const menu = options.menus.find((m) => m.code === id)
    if (menu && !menu.enabled && id !== 'menus') return
    if (menu) title = menu.name
    if (can(permission))
      pages.push({
        id,
        rank: menu ? options.menus.indexOf(menu) : Infinity,
        title,
        fields: fields.split(' ').filter(Boolean),
        write: can(permission, 'write'),
        path: id,
        ...extra,
      })
  }
  if (options.products) add('product', '商品管理', 'sku name price', { path: 'products' })
  for (const item of options.business)
    add(item.id, item.title, Object.keys(item.fields).join(' '), {
      path: 'business/' + item.id,
      spec: item,
    })
  add(
    'users',
    '用户管理',
    'username password role additional_roles suspended_until department_id post_id enabled',
  )
  add('roles', '角色授权', 'name permissions', { upsert: true, flat: true })
  const catalogs = {
    menus: '菜单管理',
    departments: '部门管理',
    posts: '岗位管理',
    areas: '区域管理',
    dictionaries: '字典类型',
    entries: '字典数据',
    parameters: '系统参数',
    notices: '通知公告',
  }
  for (const [id, title] of Object.entries(catalogs)) {
    const parent = ['menus', 'departments', 'areas', 'entries'].includes(id)
    add(id, title, 'code name value ' + (parent ? 'parent_id ' : '') + 'position enabled', {
      path: 'catalog/' + id,
    })
  }
  if (options.upload) add('files', '文件管理', 'file', { upload: true })
  if (options.assistant) add('assistant', 'AI 助手', 'question key', { write: true, flat: true })
  const ops = pages.length
  add('sessions', '在线会话', '', { flat: true })
  add('audit', '操作日志')
  add('login', '登录日志', '', { permission: 'audit', path: 'audit', filter: '/auth/login' })
  add('jobs', '定时任务', 'cron description parameter enabled', { flat: true, noCreate: true })
  add('runs', '执行记录', '', { path: 'jobs/runs', permission: 'jobs', write: false })
  if (options.rules)
    add('rules', '流控与热点', 'resource mode requests seconds enabled', {
      flat: true,
      upsert: true,
    })
  const byRank = (a, b) => a.rank - b.rank
  pages = pages.slice(0, ops).sort(byRank).concat(pages.slice(ops).sort(byRank))
  $('nav').replaceChildren()
  for (const [index, item] of pages.entries()) {
    if (index === 0 || index === ops)
      $('nav').append(el('h3', index === ops ? '运行管理' : '业务与系统'))
    const link = el('a', item.title)
    link.href = '#' + item.id
    link.onclick = () => $('aside').classList.remove('open')
    $('nav').append(link)
  }
  $('#login').hidden = true
  $('main').hidden = false
  await navigate()
}
async function navigate() {
  if ($('main').hidden) return
  $('#clearAssistant')?.remove()
  current = pages.find((x) => x.id === location.hash.slice(1)) || pages[0]
  page = 1
  $('#search input').value = ''
  if (!current) {
    $('.title h1').textContent = '暂无授权菜单'
    $('#add').hidden = $('#search').hidden = $('.panel footer').hidden = true
    return
  }
  for (const link of document.querySelectorAll('nav a'))
    link.classList.toggle('active', link.hash === '#' + current.id)
  $('.title h1').textContent = current.title
  $('#add').hidden = !current.write || !current.fields.length || !!current.noCreate
  $('#add').textContent = current.id === 'assistant' ? '提问' : current.upload ? '上传' : '＋ 新增'
  $('#search').hidden = !!(current.filter || current.flat)
  $('#search .filters')?.remove()
  const filters = el('span', '', 'filters')
  for (const [name, field] of Object.entries(current.spec?.fields || {})) {
    if (field.widget === 'range') {
      for (const suffix of ['Start', 'End']) {
        const input = el('input')
        input.type = field.type
        input.step = 'any'
        input.placeholder = field.title + (suffix === 'Start' ? ' 起' : ' 止')
        input.title = input.placeholder
        input.name = name + suffix
        filters.append(input)
      }
    } else if (field.options) {
      const select = el('select')
      select.name = name
      select.add(new Option(field.title, ''))
      for (const [v, t] of field.options) select.add(new Option(t, v))
      filters.append(select)
    }
  }
  $('#search').append(filters)
  if (current.id === 'assistant') {
    const clear = el('button', '清空对话和 Key')
    clear.id = 'clearAssistant'
    clear.onclick = () => {
      clearAssistant()
      load()
    }
    $('.title').append(clear)
  }
  await load()
}
window.onhashchange = guard(navigate)
$('#search').onsubmit = guard(async (e) => {
  e.preventDefault()
  page = 1
  await load()
})
function hierarchy(rows, parent, exclude) {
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

function detailEditor(container, columns, rows) {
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

let assistantKey = '',
  lastAnswer,
  assistantPage = 1
function clearAssistant() {
  assistantKey = ''
  questions.length = 0
  lastAnswer = null
  assistantPage = 1
  $('#editor').reset()
  $('#editor div').replaceChildren()
}
function showAnswer() {
  if (!lastAnswer) return render([])
  const { rows, plan, total, text, citations } = lastAnswer
  const grid = $('#grid')
  if (citations) {
    grid.replaceChildren(el('p', text))
    for (const cite of citations) {
      const link = el('a', cite.title)
      link.href = cite.url
      link.target = '_blank'
      link.rel = 'noopener noreferrer'
      grid.append(link, el('br'))
    }
    $('.panel footer').hidden = true
  } else {
    render(rows)
    const details = el('details')
    details.append(
      el('summary', '查看查询条件与统计口径'),
      el('pre', JSON.stringify(plan, null, 2)),
    )
    grid.prepend(details)
    $('.panel footer').hidden = false
    $('.panel footer span').textContent = '共 ' + total + ' 条 · 第 ' + assistantPage + ' 页'
    $('#prev').disabled = assistantPage === 1
    $('#next').disabled = assistantPage * 10 >= total
  }
  grid.prepend(el('h3', lastAnswer.question))
}

async function turnPage(delta) {
  if (current.id !== 'assistant') {
    page += delta
    return load()
  }
  const next = assistantPage + delta
  const data = await api('assistant/query?page=' + next, 'POST', lastAnswer.plan)
  if (current.id !== 'assistant' || !lastAnswer) return
  lastAnswer = { ...data, question: lastAnswer.question }
  assistantPage = next
  showAnswer()
}
$('#prev').onclick = guard(() => turnPage(-1))
$('#next').onclick = guard(() => turnPage(1))
async function load() {
  const n = ++serial
  $('#grid').replaceChildren(el('div', '读取中…', 'empty'))
  $('.panel footer').hidden = true
  if (current.id === 'assistant') return showAnswer()
  const query = new URLSearchParams({
    pageIndex: page,
    pageSize: 15,
    name: current.filter || $('#search input').value,
  })
  for (const [k, v] of new FormData($('#search'))) if (v) query.set(k, v)
  const data = await api(current.path + (current.flat ? '' : '?' + query))
  if (serial !== n) return
  render(Array.isArray(data) ? data : data.list)
  if (!Array.isArray(data)) {
    $('.panel footer').hidden = false
    $('.panel footer span').textContent =
      '共 ' + data.size + ' 条 · 第 ' + page + ' / ' + Math.max(data.pages, 1) + ' 页'
    $('#prev').disabled = page === 1
    $('#next').disabled = page >= data.pages
  }
}
function render(rows) {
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
  const fields = Object.keys(rows[0])
  for (const f of fields) head.append(el('th', current.spec?.fields[f]?.title || labels[f] || f))
  head.append(el('th', '操作'))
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
      if (current.id === 'users' && f === 'suspended_until' && v)
        cell.textContent = new Date(v).toLocaleString()
      const spec = current.spec?.fields[f]
      if (spec?.options)
        cell.textContent =
          spec.options.find(([key]) => String(key) === String(v))?.[1] ?? cell.textContent
      if (['image', 'attachment'].includes(spec?.widget) && /^files\/\d+$/.test(v)) {
        const show = el('button', spec.widget === 'image' ? '预览' : '下载')
        show.onclick = guard(async () => {
          const blob = await api(v)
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
      if (f === 'details' && current.spec?.detail) cell.textContent = v.length + ' 条明细'
      cell.title = cell.textContent
    }
    const tools = tr.insertCell()
    const action = (title, fn, cls = '') => {
      const btn = el('button', title, cls)
      btn.onclick = guard(fn)
      tools.append(btn)
    }
    const id = row.id ?? row.name
    const path = current.path + '/' + encodeURIComponent(id)
    if (current.upload)
      action('下载', async () => {
        const link = el('a')
        link.href = URL.createObjectURL(await api(path))
        link.download = row.name
        link.click()
        setTimeout(() => URL.revokeObjectURL(link.href), 10000)
      })
    if (current.id === 'jobs')
      action('预览', async () =>
        notify((await api('jobs/preview?cron=' + encodeURIComponent(row.cron))).join(' · ')),
      )
    if (
      !current.write ||
      current.id === 'assistant' ||
      (current.id === 'roles' && row.name === 'admin')
    )
      continue
    if (current.id === 'sessions' && can('users', 'write') && row.username !== profile.username) {
      action('限时停用', async () => {
        const minutes = prompt('停用时长（分钟）', '60')
        if (minutes === null) return
        if (!Number.isInteger(+minutes) || +minutes <= 0) throw new Error('请输入正整数')
        const until = new Date(Date.now() + Number(minutes) * 60000).toISOString()
        await api('users/' + row.user_id + '/suspension', 'PUT', { until })
        await load()
      })
    }
    if (current.id === 'users' && row.suspended_until)
      action('解除停用', async () => {
        await api(path + '/suspension', 'PUT', { until: null })
        await load()
      })
    if (current.id === 'roles' && can('users') && can('users', 'write'))
      action('成员', () => editMembers(row.name))
    if (current.fields.length && !current.upload) action('编辑', () => edit(row))
    if (current.id === 'jobs')
      action('执行一次', async () => notify((await api(path + '/run', 'POST')).result))
    else if (!(current.id === 'roles' && id === 'viewer'))
      action(
        current.id === 'sessions' ? '下线' : '删除',
        async () => {
          if (confirm('确认操作：' + (row.name || row.username || id) + '？')) {
            await api(path, 'DELETE')
            await load()
          }
        },
        'danger',
      )
  }
  $('#grid').replaceChildren(table)
}
$('#cancel').onclick = () => $('dialog').close()
$('#add').onclick = guard(() => edit())
async function sendFile(file) {
  const size = 2 * 1024 * 1024
  if (file.size <= 5 * 1024 * 1024) {
    const data = new FormData()
    data.set('file', file)
    return api('files', 'POST', data)
  }
  const key = await api('files/parts', 'POST', { name: file.name, size: file.size })
  for (let i = 0; i * size < file.size; i++) {
    const data = new FormData()
    data.set('file', file.slice(i * size, (i + 1) * size))
    await api('files/parts/' + key + '/' + i, 'PUT', data)
  }
  return api('files/parts/' + key + '/complete', 'POST', {})
}
async function editMembers(name) {
  const path = 'roles/' + encodeURIComponent(name) + '/members'
  const selected = await api(path)
  const form = $('#editor')
  $('#editor h2').textContent = name + ' · 角色成员'
  $('#editor output').textContent = ''
  const list = el('select')
  list.multiple = true
  list.size = 10
  let page = 1,
    users
  do {
    users = await api('users?pageSize=100&pageIndex=' + page++)
    for (const u of users.list) {
      const option = new Option(
        u.username + (u.role === name ? '（主角色）' : ''),
        u.id,
        false,
        selected.includes(u.id),
      )
      option.disabled = u.role === name
      list.add(option)
    }
  } while (page <= users.pages)
  $('#editor div').replaceChildren(list)
  form.onsubmit = guard(async (e) => {
    e.preventDefault()
    await api(
      path,
      'PUT',
      Array.from(list.selectedOptions, (o) => Number(o.value)),
    )
    $('dialog').close()
  })
  $('dialog').showModal()
}
async function choices(path) {
  let rows = [],
    page = 1,
    data
  do {
    data = await api(path + '?pageSize=100&pageIndex=' + page++)
    rows.push(...(data.list || data))
  } while (page <= data.pages)
  return rows.map((x) => [x.id ?? x.name, x.name])
}
async function edit(row) {
  const item = current,
    form = $('#editor'),
    container = $('#editor div')
  container.replaceChildren()
  $('#editor output').textContent = ''
  $('#editor h2').textContent = item.title + ' · ' + (row ? '编辑' : $('#add').textContent)
  let readDetails
  if (item.id === 'assistant') {
    for (const q of questions) container.append(el('p', q))
    const label = el('label', '仅本次搜索互联网（只发送本条问题）')
    const check = el('input')
    check.type = 'checkbox'
    check.name = 'web'
    label.prepend(check)
    container.append(label)
  }
  for (const field of item.fields) {
    const spec = item.spec?.fields[field]
    if (spec?.type === 'details') {
      readDetails = detailEditor(container, spec.columns, row?.details || [])
      continue
    }
    const label = el('label', spec?.title || labels[field] || field)
    let options,
      type = spec?.type || 'text'
    if (!spec) {
      if (field === 'role') options = await choices('roles')
      if (field === 'additional_roles')
        options = (await choices('roles')).filter(([v]) => v !== 'admin')
      if (field === 'suspended_until') type = 'datetime-local'
      if (field === 'permissions')
        options = (await api('roles'))
          .find((r) => r.name === 'admin')
          .permissions.filter(
            (p) =>
              !['roles:write', 'users:write', 'rules:write', 'menus:read', 'menus:write'].includes(
                p,
              ),
          )
          .map((p) => [p, p])
      if (field === 'mode')
        options = [
          ['local', '本地'],
          ['global', 'Redis 全局'],
          ['hot', '热点缓存'],
          ['outbound', '外呼'],
        ]
      if (field.endsWith('_id')) {
        const key = {
          department_id: 'departments',
          post_id: 'posts',
          parent_id: item.id === 'entries' ? 'dictionaries' : item.id,
        }[field]
        options = [['', '无'], ...(await choices('catalog/' + key))]
      }
      if (field === 'enabled') type = 'boolean'
      if (['requests', 'seconds', 'position', 'price'].includes(field)) type = 'number'
      if (['password', 'key'].includes(field)) type = 'password'
      if (field === 'file') type = 'file'
    }
    if (type === 'boolean')
      options = [
        ['true', '是'],
        ['false', '否'],
      ]
    if (spec?.options) options = spec.options
    if (spec?.widget === 'tree') {
      const title = Object.keys(item.spec.fields).find((k) => item.spec.fields[k].type === 'text')
      const parents = (await api(item.path)).list
      options = hierarchy(parents, field, row?.id).map(([x, d]) => [
        x.id,
        '　'.repeat(d) + (x[title] ?? x.id),
      ])
    }
    const input = el(
      options ? 'select' : ['value', 'question', 'details'].includes(field) ? 'textarea' : 'input',
    )
    input.name = field
    if (type === 'password') input.autocomplete = field === 'password' ? 'new-password' : 'off'
    if (options) {
      input.multiple = ['permissions', 'additional_roles'].includes(field) && !spec
      for (const [v, t] of options)
        input.add(new Option(t, v, false, input.multiple && row?.[field]?.includes(v)))
    } else if (input.tagName === 'INPUT') input.type = type
    if (type === 'number' || type === 'datetime-local') input.step = 'any'
    if (spec?.nullable && options) {
      input.add(new Option('无', ''), 0)
      if (row?.[field] == null) input.value = ''
    }
    if (
      row &&
      (item.upsert || item.id === 'users') &&
      ['username', 'name', 'resource'].includes(field)
    )
      input.readOnly = true
    if (!input.multiple && type !== 'file')
      input.value =
        row?.[field] ??
        { enabled: true, position: 0, role: 'viewer', requests: 10, seconds: 60 }[field] ??
        input.value
    if (item.id === 'assistant' && field === 'key') input.value = assistantKey
    if (spec && !spec.nullable) input.required = true
    if (field === 'password' && row) input.placeholder = '留空保留原密码'
    if (field === 'suspended_until' && row?.suspended_until) {
      const d = new Date(row[field])
      input.value = new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
    }
    if (['image', 'attachment'].includes(spec?.widget)) {
      const picker = el('input')
      picker.type = 'file'
      if (spec.widget === 'image') picker.accept = 'image/*'
      picker.onchange = guard(async () => {
        input.value = 'files/' + (await sendFile(picker.files[0])).id
      })
      label.append(picker)
    }
    label.append(input)
    container.append(label)
  }
  form.onsubmit = async (e) => {
    e.preventDefault()
    const data = new FormData(form),
      payload = Object.fromEntries(data)
    try {
      for (const key of item.fields) {
        if (key === 'suspended_until' && !item.spec)
          payload[key] = payload[key] ? new Date(payload[key]).toISOString() : null
        else if (['permissions', 'additional_roles'].includes(key) && !item.spec)
          payload[key] = data.getAll(key)
        else if (
          payload[key] === '' &&
          (key.endsWith('_id') || key === 'password' || item.spec?.fields[key]?.nullable)
        )
          payload[key] = null
        else if (key === 'details' && readDetails) payload.details = readDetails()
      }
      if (item.id === 'assistant') {
        const { question, key, web } = payload
        const result = web
          ? await api('assistant/search', 'POST', { question, key })
          : await api('assistant/query', 'POST', { question, key, history: questions })
        assistantKey = key
        lastAnswer = { ...result, question }
        assistantPage = 1
        if (!web) {
          questions.push(question)
          if (questions.length > 3) questions.shift()
        }
        showAnswer()
        form.reset()
      } else {
        if (item.upload) await sendFile(data.get('file'))
        else {
          const update = row && !item.upsert
          await api(
            item.path + (update ? '/' + encodeURIComponent(row.id ?? row.name) : ''),
            update ? 'PUT' : 'POST',
            payload,
          )
        }
        await load()
      }
      $('dialog').close()
    } catch (error) {
      $('#editor output').textContent = error.message
    }
  }
  $('dialog').showModal()
}
guard(sessionStorage.token ? start : challenge)()
