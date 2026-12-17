// OrderFlow browser app. Plain JavaScript, no build step, no inline scripts (the CSP forbids them).
//
// Sign-in uses the OAuth 2.0 authorization code flow with PKCE against the Cognito hosted UI.
// There is no client secret in a browser, so PKCE is what proves the code exchange comes from the
// same browser that started the login. config.js (written by Terraform) holds the public settings.
'use strict';

const cfg = window.ORDERFLOW_CONFIG;
const redirectUri = location.origin + '/';
const POLL_MS = 2000;

let products = [];
let pollTimer = null;

// ---- token storage -------------------------------------------------------------------------
// sessionStorage keeps the token for this tab only. It is readable by scripts on this origin, which
// is why the CSP allows no third-party scripts. A production app would use an HttpOnly cookie via a
// small backend-for-frontend.
const session = {
  get token() { return sessionStorage.getItem('id_token'); },
  get claims() {
    try { return JSON.parse(atob(this.token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))); }
    catch { return null; }
  },
  get valid() { const c = this.claims; return !!c && c.exp * 1000 > Date.now() + 10000; },
  save(tokens) { sessionStorage.setItem('id_token', tokens.id_token); },
  clear() { sessionStorage.removeItem('id_token'); },
};

// ---- PKCE ----------------------------------------------------------------------------------
function base64Url(bytes) {
  return btoa(String.fromCharCode(...new Uint8Array(bytes)))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function randomString(length = 48) {
  return base64Url(crypto.getRandomValues(new Uint8Array(length))).slice(0, length);
}

async function startLogin() {
  const verifier = randomString(64);
  const state = randomString(24);
  sessionStorage.setItem('pkce_verifier', verifier);
  sessionStorage.setItem('oauth_state', state);
  const challenge = base64Url(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier)));
  const params = new URLSearchParams({
    response_type: 'code',
    client_id: cfg.clientId,
    redirect_uri: redirectUri,
    scope: 'openid email',
    state,
    code_challenge: challenge,
    code_challenge_method: 'S256',
  });
  location.assign(`${cfg.cognitoDomain}/oauth2/authorize?${params}`);
}

async function finishLoginIfReturning() {
  const params = new URLSearchParams(location.search);
  const code = params.get('code');
  if (!code) return;

  const expected = sessionStorage.getItem('oauth_state');
  const verifier = sessionStorage.getItem('pkce_verifier');
  sessionStorage.removeItem('oauth_state');
  sessionStorage.removeItem('pkce_verifier');
  history.replaceState({}, '', location.pathname);   // remove ?code= from the address bar

  if (!expected || params.get('state') !== expected || !verifier) {
    showMessage('Sign-in could not be verified. Please try again.', true);
    return;
  }
  const response = await fetch(`${cfg.cognitoDomain}/oauth2/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      grant_type: 'authorization_code',
      client_id: cfg.clientId,
      code,
      redirect_uri: redirectUri,
      code_verifier: verifier,
    }),
  });
  if (!response.ok) {
    showMessage('Sign-in failed. Please try again.', true);
    return;
  }
  session.save(await response.json());
}

function logout() {
  session.clear();
  const params = new URLSearchParams({ client_id: cfg.clientId, logout_uri: redirectUri });
  location.assign(`${cfg.cognitoDomain}/logout?${params}`);
}

// ---- API -----------------------------------------------------------------------------------
async function api(path, options = {}) {
  if (!session.valid) { session.clear(); render(); throw new Error('Session expired, please sign in again.'); }
  const response = await fetch(cfg.apiUrl + path, {
    ...options,
    headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json', ...options.headers },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.message || `Request failed (${response.status})`);
  return body;
}

// ---- rendering (textContent only, never innerHTML: user-controlled strings cannot inject markup) ----
const $ = (id) => document.getElementById(id);

function showMessage(text, isError = false) {
  const box = $('message');
  box.textContent = text;
  box.className = isError ? 'error' : '';
}

function money(cents) { return (cents / 100).toFixed(2); }

function renderProducts() {
  const list = $('products');
  list.replaceChildren(...products.map((p) => {
    const item = document.createElement('li');
    const label = document.createElement('span');
    label.textContent = `${p.name} (${money(p.price)})`;
    const stock = document.createElement('span');
    stock.className = 'stock';
    stock.textContent = `${p.available} in stock`;
    const qty = document.createElement('input');
    qty.type = 'number'; qty.min = '0'; qty.max = '99'; qty.value = '0';
    qty.dataset.sku = p.sku;
    qty.setAttribute('aria-label', `Quantity of ${p.name}`);
    item.append(label, stock, qty);
    return item;
  }));
}

function renderOrders(orders) {
  const body = $('orders');
  body.replaceChildren(...orders.map((o) => {
    const row = document.createElement('tr');
    const cell = (text) => { const td = document.createElement('td'); td.textContent = text; return td; };

    const status = document.createElement('td');
    const badge = document.createElement('span');
    badge.className = `badge ${o.status}`;
    badge.textContent = o.status;
    status.append(badge);
    if (o.failureReason) {
      const reason = document.createElement('span');
      reason.className = 'reason';
      reason.textContent = o.failureReason;
      status.append(reason);
    }
    row.append(
      cell(o.orderId.slice(0, 8)),
      cell(o.items.map((i) => `${i.qty} x ${i.sku}`).join(', ')),
      cell(money(o.total)),
      status,
      cell(new Date(o.createdAt).toLocaleTimeString()),
    );
    return row;
  }));
}

function render() {
  const signedIn = session.valid;
  $('signed-in').hidden = !signedIn;
  $('signed-out').hidden = signedIn;
  $('login').hidden = signedIn;
  $('logout').hidden = !signedIn;
  $('user').textContent = signedIn ? (session.claims.email || '') : '';
}

// ---- behaviour -----------------------------------------------------------------------------
async function refresh() {
  try {
    const [{ orders }, catalog] = await Promise.all([api('/orders?limit=20'), api('/products')]);
    products = catalog.products;
    if (document.querySelectorAll('#products li').length !== products.length) renderProducts();
    renderOrders(orders);
    // Keep polling while the workflow is still deciding; stop when everything is final
    clearTimeout(pollTimer);
    if (orders.some((o) => o.status === 'PENDING')) pollTimer = setTimeout(refresh, POLL_MS);
  } catch (error) {
    showMessage(error.message, true);
  }
}

async function placeOrder(event) {
  event.preventDefault();
  const items = [...document.querySelectorAll('#products input')]
    .map((input) => ({ sku: input.dataset.sku, qty: Number(input.value) }))
    .filter((item) => item.qty > 0);
  if (items.length === 0) { showMessage('Choose at least one item.', true); return; }

  // One key per submit: if the network drops and we retry, the server returns the SAME order
  const key = crypto.randomUUID();
  const request = {
    method: 'POST',
    headers: { 'Idempotency-Key': key },
    body: JSON.stringify({ items, paymentToken: $('payment').value }),
  };
  try {
    let order;
    try { order = await api('/orders', request); }
    catch (error) {
      if (error instanceof TypeError) order = await api('/orders', request);   // network error: safe retry
      else throw error;
    }
    showMessage(`Order ${order.orderId.slice(0, 8)} placed. The workflow is deciding its outcome...`);
    document.querySelectorAll('#products input').forEach((input) => { input.value = '0'; });
    refresh();
  } catch (error) {
    showMessage(error.message, true);
  }
}

async function main() {
  $('login').addEventListener('click', startLogin);
  $('logout').addEventListener('click', logout);
  $('order-form').addEventListener('submit', placeOrder);
  await finishLoginIfReturning();
  render();
  if (session.valid) refresh();
}

main();
