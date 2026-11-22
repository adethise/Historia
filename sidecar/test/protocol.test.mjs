import { test } from 'node:test';
import assert from 'node:assert/strict';
import { channelTransition, encode, inviteUrl, lineSplitter, redact } from '../src/protocol.mjs';

const FAKE = 'M' + 'a'.repeat(25) + '.' + 'b'.repeat(6) + '.' + 'c'.repeat(30);

test('redact removes token-shaped strings', () => {
  assert.equal(redact(`login with ${FAKE} now`), 'login with [REDACTED] now');
});

test('encode produces one JSON line', () => {
  assert.equal(encode({ type: 'pong', id: 1 }), '{"type":"pong","id":1}\n');
});

test('lineSplitter handles partial chunks and CRLF', () => {
  const lines = [];
  const feed = lineSplitter((l) => lines.push(l));
  feed(Buffer.from('{"a":1}\r\n{"b"'));
  feed(Buffer.from(':2}\n\n'));
  assert.deepEqual(lines, ['{"a":1}', '{"b":2}']);
});

test('invite URL asks only for View Channel and Connect', () => {
  const url = new URL(inviteUrl('123'));
  assert.equal(url.searchParams.get('client_id'), '123');
  assert.equal(url.searchParams.get('scope'), 'bot');
  assert.equal(url.searchParams.get('permissions'), String((1 << 10) + (1 << 20)));
});

test('channelTransition', () => {
  assert.equal(channelTransition(null, 'c', 'c'), 'joined');
  assert.equal(channelTransition('c', null, 'c'), 'left');
  assert.equal(channelTransition('c', 'other', 'c'), 'left');
  assert.equal(channelTransition('x', 'y', 'c'), null);
  assert.equal(channelTransition('c', 'c', 'c'), null);
});
