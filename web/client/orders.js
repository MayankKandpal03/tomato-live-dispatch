// ADDED: All prices, stage changes, offers and feedback come from the API.
import {
  state,
  el,
  request,
  run,
  escape,
  button,
  money,
  words,
  short,
  coordinates,
  modal,
  formAction,
  tell,
} from './api.js'

const closed = (order) => ['DELIVERED', 'CANCELLED'].includes(order.status)
const stages = {
  ACCEPTED: 'Accept order',
  READY: 'Mark ready',
  PICKED_UP: 'Pick up',
  DELIVERED: 'Deliver',
}
const next = { PLACED: 'ACCEPTED', ACCEPTED: 'READY', READY: 'PICKED_UP', PICKED_UP: 'DELIVERED' }

function actions(order) {
  const role = state.user.role
  const stage = order.status
  const links = []
  const add = (action, label, primary) => links.push(button(action, label, order.id, primary))
  if (role === 'customer' && stage === 'PLACED' && order.payment_status === 'PENDING' && state.demo)
    add('pay', 'Pay in demo', true)
  if (
    role === 'restaurant' &&
    ['PLACED', 'ACCEPTED'].includes(stage) &&
    order.payment_status === 'PAID'
  )
    add('advance', stages[next[stage]], true)
  if (role === 'rider' && ['READY', 'PICKED_UP'].includes(stage))
    add('advance', stages[next[stage]], true)
  if (role === 'customer' || role === 'admin') {
    if (!closed(order)) add('map', 'Track order', order.payment_status === 'PAID')
    add('ask', 'Ask support')
  }
  if (stage === 'DELIVERED') add('reviews', role === 'customer' ? 'Rate delivery' : 'Feedback')
  if (role === 'admin' && stage === 'READY' && !order.rider_id) add('reassign', 'Replace offer')
  if (
    (role === 'customer' && stage === 'PLACED') ||
    (['restaurant', 'admin'].includes(role) && ['PLACED', 'ACCEPTED', 'READY'].includes(stage))
  )
    add('cancel', 'Cancel')
  return links.length ? '<div class="actions">' + links.join('') + '</div>' : ''
}

export function renderOrders() {
  const filter = el('filter').value
  const rows = state.orders.filter(
    (order) => filter === 'all' || (filter === 'closed') === closed(order),
  )
  el('list').innerHTML =
    rows
      .map((order) => {
        const items = order.items
          .map((item) => item.quantity + ' × ' + escape(item.name))
          .join(', ')
        const stage =
          order.status === 'READY' && order.rider_id ? 'Rider assigned' : words(order.status)
        const time = new Date(order.created_at).toLocaleString(undefined, {
          month: 'short',
          day: 'numeric',
          hour: 'numeric',
          minute: '2-digit',
        })
        const details =
          state.user.role === 'rider' && !closed(order)
            ? `<p>Pickup · ${order.pickup.lat}, ${order.pickup.lng}<br>Drop · ${order.drop.lat}, ${order.drop.lng} ${escape(order.address || '')}</p>`
            : ''
        return `<article class="panel">
      <div class="row"><small>${short(order.id)} · ${time}</small><span class="badge ${closed(order) ? 'closed' : ''}">${stage.toUpperCase()}</span></div>
      <div class="row"><b>${items}</b><b>${money(order.total)}</b></div>
      <p>Payment ${words(order.payment_status)} · ${(order.distance_m / 1000).toFixed(1)} km${order.batched ? ' · Shared route' : ''}</p>
      ${details}${order.note ? '<p>' + escape(order.note) + '</p>' : ''}
      ${actions(order)}</article>`
      })
      .join('') ||
    '<div class="panel"><h3>No orders here yet</h3><p>Orders matching this view will appear here.</p></div>'
  el('more').hidden = !state.next
}

export async function loadOrders(more = false) {
  const page = await request('/orders' + (more ? '?cursor=' + encodeURIComponent(state.next) : ''))
  state.next = page.next_cursor
  state.orders = more ? state.orders.concat(page.items) : page.items
  renderOrders()
}

// FIXED: Skip closed pages without losing a later open restaurant.
export async function restaurants(offset = 0) {
  let places, next
  do {
    const page = await request('/restaurants?limit=100&offset=' + offset)
    places = page.filter((shop) => shop.is_open)
    offset += page.length
    next = page.length === 100 ? offset : null
  } while (!places.length && next !== null)
  return { places, next }
}

function options(places) {
  return places
    .map((r) => `<option value="${r.id}">${escape(r.name)} · ${r.avg_prep_minutes} min</option>`)
    .join('')
}

export async function checkout(refresh) {
  let { places, next } = state.actors
    ? { places: [await request('/restaurants/' + state.actors.restaurant.id)], next: null }
    : await restaurants()
  if (!places[0]?.is_open) return tell('No restaurants are open right now.')
  modal(
    'New order',
    `<form id="basket">
    <label>Restaurant<select name="restaurant" required>${options(places)}</select></label>
    <button class="plain" type="button" id="morePlaces" ${next === null ? 'hidden' : ''}>Load more restaurants</button>
    <small id="placeCount" role="status"></small>
    <small id="rating"></small>
    <div id="items"></div>
    <button class="plain" type="button" id="add">+ Add another item</button>
    <label>Delivery address<input name="address" maxlength="500" placeholder="Building, street and area"></label>
    ${coordinates(+(places[0].lat + 0.006).toFixed(6), +(places[0].lng + 0.007).toFixed(6))}
    <label>Kitchen note<input name="note" maxlength="500" placeholder="Optional instructions"></label>
    <button>Review total →</button>
  </form>`,
  )
  const basket = el('basket')
  const more = el('morePlaces')
  more.onclick = () =>
    run(async () => {
      const page = await restaurants(next)
      if (basket !== el('basket')) return
      basket.elements.restaurant.insertAdjacentHTML('beforeend', options(page.places))
      next = page.next
      more.hidden = next === null
      el('placeCount').textContent = basket.elements.restaurant.length + ' restaurants available'
      basket.elements.restaurant.focus()
    }, more)
  const rating = async () => {
    const id = basket.elements.restaurant.value
    const score = await request('/restaurants/' + id + '/rating')
    if (el('rating') && basket.elements.restaurant.value === id)
      el('rating').textContent = score.count
        ? score.average + ' ★ · ' + score.count + ' reviews'
        : 'No ratings yet'
  }
  basket.elements.restaurant.onchange = () => rating().catch((error) => tell(error.message, true))
  const add = () => {
    const row = document.createElement('div')
    row.className = 'receipt'
    row.innerHTML = `<label>Item<input name="item" placeholder="Dish name" required maxlength="120"></label>
      <div class="split"><label>Price in ₹<input type="number" name="price" min="0.01" step=".01" required></label>
      <label>Quantity<input name="qty" type="number" min="1" max="99" value="1" required></label></div>`
    if (el('items').childElementCount) {
      row.insertAdjacentHTML('beforeend', '<button type="button" class="plain">Remove</button>')
      row.querySelector('button').onclick = () => row.remove()
    }
    el('items').append(row)
  }
  el('add').onclick = add
  add()
  if (state.actors) {
    basket.elements.namedItem('item').value = 'Paneer roll'
    basket.elements.price.value = '180'
  }
  formAction('basket', async (data) => {
    const items = [...el('items').children].map((row) => ({
      name: row.querySelector('[name=item]').value,
      price: Math.round(Number(row.querySelector('[name=price]').value) * 100),
      quantity: Number(row.querySelector('[name=qty]').value),
    }))
    const body = {
      restaurant_id: data.restaurant,
      items,
      drop: { lat: +data.lat, lng: +data.lng },
      address: data.address,
      note: data.note,
    }
    const quote = await request('/orders/quote', body)
    const key = crypto.randomUUID()
    basket.hidden = true
    basket.insertAdjacentHTML(
      'afterend',
      `<form id="confirm">
      <p>${escape(basket.elements.restaurant.selectedOptions[0].textContent)}</p>
      <div class="receipt">
        ${items.map((i) => `<div class="row"><span>${i.quantity} × ${escape(i.name)}</span><b>${money(i.quantity * i.price)}</b></div>`).join('')}
        <div class="row">Delivery · ${(quote.distance_m / 1000).toFixed(1)} km<b>${money(quote.delivery_fee)}</b></div>
        ${quote.waived_amount ? '<p>Plus savings · ' + money(quote.waived_amount) + '</p>' : ''}
        <div class="row"><b>Total</b><b>${money(quote.total)}</b></div>
      </div><div class="actions"><button type="button" id="edit" class="outline">Edit</button><button>Place order</button></div></form>`,
    )
    el('edit').onclick = () => {
      el('confirm').remove()
      basket.hidden = false
    }
    formAction('confirm', async () => {
      await request('/orders', { ...body, expected_total: quote.total }, key)
      el('dialog').close()
      tell(
        state.demo
          ? 'Order placed. Choose Pay in demo to confirm.'
          : 'Order placed. Waiting for payment confirmation.',
      )
      el('filter').value = 'all'
      await refresh()
    })
  })
  await rating()
}

async function reviews(order, refresh) {
  const path = '/orders/' + order.id + '/reviews'
  const rows = await request(path)
  const remaining = ['restaurant', 'rider'].filter((kind) => !rows.some((row) => row.kind === kind))
  const canRate = state.user.role === 'customer' && remaining.length
  modal(
    'Delivery feedback',
    rows
      .map(
        (row) =>
          `<div class="receipt"><b>${row.kind} · ${row.stars} / 5</b><p>${escape(row.comment || '')}</p></div>`,
      )
      .join('') +
      (canRate
        ? `<form id="review">
      <label>Review<select name="kind">${remaining.map((v) => '<option>' + v + '</option>').join('')}</select></label>
      <label>Stars<select name="stars">${[5, 4, 3, 2, 1].map((v) => `<option value="${v}">${'★'.repeat(v)}</option>`).join('')}</select></label>
      <label>Comments<textarea name="comment" rows="3" maxlength="500"></textarea></label><button>Submit review</button></form>`
        : rows.length
          ? ''
          : '<p>No feedback yet.</p>'),
  )
  if (canRate)
    formAction('review', async (values) => {
      await request(path, { ...values, stars: +values.stars })
      await reviews(order, refresh)
      await refresh()
    })
}

export async function orderAction(action, id, refresh) {
  const order = state.orders.find((o) => o.id === id)
  if (!order) return
  const path = '/orders/' + id
  if (action === 'map') {
    modal(
      'Tracking ' + short(id),
      '<iframe title="Live delivery map" id="live" src="/demo/"></iframe>',
      true,
    )
    const frame = el('live')
    frame.onload = () =>
      frame.contentWindow.postMessage({ type: 'track', id, token: state.token }, location.origin)
    return
  }
  if (action === 'ask') {
    modal(
      'Order support',
      `<form id="question">
      <label>Your question<input name="question" maxlength="1000" required value="Where is my order?"></label>
      <button>Ask about ${short(id)}</button></form><p id="answer" role="status"></p>`,
    )
    formAction('question', async (data) => {
      const result = await request('/support/ask', { ...data, order_id: id })
      el('answer').textContent = result.answer
    })
    return
  }
  if (action === 'reviews') return reviews(order, refresh)
  if (action === 'cancel') {
    const terms = await request(path + '/cancellation-policy')
    if (!terms.allowed) return tell('This order can no longer be cancelled.')
    modal(
      'Cancel ' + short(id),
      `<p>Fee ${money(terms.fee)} · Refund ${money(terms.refundable_amount)}</p>
      <form id="cancel"><label>Reason<input name="reason" maxlength="500" placeholder="Optional"></label><button>Confirm cancellation</button></form>`,
    )
    formAction('cancel', async (data) => {
      await request(path + '/status', { status: 'CANCELLED', ...data })
      el('dialog').close()
      await refresh()
    })
    return
  }
  if (action === 'pay') await request('/demo' + path + '/pay', {})
  if (action === 'advance') await request(path + '/status', { status: next[order.status] })
  if (action === 'reassign') await request('/admin' + path + '/reassign', {})
  await refresh()
}
