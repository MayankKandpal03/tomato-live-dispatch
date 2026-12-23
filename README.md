# Tomato Live

Tomato Live is a food delivery backend for a single city. The goal is to find a nearby rider when food is ready, prevent double assignment and show customers a live ETA.

**Project status** · Design approved and implementation plans prepared. There is no running application, public API URL or measured load-test result yet. The interfaces below are planned.

## How dispatch will work

The order API will commit the READY transition before waking a separate dispatch worker. Redis will rank nearby riders. PostgreSQL will reserve capacity and enforce one live offer per order. A rider has 30 seconds to accept. An expired offer releases its reservation and the worker tries another rider.

## Customer tracking contract

Use a customer token for an order owned by that customer. Treat identifiers and coordinates in examples as illustrative.

### Server-sent events

Send `GET /api/orders/{order_id}/track` with `Authorization: Bearer <access_token>` and `Accept: text/event-stream`.

| Event | Expected client behavior |
|---|---|
| `snapshot` | Initialize the order, position if available, and ETA. |
| `status` | Update the order state. |
| `location` | Update the rider marker, age of the position and ETA in seconds. |
| `end` | Clear the position and close the stream after delivery or cancellation. |
| `error` | On expired credentials, authenticate again before reconnecting. |

A reconnect starts with a fresh snapshot. Heartbeat comments are connection checks. Ignore stale sequence numbers within a connection.

### Socket.IO

Connect to `/socket.io` with the WebSocket transport and pass the bearer token value in the connection's `auth.token` field. Emit `order:subscribe` with `{"order_id":"<uuid>"}`. Wait for a successful acknowledgment before displaying updates. Listen for `order:snapshot`, `order:status` and `order:location`. Clear the marker on a terminal status. Emit `order:unsubscribe` with the same order ID when leaving.

## Verification targets

The planned simulator will exercise 100 moving riders with both 200 orders and a 300-order, two-minute run. The release report must show actual offer latency, duplicate effects and rider-capacity checks. The invariant target is zero violations. Setup instructions, the public URL, interactive API docs and measured results will be published as the corresponding modules become available.
