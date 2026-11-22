// Capture spike (Phase 1, increment 2). Not production code.
//
// One recorder bot and two emitter bots in the test voice channel:
//   1. Emitters join first, so they are already connected when the recorder joins
//      (the discord.js #11653 condition).
//   2. The recorder joins and taps receive for the two emitter IDs only.
//   3. A scripted schedule plays known Ogg Opus tones, with overlap, a
//      disconnect/rejoin of emitter B, and silence gaps.
//   4. Every received packet (RTP header fields, arrival time, payload) and every
//      emitter play time goes to events.jsonl, analysed by scripts/spike_analyze.py.
//
// Usage: node spike/spike.mjs <tones dir> <output dir>
// Reads HISTORIA_TEST_* from ../.env. Never logs tokens.

import { createReadStream, mkdirSync, readFileSync, writeFileSync, appendFileSync } from 'node:fs';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Client, Events, GatewayIntentBits } from 'discord.js';
import {
  AudioPlayerStatus,
  StreamType,
  VoiceConnectionStatus,
  createAudioPlayer,
  createAudioResource,
  entersState,
  generateDependencyReport,
  joinVoiceChannel,
} from '@discordjs/voice';
import { installReceiveTap } from '../src/receive.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const [tonesDir, outDir] = process.argv.slice(2).map((p) => resolve(p));
if (!tonesDir || !outDir) {
  console.error('usage: node spike/spike.mjs <tones dir> <output dir>');
  process.exit(2);
}

function loadEnv() {
  const env = {};
  try {
    for (const line of readFileSync(join(here, '..', '..', '.env'), 'utf8').split(/\r?\n/)) {
      const m = line.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*)\s*$/);
      if (m) env[m[1]] = m[2].replace(/^['"]|['"]$/g, '');
    }
  } catch {}
  for (const [k, v] of Object.entries(process.env)) if (k.startsWith('HISTORIA_TEST_')) env[k] = v;
  return env;
}

const env = loadEnv();
const guildId = env.HISTORIA_TEST_GUILD_ID;
const channelId = env.HISTORIA_TEST_CHANNEL_ID;

mkdirSync(outDir, { recursive: true });
const eventsPath = join(outDir, 'events.jsonl');
writeFileSync(eventsPath, '');
const T0 = process.hrtime.bigint();
const rel = (t) => Number(t - T0); // ns since spike start
function record(obj) {
  appendFileSync(eventsPath, JSON.stringify(obj) + '\n');
}
const TOKENISH = /[A-Za-z0-9_-]{23,28}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,40}/g;
function log(msg) {
  const line = `[${(rel(process.hrtime.bigint()) / 1e9).toFixed(3)}] ${String(msg).replace(TOKENISH, '[REDACTED]')}`;
  console.log(line);
}
const DAVE_DEBUG = /transition|epoch|decrypt|dave|mls|downgrad|upgrad|passthrough|welcome|commit/i;
function daveDebug(who) {
  return (message) => {
    const m = String(message);
    // Raw voice-gateway payloads carry the session secret key and token: never log them.
    if (m.includes('[WS]') || /token|secret|key/i.test(m) || !DAVE_DEBUG.test(m)) return;
    const clean = m.replace(TOKENISH, '[REDACTED]').slice(0, 300);
    record({ type: 'dave_debug', who, t: rel(process.hrtime.bigint()), msg: clean });
  };
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function login(token, label) {
  const client = new Client({ intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates] });
  const ready = new Promise((r) => client.once(Events.ClientReady, r));
  await client.login(token);
  await ready;
  log(`${label} logged in as ${client.user.tag}`);
  return client;
}

async function joinChannel(client, group, { selfDeaf, selfMute }) {
  const guild = await client.guilds.fetch(guildId);
  const connection = joinVoiceChannel({
    channelId,
    guildId,
    group,
    adapterCreator: guild.voiceAdapterCreator,
    selfDeaf,
    selfMute,
    debug: true,
  });
  connection.on('debug', daveDebug(group));
  connection.on('stateChange', (a, b) => {
    record({ type: 'connection_state', who: group, from: a.status, to: b.status, t: rel(process.hrtime.bigint()) });
  });
  connection.on('error', (e) => log(`${group} connection error: ${e.message}`));
  return connection;
}

async function play(connection, who, file) {
  const player = createAudioPlayer();
  connection.subscribe(player);
  const requested = process.hrtime.bigint();
  const done = new Promise((resolveDone) => {
    player.on('stateChange', (a, b) => {
      if (b.status === AudioPlayerStatus.Playing && a.status !== AudioPlayerStatus.Playing) {
        record({ type: 'emitter_playing', who, file, t: rel(process.hrtime.bigint()), requested: rel(requested) });
      }
      if (b.status === AudioPlayerStatus.Idle && a.status !== AudioPlayerStatus.Idle) {
        record({ type: 'emitter_idle', who, file, t: rel(process.hrtime.bigint()) });
        resolveDone();
      }
    });
  });
  player.on('error', (e) => log(`${who} player error: ${e.message}`));
  player.play(createAudioResource(createReadStream(join(tonesDir, file)), { inputType: StreamType.OggOpus }));
  return done;
}

async function main() {
  record({ type: 'meta', node: process.version, dependencies: generateDependencyReport().replace(TOKENISH, '[REDACTED]') });

  const [rec, emA, emB] = await Promise.all([
    login(env.HISTORIA_TEST_RECORDER_TOKEN, 'recorder'),
    login(env.HISTORIA_TEST_EMITTER_A_TOKEN, 'emitter A'),
    login(env.HISTORIA_TEST_EMITTER_B_TOKEN, 'emitter B'),
  ]);
  const ids = { A: emA.user.id, B: emB.user.id, recorder: rec.user.id };
  record({ type: 'ids', ...ids });

  // 1. Join order: emitters first by default (the #11653 condition), or the
  //    recorder first with --recorder-first.
  const recorderFirst = process.argv.includes('--recorder-first');
  record({ type: 'order', recorderFirst });
  let connA;
  let connB;
  async function joinEmitters() {
    connA = await joinChannel(emA, 'emitterA', { selfDeaf: true, selfMute: false });
    connB = await joinChannel(emB, 'emitterB', { selfDeaf: true, selfMute: false });
    await Promise.all([
      entersState(connA, VoiceConnectionStatus.Ready, 30_000),
      entersState(connB, VoiceConnectionStatus.Ready, 30_000),
    ]);
    log('emitters connected');
  }
  if (!recorderFirst) {
    await joinEmitters();
    await sleep(2000);
  }

  // 2. Recorder joins with the receive tap; allowlist = the emitters only.
  const allow = new Set([ids.A, ids.B]);
  const counts = { packets: 0, decryptFailures: 0, unmapped: 0 };
  const recConn = await joinChannel(rec, 'recorder', { selfDeaf: false, selfMute: true });
  installReceiveTap(recConn, {
    allow,
    onPacket: (p) => {
      counts.packets++;
      record({
        type: 'opus',
        user: p.userId,
        ssrc: p.ssrc,
        seq: p.seq,
        rtp: p.rtpTs,
        t: rel(p.arrivalNs),
        data: Buffer.from(p.data).toString('base64'),
      });
    },
    onDecryptFailure: (f) => {
      counts.decryptFailures++;
      record({ type: 'decrypt_failed', user: f.userId, ssrc: f.ssrc, seq: f.seq, t: rel(f.arrivalNs), reason: f.reason, detail: f.detail.slice(0, 200) });
    },
    onUnmapped: (ssrc, t) => {
      counts.unmapped++;
      record({ type: 'unmapped', ssrc, t: rel(t) });
    },
  });
  recConn.receiver.ssrcMap.on('create', (d) => record({ type: 'ssrc_mapped', user: d.userId, ssrc: d.audioSSRC, t: rel(process.hrtime.bigint()) }));
  recConn.receiver.speaking.on('start', (u) => record({ type: 'speaking_start', user: u, t: rel(process.hrtime.bigint()) }));
  recConn.receiver.speaking.on('end', (u) => record({ type: 'speaking_end', user: u, t: rel(process.hrtime.bigint()) }));
  await entersState(recConn, VoiceConnectionStatus.Ready, 30_000);
  const readyT = rel(process.hrtime.bigint());
  record({ type: 'recorder_ready', t: readyT });
  log('recorder connected');
  if (recorderFirst) await joinEmitters();
  log('starting schedule');
  await sleep(1000);

  // 3. Schedule.
  const at = (ms) => sleep(Math.max(0, ms - (rel(process.hrtime.bigint()) - readyT) / 1e6));
  const jobs = [];
  await at(2000);
  jobs.push(play(connA, 'A', 'a_440_3s.ogg'));
  await at(3500);
  jobs.push(play(connB, 'B', 'b_660_3s.ogg')); // overlaps A by ~1.5 s
  await at(8000);
  // A short pause (~0.6 s) after this tone: senders do not advance RTP over it.
  jobs.push(
    play(connA, 'A', 'a_550_2s.ogg')
      .then(() => sleep(600))
      .then(() => play(connA, 'A', 'a_550_05s.ogg')),
  );
  await at(11000);
  record({ type: 'emitter_leave', who: 'B', t: rel(process.hrtime.bigint()) });
  connB.destroy();
  await at(13000);
  connB = await joinChannel(emB, 'emitterB', { selfDeaf: true, selfMute: false });
  await entersState(connB, VoiceConnectionStatus.Ready, 30_000);
  record({ type: 'emitter_rejoined', who: 'B', t: rel(process.hrtime.bigint()) });
  await at(15000);
  jobs.push(play(connB, 'B', 'b_660_3s.ogg'));
  await Promise.all(jobs);
  await at(20000);

  record({ type: 'end', t: rel(process.hrtime.bigint()), counts });
  log(`done: ${JSON.stringify(counts)}`);
  for (const c of [recConn, connA, connB]) c.destroy();
  for (const client of [rec, emA, emB]) await client.destroy();
}

const timeout = setTimeout(() => {
  log('spike timed out');
  record({ type: 'timeout', t: rel(process.hrtime.bigint()) });
  process.exit(3);
}, 120_000);

main()
  .then(() => {
    clearTimeout(timeout);
    process.exit(0);
  })
  .catch((e) => {
    log(`spike failed: ${e?.stack ?? e}`);
    process.exit(1);
  });
