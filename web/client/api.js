// ADDED: Keep credentials in memory and ignore replies from an earlier session.
export const state = { user: null, token: '', demo: false, actors: null, orders: [], next: null }
export const el = (id) => document.getElementById(id)
export const money = (paise) =>
  (paise / 100).toLocaleString('en-IN', { style: 'currency', currency: 'INR' })
export const short = (id) => '#' + id.slice(0, 8).toUpperCase()
export const words = (value) => value.replaceAll('_', ' ').toLowerCase()
export const escape = (value) =>
  String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')

export async function request(path, body, key, token = state.token) {
  const session = state.token
  const headers = {}
  if (token) headers.Authorization = 'Bearer ' + token
  if (key) headers['Idempotency-Key'] = key
  if (body) headers['Content-Type'] = 'application/json'
  const response = await fetch('/api' + path, {
    method: body ? 'POST' : 'GET',
    headers,
    body: JSON.stringify(body),
    cache: 'no-store',
  })
  const data = await response.json()
  if (session !== state.token) throw new DOMException('Session changed', 'AbortError')
  if (!response.ok) {
    const retry =
      response.status === 429 ? ' Retry in ' + response.headers.get('Retry-After') + 's.' : ''
    throw new Error((data.error?.message || 'Request failed') + retry)
  }
  return data
}

let notice
export function tell(message, error = false) {
  const box = el('notice')
  clearTimeout(notice)
  box.textContent = message
  box.hidden = false
  box.className = error ? 'error' : ''
  notice = setTimeout(() => (box.hidden = true), 4500)
}

export async function run(task, button) {
  if (button) button.disabled = true
  try {
    await task()
  } catch (error) {
    if (error.name === 'AbortError') return
    if (!el('dialog').open) return tell(error.message, true)
    el('problem').hidden = false
    el('problem').textContent = error.message
  } finally {
    if (button) button.disabled = false
  }
}

export function modal(title, html, wide = false) {
  const dialog = el('dialog')
  dialog.className = wide ? 'wide' : ''
  el('heading').textContent = title
  el('content').innerHTML = html + '<p id="problem" class="error" hidden></p>'
  if (!dialog.open) dialog.showModal()
}

export function formAction(id, submit) {
  el(id).onsubmit = (event) => {
    event.preventDefault()
    const values = Object.fromEntries(new FormData(event.currentTarget))
    run(() => submit(values), event.submitter)
  }
}

export function coordinates(lat = 28.61, lng = 77.2) {
  return `<div class="split">
    <label>Latitude<input name="lat" type="number" step="any" min="-85.05" max="85.05" required value="${lat}"></label>
    <label>Longitude<input name="lng" type="number" step="any" min="-180" max="180" required value="${lng}"></label>
  </div>`
}

export function button(action, label, value = '', primary = false) {
  return `<button class="${primary ? '' : 'outline'}" data-action="${action}" data-value="${escape(value)}">${escape(label)}</button>`
}
