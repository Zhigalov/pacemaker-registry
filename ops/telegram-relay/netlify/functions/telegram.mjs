import { createHash, timingSafeEqual } from 'node:crypto';
import relay from '../../index.mjs';

export const config = {path: '/*'};

export default function telegram(request) {
  const expected = process.env.BOT_TOKEN_SHA256 || '';
  const token = new URL(request.url).pathname.match(/^\/bot([0-9]+:[A-Za-z0-9_-]+)\//)?.[1];
  if (!token || !/^[a-f0-9]{64}$/.test(expected)) {
    return new Response('Not Found', {status: 404});
  }
  const digest = createHash('sha256').update(token).digest();
  if (!timingSafeEqual(digest, Buffer.from(expected, 'hex'))) {
    return new Response('Not Found', {status: 404});
  }
  return relay.fetch(request, {BOT_TOKEN: token});
}
