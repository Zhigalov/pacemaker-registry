const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const test = require('node:test');

const worker = import('../ops/telegram-relay/index.mjs').then(module => module.default);
const env = {BOT_TOKEN: '123:worker-test-token'};
const prefix = 'https://relay.example/bot' + env.BOT_TOKEN + '/';

test('forwards only the configured bot and the permitted operations', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('ok'));
  const relay = await worker;
  assert.equal((await relay.fetch(new Request(prefix + 'getMe'), {})).status, 404);
  assert.equal((await relay.fetch(new Request('https://relay.example/bot123:other/getMe'), env)).status, 404);
  assert.equal((await relay.fetch(new Request(prefix + 'setWebhook'), env)).status, 404);
  assert.equal((await relay.fetch(new Request('https://relay.example/webhook', {method:'POST'}), env)).status, 404);
  assert.equal((await relay.fetch(new Request(prefix + 'sendMessage'), env)).status, 405);
  assert.equal(fetch.mock.callCount(), 0);
});

test('forwards notifications and lookups to Telegram and returns the upstream response', async t => {
  const upstream = new Response('telegram response', {status: 429});
  const fetch = t.mock.method(globalThis, 'fetch', async () => upstream);
  const relay = await worker;
  const body = '{"chat_id":"-1","text":"test"}';
  const response = await relay.fetch(new Request(prefix + 'sendMessage', {
    method: 'POST', body, headers: {'content-type':'application/json', 'cookie':'ignore=1'},
  }), env);
  assert.equal(response, upstream);
  const [target, options] = fetch.mock.calls[0].arguments;
  assert.equal(target.href, 'https://api.telegram.org/bot123:worker-test-token/sendMessage');
  assert.equal(options.method, 'POST');
  assert.equal(options.redirect, 'manual');
  assert.equal(new TextDecoder().decode(options.body), body);
  assert.deepEqual([...options.headers], [['content-type', 'application/json']]);

  await relay.fetch(new Request(prefix + 'getUpdates?timeout=0&limit=100'), env);
  const [lookup] = fetch.mock.calls[1].arguments;
  assert.equal(lookup.href, 'https://api.telegram.org/bot123:worker-test-token/getUpdates?timeout=0&limit=100');
});

test('Netlify validates the bot token digest and uses the same Bot API allowlist', async t => {
  const {default: relay} = await import('../ops/telegram-relay/netlify/functions/telegram.mjs');
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('ok'));
  const previous = process.env.BOT_TOKEN_SHA256;
  process.env.BOT_TOKEN_SHA256 = createHash('sha256').update(env.BOT_TOKEN).digest('hex');
  t.after(() => {
    if (previous === undefined) delete process.env.BOT_TOKEN_SHA256;
    else process.env.BOT_TOKEN_SHA256 = previous;
  });
  assert.equal((await relay(new Request('https://relay.example/bot123:other/getMe'))).status, 404);
  assert.equal((await relay(new Request(prefix + 'setWebhook'))).status, 404);
  assert.equal((await relay(new Request(prefix + 'sendMessage', {method: 'POST', body: '{}'}))).status, 200);
  assert.equal(fetch.mock.callCount(), 1);
});
