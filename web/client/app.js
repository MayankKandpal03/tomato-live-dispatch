// ADDED: A tab owns one signed-in session. Demo role changes use separate actors.
import {
  state,
  el,
  request,
  escape,
  button,
  coordinates,
  formAction,
  run,
  tell,
  words,
  short,
} from './api.js'
import { loadOrders, renderOrders, orderAction, checkout } from './orders.js'

const labels = {
  customer: 'Your orders',
  restaurant: 'Kitchen queue',
  rider: 'Your deliveries',
  admin: 'Operations',
}
let mode = 'login'
let poll, watch, heartbeat, demoTimer
let position
const locationOf = (coords) => ({ lat: coords.latitude, lng: coords.longitude })

function stopSharing() {
  if (watch != null) navigator.geolocation.clearWatch(watch)
  clearInterval(heartbeat)
  watch = null
  position = null
}

function stop() {
  stopSharing()
  clearInterval(poll)
  el('dialog').close()
  el('list').replaceChildren()
  el('tools').replaceChildren()
  el('offers').replaceChildren()
  state.orders = []
  state.next = null
}

function logout() {
  stop()
  clearInterval(demoTimer)
  state.token = ''
  state.actors = state.user = null
  el('login').hidden = false
  el('workspace').hidden = el('logout').hidden = true
  setMode('login')
}

function profile() {
  const role = el('auth').elements.role.value
  el('profile').innerHTML =
    mode !== 'signup'
      ? ''
      : role === 'restaurant'
        ? coordinates()
        : role === 'rider'
          ? '<label>Carrying capacity<input type="number" required min="1" max="5" value="2" name="capacity"></label>'
          : ''
}

function setMode(next) {
  mode = next
  const signup = mode === 'signup'
  const token = mode === 'token'
  el('welcome').textContent = signup
    ? 'Create an account'
    : token
      ? 'Use an access token'
      : 'Welcome back'
  el('subtitle').textContent = signup
    ? 'Choose how you use Tomato.'
    : token
      ? 'Your token stays in this tab.'
      : 'Sign in to your Tomato account.'
  el('register').hidden = !signup
  el('credentials').hidden = token
  el('token').hidden = !token
  const fields = el('auth').elements
  fields.name.required = signup
  fields.password.required = fields.email.required = !token
  fields.password.autocomplete = signup ? 'new-password' : 'current-password'
  fields.password.minLength = signup ? 8 : 1
  fields.password.placeholder = signup ? 'At least 8 characters' : 'Enter password'
  fields.token.required = token
  fields.password.value = fields.token.value = ''
  el('enter').innerHTML = signup ? 'Create account <span>→</span>' : 'Sign in <span>→</span>'
  el('change').textContent = token ? 'Sign in with email' : 'Use an access token'
  el('switch').textContent = signup ? 'Sign in' : 'Create account'
  el('prompt').textContent = signup ? 'Have an account?' : 'New to Tomato?'
  profile()
}

async function offers() {
  const rows = await request('/riders/' + state.user.id + '/offers')
  el('offers').innerHTML = rows.offers
    .map(
      (item) => `<div class="panel"><h3>New delivery · ${short(item.order_id)}</h3>
    <div class="actions">${button('accept', 'Accept offer', item.offer_id, true)}${button('decline', 'Decline', item.offer_id)}</div></div>`,
    )
    .join('')
}

function sendPosition(actor, point) {
  return request('/riders/' + actor.id + '/location', point, null, actor.token)
}

async function share() {
  if (watch != null) {
    stopSharing()
    await tools()
    return
  }
  if (!navigator.geolocation) throw new Error('Location sharing requires a secure browser.')
  const actor = state.user
  watch = navigator.geolocation.watchPosition(
    ({ coords }) => {
      if (actor !== state.user) return
      const first = !position
      position = locationOf(coords)
      if (first) run(() => sendPosition(actor, position))
    },
    () => {
      if (actor !== state.user) return
      stopSharing()
      tell('Allow location access to receive offers.', true)
      run(tools)
    },
    { enableHighAccuracy: true },
  )
  heartbeat = setInterval(() => {
    if (position) run(() => sendPosition(actor, position))
  }, 5000)
  await tools()
}

const card = (title, body) => `<section class="panel"><h3>${escape(title)}</h3>${body}</section>`

async function tools() {
  const role = state.user.role
  let html = ''
  if (role === 'customer') {
    const plan = await request('/memberships/me')
    html = card(
      'Order food',
      '<p>Pick a restaurant and check your total before placing an order.</p>' +
        button('new', 'New order +', '', true),
    )
    html += card(
      plan.plan === 'PLUS' ? 'Tomato Plus' : 'Free delivery with Plus',
      '<p>First 5 km included. ₹10 per started km after that.</p>' +
        (plan.expires_at
          ? '<p>Active until ' + new Date(plan.expires_at).toLocaleDateString() + '</p>'
          : button('activate', 'Activate for 30 days')),
    )
    if (state.actors)
      html += card(
        'Demo delivery',
        '<p>Create an order, pay in demo, then switch to Restaurant to prepare it. Switch to Rider for the offer.</p>',
      )
  } else if (role === 'admin') {
    const [checks, delays, surge] = await Promise.all([
      request('/admin/invariants'),
      request('/admin/delays'),
      request('/admin/surge'),
    ])
    html = card(
      'Assignment checks',
      Object.entries(checks)
        .map(([k, v]) => `<div class="row">${words(k)} <b>${v}</b></div>`)
        .join(''),
    )
    html += card(
      'Late orders',
      Object.entries(delays.counts)
        .map(([k, v]) => `<p>${words(k)} · ${v}</p>`)
        .join('') +
        delays.examples
          .slice(0, 5)
          .map((d) => `<p>${short(d.order_id)} · ${words(d.reason)}</p>`)
          .join('') || '<p>No active delay reports</p>',
    )
    html += card(
      'Supply zones',
      surge.enabled
        ? surge.zones
            .map(
              (z) =>
                `<p>${short(z.restaurant_id)} · ${z.level} · ${z.waiting} waiting, ${z.free_slots} free slots</p>`,
            )
            .join('') || '<p>No recent dispatches</p>'
        : '<p>Surge matching is off.</p>',
    )
  } else {
    const score = await request('/' + role + 's/' + state.user.id + '/rating')
    if (role === 'rider') {
      html = card(
        'Location',
        state.actors
          ? '<p>Demo location is online. No device location is used.</p>'
          : '<p>Share your position to receive nearby offers. After 60 seconds of silence you go offline.</p>' +
              button(
                'share',
                watch == null ? 'Share my location' : 'Stop sharing',
                '',
                watch == null,
              ),
      )
      await offers()
    } else
      html = card(
        'Order flow',
        '<p>Accept a paid order, then mark it ready when packed. Dispatch starts automatically.</p>',
      )
    html += card(
      'Your rating',
      score.count ? `<p>${score.average} ★ · ${score.count} reviews</p>` : '<p>No ratings yet.</p>',
    )
  }
  el('tools').innerHTML = html
}

async function refresh() {
  await Promise.all([tools(), loadOrders()])
}

async function enter(token) {
  stop()
  state.token = token
  state.user = await request('/auth/me')
  const { role, name } = state.user
  el('login').hidden = true
  el('workspace').hidden = el('logout').hidden = false
  el('role').textContent = role + (state.actors ? ' · Demo' : '')
  el('title').textContent = labels[role]
  el('greeting').textContent = 'Signed in as ' + name
  el('filter').value = 'all'
  el('roles').innerHTML = state.actors
    ? Object.keys(state.actors)
        .map((key) => button('role', key[0].toUpperCase() + key.slice(1), key, key === role))
        .join('')
    : ''
  await refresh()
  if (role === 'rider' || role === 'restaurant') {
    let loading = false
    poll = setInterval(
      async () => {
        if (loading || document.hidden || el('dialog').open) return
        loading = true
        await run(async () => {
          if (role === 'rider') await offers()
          if (state.orders.length <= 20) await loadOrders()
        })
        loading = false
      },
      role === 'rider' ? 2500 : 6000,
    )
  }
}

async function demo() {
  const point = {
    lat: +(28.61 + Math.random() * 0.07).toFixed(5),
    lng: +(77.2 + Math.random() * 0.07).toFixed(5),
  }
  const actors = await request('/eval/actors', {
    riders: 1,
    restaurants: 1,
    customers: 1,
    near: point,
    rider_capacity: 2,
  })
  const rider = actors.riders[0]
  state.actors = { customer: actors.customers[0], restaurant: actors.restaurants[0], rider }
  await sendPosition(rider, point)
  demoTimer = setInterval(() => run(() => sendPosition(rider, point)), 5000)
  await enter(state.actors.customer.token)
}

el('try').onclick = () => run(demo, el('try'))
el('auth').elements.role.onchange = profile
el('switch').onclick = () => setMode(mode === 'signup' ? 'login' : 'signup')
el('change').onclick = () => setMode(mode === 'token' ? 'login' : 'token')
el('logout').onclick = logout
el('refresh').onclick = () => run(refresh, el('refresh'))
el('filter').onchange = renderOrders
el('more').onclick = () => run(() => loadOrders(true), el('more'))
el('close').onclick = () => el('dialog').close()
el('dialog').onclose = () => el('content').replaceChildren()

formAction('auth', async (data) => {
  if (mode === 'token') {
    el('auth').elements.token.value = ''
    return enter(data.token.trim().replace(/^Bearer +/i, ''))
  }
  const login = { email: data.email, password: data.password }
  if (mode === 'signup') {
    const profile = { ...login, name: data.name, role: data.role }
    if (data.role === 'restaurant') Object.assign(profile, { lat: +data.lat, lng: +data.lng })
    if (data.role === 'rider') profile.capacity = +data.capacity
    await request('/auth/register', profile)
  }
  const result = await request('/auth/login', login)
  el('auth').reset()
  await enter(result.access_token)
})

el('workspace').onclick = (event) => {
  const target = event.target.closest('button[data-action]')
  if (!target) return
  const { action, value } = target.dataset
  run(async () => {
    if (action === 'role') return enter(state.actors[value].token)
    if (action === 'new') return checkout(refresh)
    if (action === 'share') return share()
    if (action === 'activate') {
      await request('/memberships/activate', {}, crypto.randomUUID())
      return refresh()
    }
    if (['accept', 'decline'].includes(action)) {
      await request('/riders/' + state.user.id + '/offers/' + value + '/' + action, {})
      return refresh()
    }
    await orderAction(action, value, refresh)
  }, target)
}

fetch('/openapi.json')
  .then((r) => r.json())
  .then((schema) => {
    state.demo = Boolean(schema.paths['/api/demo/orders/{id}/pay'])
    el('try').hidden = !state.demo
  })
  .catch(() => tell('Service unavailable. Refresh to retry.', true))
