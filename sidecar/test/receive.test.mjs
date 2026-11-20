// Guards: recording a non-consented user, losing burst starts, and the #11653
// transition-0 failure destroying a speaker's audio.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { installReceiveTap } from '../src/receive.mjs';

function rtp({ ssrc, seq = 1, ts = 960, pt = 120, payload = [1, 2, 3] }) {
  const b = Buffer.alloc(12 + payload.length);
  b[0] = 0x80;
  b[1] = pt;
  b.writeUInt16BE(seq, 2);
  b.writeUInt32BE(ts, 4);
  b.writeUInt32BE(ssrc, 8);
  Buffer.from(payload).copy(b, 12);
  return b;
}

function fakeConnection({ parse } = {}) {
  const map = new Map();
  const ssrcMap = new EventEmitter();
  ssrcMap.get = (s) => map.get(s);
  ssrcMap.set = (s, userId) => {
    const data = { audioSSRC: s, userId };
    map.set(s, data);
    ssrcMap.emit('create', data);
  };
  const dave = {
    lastTransitionId: undefined,
    reinitializing: false,
    recovered: [],
    recoverFromInvalidTransition(id) {
      this.recovered.push(id);
    },
  };
  const speaking = { packets: [], onPacket(u) { this.packets.push(u); } };
  const receiver = {
    ssrcMap,
    speaking,
    connectionData: { encryptionMode: 'aead_aes256_gcm_rtpsize', nonceBuffer: Buffer.alloc(12), secretKey: new Uint8Array(32) },
    parsePacket: parse ?? ((msg) => msg.subarray(12)),
    onUdpMessage: () => assert.fail('stock handler must be replaced'),
  };
  return { receiver, dave, connection: { receiver, state: { status: 'ready', networking: { state: { dave } } } } };
}

function collect(conn, allow) {
  const out = { packets: [], failures: [], unmapped: [] };
  installReceiveTap(conn, {
    allow: new Set(allow),
    onPacket: (p) => out.packets.push(p),
    onDecryptFailure: (f) => out.failures.push(f),
    onUnmapped: (s) => out.unmapped.push(s),
  });
  return out;
}

test('forwards RTP header fields and decrypted payload for allowlisted users', () => {
  const { connection, receiver } = fakeConnection();
  const out = collect(connection, ['u1']);
  receiver.ssrcMap.set(7, 'u1');
  receiver.onUdpMessage(rtp({ ssrc: 7, seq: 42, ts: 123456 }));
  assert.equal(out.packets.length, 1);
  const p = out.packets[0];
  assert.deepEqual([p.userId, p.ssrc, p.seq, p.rtpTs], ['u1', 7, 42, 123456]);
  assert.deepEqual([...p.data], [1, 2, 3]);
  assert.equal(typeof p.arrivalNs, 'bigint');
});

test('never decrypts or forwards users outside the allowlist', () => {
  let parsed = 0;
  const { connection, receiver } = fakeConnection({ parse: (m) => { parsed++; return m.subarray(12); } });
  const out = collect(connection, ['u1']);
  receiver.ssrcMap.set(8, 'stranger');
  receiver.onUdpMessage(rtp({ ssrc: 8 }));
  assert.equal(out.packets.length, 0);
  assert.equal(parsed, 0);
  assert.deepEqual(receiver.speaking.packets, ['stranger']); // speaking indicator still works
});

test('ignores RTCP and non-Opus payload types', () => {
  const { connection, receiver } = fakeConnection();
  const out = collect(connection, ['u1']);
  receiver.ssrcMap.set(7, 'u1');
  receiver.onUdpMessage(rtp({ ssrc: 7, pt: 200 }));
  receiver.onUdpMessage(rtp({ ssrc: 99, pt: 72 }));
  assert.equal(out.packets.length, 0);
  assert.equal(out.unmapped.length, 0);
});

test('holds packets that arrive before the SSRC mapping and replays them in order', () => {
  const { connection, receiver } = fakeConnection();
  const out = collect(connection, ['u1']);
  receiver.onUdpMessage(rtp({ ssrc: 5, seq: 1 }));
  receiver.onUdpMessage(rtp({ ssrc: 5, seq: 2 }));
  assert.equal(out.packets.length, 0);
  receiver.ssrcMap.set(5, 'u1');
  receiver.onUdpMessage(rtp({ ssrc: 5, seq: 3 }));
  assert.deepEqual(out.packets.map((p) => p.seq), [1, 2, 3]);
  assert.ok(out.packets[0].arrivalNs < out.packets[2].arrivalNs, 'original arrival time kept');
});

test('a held packet for a non-allowlisted user is still never forwarded', () => {
  const { connection, receiver } = fakeConnection();
  const out = collect(connection, ['u1']);
  receiver.onUdpMessage(rtp({ ssrc: 5 }));
  receiver.ssrcMap.set(5, 'stranger');
  assert.equal(out.packets.length, 0);
});

test('decrypt errors are reported, not thrown, and later packets still flow', () => {
  let fail = true;
  const { connection, receiver } = fakeConnection({
    parse: (m) => { if (fail) throw new Error('DecryptionFailed(UnencryptedWhenPassthroughDisabled)'); return m.subarray(12); },
  });
  const out = collect(connection, ['u1']);
  receiver.ssrcMap.set(7, 'u1');
  assert.doesNotThrow(() => receiver.onUdpMessage(rtp({ ssrc: 7, seq: 1 })));
  fail = false;
  receiver.onUdpMessage(rtp({ ssrc: 7, seq: 2 }));
  assert.equal(out.failures.length, 1);
  assert.equal(out.failures[0].reason, 'error');
  assert.deepEqual(out.packets.map((p) => p.seq), [2]);
});

test('#11653: a decrypt error at transition 0 triggers recovery', () => {
  const { connection, receiver, dave } = fakeConnection({ parse: () => { throw new Error('decrypt'); } });
  dave.lastTransitionId = 0;
  collect(connection, ['u1']);
  receiver.ssrcMap.set(7, 'u1');
  receiver.onUdpMessage(rtp({ ssrc: 7 }));
  assert.deepEqual(dave.recovered, [0]);
});

test('ignored DAVE failures (null result) are counted', () => {
  const { connection, receiver } = fakeConnection({ parse: () => null });
  const out = collect(connection, ['u1']);
  receiver.ssrcMap.set(7, 'u1');
  receiver.onUdpMessage(rtp({ ssrc: 7 }));
  assert.equal(out.failures[0].reason, 'ignored');
  assert.equal(out.packets.length, 0);
});
