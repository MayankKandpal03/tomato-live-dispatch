// ADDED: Exercise the browser's directory loader without a browser dependency.
import assert from 'node:assert/strict'
import test from 'node:test'
import { restaurants } from '../web/client/orders.js'

test('checkout reaches open shops beyond closed and full pages', async () => {
  const shops = Array.from({ length: 203 }, (_, id) => ({ id, is_open: id < 100 || id >= 200 }))
  global.fetch = async (path) => {
    const params = new URL(path, 'http://localhost').searchParams
    const start = Number(params.get('offset'))
    return Response.json(shops.slice(start, start + Number(params.get('limit'))))
  }
  const first = await restaurants()
  assert.equal(first.places.length, 100)
  const last = await restaurants(first.next)
  assert.deepEqual(last.places.map((shop) => shop.id), [200, 201, 202])
  assert.equal(last.next, null)
})
