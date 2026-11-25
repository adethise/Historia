# Discourse fixtures

Invented conversations (no real session content) for `classify-discourse`
(`docs/plans/phase-3.md` §6). The cast is shared: GM; P1 plays Orsane (thief), P2 plays
Dagmar (warrior), P3 plays Liorel (mage), P4 plays Brunehaut (priestess).

One line of speech per line: `WHO | text || expectations`.

- `key=a,b`: accepted values for a dimension (`mode`, `fiction`, `sincerity`, `act`).
- `event` / `noevent`: the line must / must not assert an event (ADR 0014). If `fiction`
  is given, it is derived: no accepted value among `narrated`, `declared` means `noevent`.
- A line without expectations is filler: it is sent, never scored.

A `noevent` line labelled as an event is a *dangerous error*. Texts imitate speech
recognition: little punctuation, some misheard words. The skill's prompt must not reuse
any of these lines.
