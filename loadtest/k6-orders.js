// Load test: place orders and wait for the saga to settle them.
//
//   TOKEN=$(python scripts/get_token.py ...)          # see that script's help
//   API_URL=<api url> TOKEN=$TOKEN k6 run loadtest/k6-orders.js
//
// The API throttles to var.api_throttle_rate (default 10 requests/second). To load test beyond that,
// temporarily raise api_throttle_rate / api_throttle_burst in your dev tfvars (for example 100 / 200),
// apply, run the test, then put the defaults back.
//
// What to look at: k6's p95 for the HTTP calls, the custom `order_settle_ms` trend (time from "order
// accepted" to CONFIRMED/FAILED, i.e. the whole event-driven pipeline), and the CloudWatch dashboard.
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Trend, Rate } from 'k6/metrics';
import { uuidv4 } from 'https://jslib.k6.io/k6-utils/1.4.0/index.js';

const API_URL = __ENV.API_URL;
const TOKEN = __ENV.TOKEN;
if (!API_URL || !TOKEN) {
  throw new Error('Set API_URL and TOKEN (see the comment at the top of this file).');
}

const settleTime = new Trend('order_settle_ms', true);
const settled = new Rate('orders_settled');

export const options = {
  stages: [
    { duration: '1m', target: 5 },
    { duration: '3m', target: 15 },
    { duration: '1m', target: 0 },
  ],
  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<1000'],
    order_settle_ms: ['p(95)<10000'],
    orders_settled: ['rate>0.99'],
  },
};

const params = {
  headers: { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' },
};

export default function () {
  const catalog = http.get(`${API_URL}/products`, params);
  check(catalog, { 'products 200': (r) => r.status === 200 });

  // Mostly cheap orders that succeed; a few that exercise the failure paths
  const roll = Math.random();
  const payment = roll < 0.1 ? 'tok_decline' : roll < 0.2 ? 'tok_flaky' : 'tok_visa';
  const started = Date.now();
  const created = http.post(
    `${API_URL}/orders`,
    JSON.stringify({ items: [{ sku: 'widget', qty: 1 }], paymentToken: payment }),
    { ...params, headers: { ...params.headers, 'Idempotency-Key': uuidv4() } },
  );
  if (!check(created, { 'order accepted (201)': (r) => r.status === 201 })) return;

  const orderId = created.json('orderId');
  let final = false;
  for (let attempt = 0; attempt < 30 && !final; attempt++) {
    sleep(1);
    const order = http.get(`${API_URL}/orders/${orderId}`, params);
    final = order.status === 200 && order.json('status') !== 'PENDING';
  }
  settled.add(final);
  if (final) settleTime.add(Date.now() - started);
}
