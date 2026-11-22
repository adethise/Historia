// Historia capture sidecar (ADR 0003). Relays Discord to the Python recorder.
//
// It never writes evidence. It logs in with a bot token received on stdin, lists
// servers and voice channels, joins one channel, reports roster changes, and forwards
// Opus packets only for users Python has subscribed (the second consent gate). If
// stdin closes (the parent died) it leaves the channel and exits.
//
// Commands (stdin):  hello{token} ping list_guilds list_channels{guild_id}
//                    join{guild_id,channel_id} subscribe{user_id} unsubscribe{user_id}
//                    leave shutdown
// Events (stdout):   ready pong guilds channels joined join_failed subscribed
//                    unsubscribed left bye error  (replies, with "id")
//                    member_joined member_left opus decrypt_failed unmapped
//                    connection_lost guilds_changed fatal  (spontaneous)

import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { ChannelType, Client, Events, GatewayIntentBits, PermissionFlagsBits } from 'discord.js';
import { VoiceConnectionStatus, entersState, joinVoiceChannel } from '@discordjs/voice';
import { installReceiveTap } from './receive.mjs';
import {
  PROTOCOL_VERSION,
  channelTransition,
  encode,
  inviteUrl,
  lineSplitter,
  nowNs,
  redact,
} from './protocol.mjs';

const require = createRequire(import.meta.url);

function out(obj) {
  process.stdout.write(encode(obj));
}
function log(msg) {
  process.stderr.write(`${redact(msg)}\n`);
}
function versionOf(pkg) {
  try {
    return JSON.parse(readFileSync(require.resolve(`${pkg}/package.json`), 'utf8')).version;
  } catch {
    return 'unknown';
  }
}

let client = null;
let connection = null;
let current = null; // { guildId, channelId }
let leaving = false;
const allow = new Set();

function reply(id, type, fields = {}) {
  out({ id, type, ...fields });
}
function fail(id, code, message) {
  out({ id, type: 'error', code, message: redact(message ?? code) });
}

function member(m, fallbackId) {
  return {
    user_id: m?.id ?? fallbackId,
    display_name: m?.displayName ?? m?.user?.username ?? fallbackId,
    is_bot: Boolean(m?.user?.bot),
  };
}

function connectionLost(detail) {
  if (!current || leaving) return;
  out({ type: 'connection_lost', detail, t_ns: nowNs() });
  cleanupVoice();
}

function cleanupVoice() {
  allow.clear();
  const c = connection;
  connection = null;
  current = null;
  if (c && c.state.status !== VoiceConnectionStatus.Destroyed) {
    try {
      c.destroy();
    } catch {}
  }
}

async function onVoiceState(oldState, newState) {
  if (!current || newState.guild.id !== current.guildId) return;
  const userId = newState.id;
  if (userId === client.user.id) {
    if (newState.channelId !== current.channelId) connectionLost('bot left or was moved');
    return;
  }
  const change = channelTransition(oldState.channelId, newState.channelId, current.channelId);
  if (change === 'joined') {
    let m = newState.member;
    if (!m) {
      try {
        m = await newState.guild.members.fetch(userId);
      } catch {}
    }
    out({ type: 'member_joined', ...member(m, userId), t_ns: nowNs() });
  } else if (change === 'left') {
    allow.delete(userId); // Python resubscribes on rejoin if consent still holds
    out({ type: 'member_left', user_id: userId, t_ns: nowNs() });
  }
}

async function hello(id, { token }) {
  if (client) return fail(id, 'already_logged_in');
  if (!token) return fail(id, 'auth_failed', 'no token');
  client = new Client({ intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates] });
  client.on(Events.GuildCreate, () => out({ type: 'guilds_changed' }));
  client.on(Events.GuildDelete, () => out({ type: 'guilds_changed' }));
  client.on(Events.VoiceStateUpdate, (a, b) => {
    onVoiceState(a, b).catch((e) => log(`voice state handling failed: ${e?.message ?? e}`));
  });
  client.on(Events.Error, (e) => log(`client error: ${e?.message ?? e}`));
  const ready = new Promise((resolve) => client.once(Events.ClientReady, resolve));
  try {
    await client.login(token);
    await ready;
  } catch (e) {
    try {
      await client.destroy();
    } catch {}
    client = null;
    return fail(id, 'auth_failed', e?.message ?? 'login failed');
  }
  const applicationId = client.application?.id ?? client.user.id;
  reply(id, 'ready', {
    protocol: PROTOCOL_VERSION,
    bot: { id: client.user.id, username: client.user.username, tag: client.user.tag },
    application_id: applicationId,
    invite_url: inviteUrl(applicationId),
    versions: {
      node: process.version,
      'discord.js': versionOf('discord.js'),
      '@discordjs/voice': versionOf('@discordjs/voice'),
      '@snazzah/davey': versionOf('@snazzah/davey'),
    },
  });
}

function requireClient(id) {
  if (!client) {
    fail(id, 'not_logged_in');
    return false;
  }
  return true;
}

async function listChannels(id, { guild_id }) {
  if (!requireClient(id)) return;
  const guild = client.guilds.cache.get(guild_id);
  if (!guild) return fail(id, 'unknown_guild');
  const me = guild.members.me ?? (await guild.members.fetchMe());
  const channels = guild.channels.cache
    .filter((c) => c.type === ChannelType.GuildVoice)
    .sort((a, b) => a.rawPosition - b.rawPosition)
    .map((c) => {
      const perms = c.permissionsFor(me);
      return {
        id: c.id,
        name: c.name,
        can_connect: Boolean(perms?.has([PermissionFlagsBits.ViewChannel, PermissionFlagsBits.Connect])),
        members: c.members.filter((m) => m.id !== client.user.id).map((m) => member(m)),
      };
    });
  reply(id, 'channels', { guild_id, channels });
}

async function join(id, { guild_id, channel_id }) {
  if (!requireClient(id)) return;
  if (connection) return fail(id, 'already_joined');
  const guild = client.guilds.cache.get(guild_id);
  const channel = guild?.channels.cache.get(channel_id);
  if (!guild || !channel || channel.type !== ChannelType.GuildVoice) {
    return reply(id, 'join_failed', { reason: 'not a voice channel in a server the bot is in' });
  }
  leaving = false;
  current = { guildId: guild_id, channelId: channel_id };
  connection = joinVoiceChannel({
    channelId: channel_id,
    guildId: guild_id,
    group: 'historia',
    adapterCreator: guild.voiceAdapterCreator,
    selfDeaf: false,
    selfMute: true,
  });
  installReceiveTap(connection, {
    allow,
    onPacket: (p) =>
      out({
        type: 'opus',
        user_id: p.userId,
        ssrc: p.ssrc,
        seq: p.seq,
        rtp: p.rtpTs,
        t_ns: p.arrivalNs.toString(),
        data: Buffer.from(p.data).toString('base64'),
      }),
    onDecryptFailure: (f) =>
      out({ type: 'decrypt_failed', user_id: f.userId, reason: f.reason, detail: redact(f.detail).slice(0, 200), t_ns: f.arrivalNs.toString() }),
    onUnmapped: (ssrc, t) => out({ type: 'unmapped', ssrc, t_ns: t.toString() }),
  });
  connection.on('error', (e) => log(`voice connection error: ${e?.message ?? e}`));
  try {
    await entersState(connection, VoiceConnectionStatus.Ready, 20_000);
  } catch (e) {
    cleanupVoice();
    return reply(id, 'join_failed', { reason: redact(e?.message ?? 'timed out connecting to voice') });
  }
  connection.on('stateChange', (_a, b) => {
    if (b.status === VoiceConnectionStatus.Disconnected || b.status === VoiceConnectionStatus.Destroyed) {
      connectionLost(`voice connection ${b.status}`);
    }
  });
  const members = channel.members.filter((m) => m.id !== client.user.id).map((m) => member(m));
  reply(id, 'joined', {
    guild_id,
    guild_name: guild.name,
    channel_id,
    channel_name: channel.name,
    members,
    t_ns: nowNs(),
  });
}

function leave(id) {
  leaving = true;
  cleanupVoice();
  if (id !== undefined) reply(id, 'left');
}

let shuttingDown = false;
async function shutdown(id, code = 0) {
  if (shuttingDown) return;
  shuttingDown = true;
  leave();
  try {
    await client?.destroy();
  } catch {}
  if (id !== undefined) reply(id, 'bye');
  setTimeout(() => process.exit(code), 50);
}

const handlers = {
  hello,
  ping: (id) => reply(id, 'pong', { t_ns: nowNs() }),
  list_guilds: (id) => {
    if (!requireClient(id)) return;
    reply(id, 'guilds', { guilds: client.guilds.cache.map((g) => ({ id: g.id, name: g.name })) });
  },
  list_channels: listChannels,
  join,
  subscribe: (id, { user_id }) => {
    allow.add(String(user_id));
    reply(id, 'subscribed', { user_id });
  },
  unsubscribe: (id, { user_id }) => {
    allow.delete(String(user_id));
    reply(id, 'unsubscribed', { user_id });
  },
  leave: (id) => leave(id),
  shutdown: (id) => shutdown(id, 0),
};

async function onLine(line) {
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    return log('ignoring malformed command line');
  }
  const handler = handlers[msg.cmd];
  if (!handler) return fail(msg.id, 'unknown_command', String(msg.cmd));
  try {
    await handler(msg.id, msg);
  } catch (e) {
    fail(msg.id, 'internal', e?.message ?? String(e));
  }
}

process.stdin.on('data', lineSplitter((line) => void onLine(line)));
process.stdin.on('end', () => {
  log('stdin closed; shutting down');
  void shutdown(undefined, 0);
});
process.on('uncaughtException', (e) => {
  out({ type: 'fatal', message: redact(e?.message ?? String(e)) });
  log(`fatal: ${e?.stack ?? e}`);
  void shutdown(undefined, 1);
});
process.on('unhandledRejection', (e) => log(`unhandled rejection: ${e?.message ?? e}`));
log(`historia sidecar started (protocol ${PROTOCOL_VERSION}, node ${process.version})`);
