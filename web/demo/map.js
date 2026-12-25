// ADDED: Keep credentials in memory and reset every marker between orders.
const el = (id) => document.getElementById(id)
const form = document.querySelector('form')
const map = window.L && L.map('map').setView([28.61, 77.2], 12)
const markers = {}
let socket
if (map) {
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution:
      '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map)
}

function marker(key, point, color) {
  if (!map) return
  if (!point) {
    markers[key]?.remove()
    delete markers[key]
    return
  }
  const latlng = [point.lat, point.lng]
  if (markers[key]) markers[key].setLatLng(latlng)
  else
    markers[key] = L.circleMarker(latlng, {
      color: 'white',
      fillColor: color,
      fillOpacity: 1,
      weight: 3,
      radius: key === 'Rider' ? 12 : 9,
    })
      .addTo(map)
      .bindTooltip(key)
}

function renderFrame(frame) {
  const first = !markers.Pickup
  marker('Pickup', frame.pickup, '#172723')
  marker('Drop-off', frame.drop, '#138967')
  marker('Rider', frame.rider, '#dc3323')
  if (first && map)
    map.fitBounds(
      Object.values(markers).map((m) => m.getLatLng()),
      { padding: [50, 50], maxZoom: 15 },
    )
  else if (map && frame.rider && !map.getBounds().contains(markers.Rider.getLatLng()))
    map.panTo(markers.Rider.getLatLng())
  el('stage').textContent = frame.status.replaceAll('_', ' ')
  el('eta').textContent =
    frame.eta_seconds == null ? (['DELIVERED','CANCELLED'].includes(frame.status) ? 'Trip complete' : 'Updating ETA…') : Math.ceil(frame.eta_seconds / 60) + ' min away'
  el('updated').textContent = frame.rider
    ? 'Last position at ' + new Date(frame.rider.ts * 1000).toLocaleTimeString()
    : ''
  el('connection').textContent = frame.offline === null
    ? 'Position unavailable'
    : frame.offline
    ? 'Rider offline · last known position'
    : frame.stale ? 'Position delayed · last known position' : 'Live updates connected'
}

function reset(message) {
  socket?.disconnect()
  socket = null
  for (const key of Object.keys(markers)) marker(key, null)
  form.hidden = false
  el('details').hidden = true
  el('connection').textContent = message
}
el('stop').onclick = () => reset('Your token stays in this tab.')
form.onsubmit = (event) => {
  event.preventDefault()
  const order_id = el('order').value.trim()
  const token = el('token')
    .value.trim()
    .replace(/^Bearer +/i, '')
  el('token').value = ''
  if (!window.io) return reset('Client unavailable. Reload the page to retry.')
  form.hidden = true
  el('details').hidden = false
  el('stage').textContent = el('eta').textContent = el('updated').textContent = ''
  el('connection').textContent = 'Connecting…'
  socket = io({ auth: { token }, transports: ['websocket'] })
  socket.on('connect', () =>
    socket.emit('order:subscribe', { order_id }, (reply) => {
      if (!reply.ok) reset('Check your order ID and customer token.')
    }),
  )
  for (const name of ['snapshot', 'status', 'location']) socket.on('order:' + name, renderFrame)
  socket.on('disconnect', (reason) => {
    if (reason === 'io server disconnect') reset('Session ended. Sign in again.')
    else el('connection').textContent = 'Reconnecting…'
  })
  socket.on('connect_error', () => reset('Could not connect. Check your token.'))
  socket.on('order:error', () => reset('Session ended. Connect again.'))
  socket.on('order:end', () => {
    socket.disconnect()
    socket = null
    el('connection').textContent = 'Tracking ended'
  })
}

// ADDED: The embedded map accepts credentials from the same-origin parent only.
window.addEventListener('message', (event) => {
  if (parent === window || event.origin !== location.origin || event.source !== parent) return
  if (event.data?.type !== 'track') return
  document.body.classList.add('embedded')
  el('order').value = event.data.id
  el('token').value = event.data.token
  form.requestSubmit()
  map?.invalidateSize()
})
