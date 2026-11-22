// Emitter helper for the live end-to-end test (tests/live). Test tooling only.
//
// Logs in the two emitter bots from ../.env, joins the test voice channel, prints
// {"type":"ready","ids":{...}}, waits for a "go" line on stdin, then plays a fixed
// schedule and prints {"type":"emitter_playing","who","t_ns"} for each tone and
// {"type":"done"} at the end. Times are process.hrtime.bigint() strings.
//
// Usage: node spike/emit.mjs <tones dir>

import { createReadStream, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Client, Events, GatewayIntentBits } from 'discord.js';
import {
  AudioPlayerStatus,
  StreamType,
  VoiceConnectionStatus,
  createAudioPlayer,
  createAudioResource,
  entersState,
  joinVoiceChannel,
} from '@discordjs/voice';
import { lineSplitter, redact } from '../src/protocol.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const tones = resolve(process.argv[2] ?? '.');
const env = {};
try {
  for (const line of readFileSync(join(here, '..', '..', '.env'), 'utf8').split(/\r?\n/)) {
    const m = line.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*)\s*$/);
    if (m) env[m[1]] = m[2].replace(/^['"]|['"]$/g, '');
  }
} catch {}
for (const [k, v] of Object.entries(process.env)) if (k.startsWith('HISTORIA_TEST_')) env[k] = v;

const out = (o) => process.stdout.write(JSON.stringify(o) + '\n');
const log = (m) => process.stderr.write(redact(m) + '\n');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const now = () => process.hrtime.bigint().toString();

async function login(token) {
  const c = new Client({ intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates] });
  const ready = new Promise((r) => c.once(Events.ClientReady, r));
  await c.login(token);
  await ready;
  return c;
}

async function joinCh(client, group) {
  const guild = await client.guilds.fetch(env.HISTORIA_TEST_GUILD_ID);
  const conn = joinVoiceChannel({
    channelId: env.HISTORIA_TEST_CHANNEL_ID,
    guildId: guild.id,
    group,
    adapterCreator: guild.voiceAdapterCreator,
    selfDeaf: true,
    selfMute: false,
  });
  await entersState(conn, VoiceConnectionStatus.Ready, 30_000);
  return conn;
}

function play(conn, who, file) {
  const player = createAudioPlayer();
  conn.subscribe(player);
  return new Promise((resolveDone) => {
    player.on('stateChange', (a, b) => {
      if (b.status === AudioPlayerStatus.Playing && a.status !== AudioPlayerStatus.Playing) {
        out({ type: 'emitter_playing', who, file, t_ns: now() });
      }
      if (b.status === AudioPlayerStatus.Idle && a.status !== AudioPlayerStatus.Idle) resolveDone();
    });
    player.on('error', (e) => log(`player error: ${e.message}`));
    player.play(createAudioResource(createReadStream(join(tones, file)), { inputType: StreamType.OggOpus }));
  });
}

async function main() {
  const [a, b] = await Promise.all([
    login(env.HISTORIA_TEST_EMITTER_A_TOKEN),
    login(env.HISTORIA_TEST_EMITTER_B_TOKEN),
  ]);
  let connA = await joinCh(a, 'emitA');
  let connB = await joinCh(b, 'emitB');
  out({ type: 'ready', ids: { A: a.user.id, B: b.user.id } });

  await new Promise((r) => process.stdin.on('data', lineSplitter((l) => l.trim() === 'go' && r())));
  const t0 = Date.now();
  const at = (ms) => sleep(Math.max(0, ms - (Date.now() - t0)));
  const jobs = [];
  await at(500);
  jobs.push(play(connA, 'A', 'a_440_3s.ogg'));
  await at(2000);
  jobs.push(play(connB, 'B', 'b_660_3s.ogg'));
  await at(6000);
  out({ type: 'emitter_leave', who: 'B', t_ns: now() });
  connB.destroy();
  await at(7500);
  connB = await joinCh(b, 'emitB');
  out({ type: 'emitter_rejoined', who: 'B', t_ns: now() });
  await at(8500);
  jobs.push(play(connB, 'B', 'b_660_3s.ogg'));
  await Promise.all(jobs);
  await sleep(500);
  out({ type: 'done' });
  connA.destroy();
  connB.destroy();
  await a.destroy();
  await b.destroy();
  process.exit(0);
}

setTimeout(() => {
  log('emitter helper timed out');
  process.exit(3);
}, 90_000);
main().catch((e) => {
  log(`emitter helper failed: ${e?.stack ?? e}`);
  process.exit(1);
});
