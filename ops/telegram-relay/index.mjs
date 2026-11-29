// Outbound Bot API forwarding, adapted from the Diehard bot relay.
const TELEGRAM_API_ORIGIN = 'https://api.telegram.org';
const METHODS = new Map([
  ['getMe', 'GET'],
  ['getUpdates', 'GET'],
  ['sendMessage', 'POST'],
]);

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const prefix = `/bot${env.BOT_TOKEN}/`;
    const method = url.pathname.slice(prefix.length);
    if (!env.BOT_TOKEN || !url.pathname.startsWith(prefix) || !METHODS.has(method)) {
      return new Response('Not Found', {status: 404});
    }
    if (request.method !== METHODS.get(method)) {
      return new Response('Method Not Allowed', {status: 405});
    }

    const target = new URL(url.pathname + url.search, TELEGRAM_API_ORIGIN);
    const headers = new Headers();
    const contentType = request.headers.get('content-type');
    if (contentType) headers.set('content-type', contentType);
    return fetch(target, {
      method: request.method,
      headers,
      body: request.method === 'POST' ? await request.arrayBuffer() : undefined,
      redirect: 'manual',
    });
  },
};
