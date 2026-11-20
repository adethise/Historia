// Receive tap for @discordjs/voice 0.19.x.
//
// Replaces VoiceReceiver.onUdpMessage so that, for each allowlisted user, we get the
// decrypted Opus payload together with the RTP header fields (SSRC, sequence number,
// timestamp) and a high-resolution arrival time, which the library's
// AudioReceiveStream does not expose. Decryption is still done by the library
// (transport decryption + DAVE end-to-end decryption).
//
// Differences from the stock handler, all deliberate:
// - Only RTP Opus packets are considered; RTCP and other traffic are ignored.
// - Users not in the allowlist are never decrypted or forwarded (consent gate).
// - A decryption error never destroys anything; it is reported and counted.
// - discord.js #11653: after an MLS welcome at transition 0 the stock code tests
//   `if (this.lastTransitionId)`, which is false for 0, and rethrows instead of
//   recovering. We perform the recovery for transition 0 ourselves.
// - The first packet of a burst often arrives a few ms before Discord maps its SSRC
//   to a user (measured in the spike). The DAVE key depends on the sender's user id,
//   so such packets are held (up to HOLD_NS / HOLD_MAX per SSRC) and replayed with
//   their original arrival time once the mapping arrives; otherwise counted as lost.
//
// Must be installed synchronously right after joinVoiceChannel(), before the UDP
// socket exists, because the connection subscribes `receiver.onUdpMessage` to it.

const RTP_OPUS_PAYLOAD_TYPE = 120;
const HOLD_NS = 1_000_000_000n;
const HOLD_MAX = 50;

export function installReceiveTap(connection, { allow, onPacket, onDecryptFailure, onUnmapped }) {
  const receiver = connection.receiver;
  const held = new Map(); // ssrc -> [{ msg, arrivalNs }]

  function daveSession() {
    const state = connection.state;
    if (state.status !== 'ready') return undefined;
    return state.networking?.state?.dave;
  }

  function expire(now) {
    for (const [ssrc, list] of held) {
      while (list.length && now - list[0].arrivalNs > HOLD_NS) {
        const lost = list.shift();
        onUnmapped?.(ssrc, lost.arrivalNs);
      }
      if (!list.length) held.delete(ssrc);
    }
  }

  function handle(msg, arrivalNs, userId, ssrc) {
    receiver.speaking.onPacket(userId);
    if (!allow.has(userId)) return;
    const cd = receiver.connectionData;
    if (!(cd.encryptionMode && cd.nonceBuffer && cd.secretKey)) return;

    const seq = msg.readUInt16BE(2);
    const rtpTs = msg.readUInt32BE(4);
    let packet;
    try {
      packet = receiver.parsePacket(msg, cd.encryptionMode, cd.nonceBuffer, cd.secretKey, userId);
    } catch (error) {
      const dave = daveSession();
      if (dave && dave.lastTransitionId === 0 && !dave.reinitializing) {
        dave.recoverFromInvalidTransition(0); // the #11653 fix
      }
      onDecryptFailure?.({ userId, ssrc, seq, arrivalNs, reason: 'error', detail: String(error?.message ?? error) });
      return;
    }
    if (!packet) {
      // DAVE decrypt failed in a state the library chooses to ignore (pending
      // transition, reinitializing, or under the failure tolerance).
      onDecryptFailure?.({ userId, ssrc, seq, arrivalNs, reason: 'ignored', detail: '' });
      return;
    }
    onPacket({ userId, ssrc, seq, rtpTs, arrivalNs, data: packet });
  }

  function replay(ssrc, userId) {
    const list = held.get(ssrc);
    if (!list) return;
    held.delete(ssrc);
    for (const { msg, arrivalNs } of list) handle(msg, arrivalNs, userId, ssrc);
  }

  receiver.ssrcMap.on('create', (data) => replay(data.audioSSRC, data.userId));
  receiver.ssrcMap.on('update', (_old, data) => replay(data.audioSSRC, data.userId));

  receiver.onUdpMessage = function tappedOnUdpMessage(msg) {
    const arrivalNs = process.hrtime.bigint();
    if (msg.length <= 12) return;
    if (msg[0] >> 6 !== 2 || (msg[1] & 0x7f) !== RTP_OPUS_PAYLOAD_TYPE) return;
    const ssrc = msg.readUInt32BE(8);
    expire(arrivalNs);
    const userData = receiver.ssrcMap.get(ssrc);
    if (!userData) {
      const list = held.get(ssrc) ?? [];
      if (list.length >= HOLD_MAX) onUnmapped?.(ssrc, list.shift().arrivalNs);
      list.push({ msg: Buffer.from(msg), arrivalNs });
      held.set(ssrc, list);
      return;
    }
    handle(msg, arrivalNs, userData.userId, ssrc);
  };

  return receiver;
}
