// JSON-lines protocol helpers shared by the sidecar and its tests.
//
// stdin  (Python -> sidecar): one command object per line: { "cmd": ..., "id": n, ... }
// stdout (sidecar -> Python): one event object per line: { "type": ..., "id"?: n, ... }
//   Replies echo the command's "id"; spontaneous events carry no id.
// stderr: human-readable log lines, always passed through redact().
//
// Monotonic times are process.hrtime.bigint() nanoseconds sent as decimal strings
// ("t_ns"); they exceed 2^53 after ~104 days of uptime.

export const PROTOCOL_VERSION = 1;

export const TOKENISH = /[A-Za-z0-9_-]{23,28}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,40}/g;

export function redact(text) {
  return String(text).replace(TOKENISH, '[REDACTED]');
}

export function encode(obj) {
  return JSON.stringify(obj) + '\n';
}

export function nowNs() {
  return process.hrtime.bigint().toString();
}

// View Channel (1 << 10) + Connect (1 << 20): all a recorder needs.
export const RECORDER_PERMISSIONS = (1n << 10n) | (1n << 20n);

export function inviteUrl(applicationId) {
  const params = new URLSearchParams({
    client_id: applicationId,
    scope: 'bot',
    permissions: RECORDER_PERMISSIONS.toString(),
  });
  return `https://discord.com/oauth2/authorize?${params}`;
}

// Splits a byte stream into lines and calls onLine for each complete one.
export function lineSplitter(onLine) {
  let buffer = '';
  return (chunk) => {
    buffer += chunk.toString('utf8');
    let index;
    while ((index = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, index).replace(/\r$/, '');
      buffer = buffer.slice(index + 1);
      if (line.trim()) onLine(line);
    }
  };
}

// Membership diff for one voice channel from a voiceStateUpdate.
// Returns 'joined', 'left', or null.
export function channelTransition(oldChannelId, newChannelId, channelId) {
  const was = oldChannelId === channelId;
  const is = newChannelId === channelId;
  if (!was && is) return 'joined';
  if (was && !is) return 'left';
  return null;
}
