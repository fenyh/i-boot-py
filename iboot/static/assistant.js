import { $, el } from './dom.js'
export function renderAnswer(lastAnswer, assistantPage, render) {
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
