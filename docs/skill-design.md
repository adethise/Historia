# Historia skill design

## Intent

Historia's skills convert reviewed transcript evidence into useful campaign memory.
They are independently versioned application components with explicit inputs,
structured outputs, provenance, and tests. They are not Claude Code skills and are
not tied to whichever coding assistant implements the project.

The skill system is post-MVP. Capture, transcription, and correction must be
reliable before automatic interpretation is allowed to influence campaign records.

## Why a staged pipeline

A single "summarize this session" prompt hides several materially different
judgments. It can turn a player's joke into an event, confuse a proposal with an
action, reward verbose players, and produce polished prose that cannot be traced to
evidence.

Stages keep those judgments inspectable and replaceable:

```mermaid
flowchart LR
    T[Reviewed transcript segments] --> R[1. Relevance + IC/OOC]
    R --> C[2. Claims + canon status]
    C --> X[3. Events + characters + threads]
    X --> N[4. Session/campaign notes]
    X --> L[5. Longitudinal analysis]
    N --> L
    L --> B[Spotlight + consistency reports]

    G[Prior canon + glossary] --> C
    G --> X
    G --> L
    H[Human corrections] --> R
    H --> C
    H --> X
```

Later stages consume stable IDs from earlier outputs, never just copied prose.

## Common skill contract

Each definition should contain:

```yaml
id: classify-relevance
version: 1.0.0
purpose: Distinguish campaign-relevant evidence from unrelated or ambiguous speech.
input_schema: schemas/classify-relevance.input.json
output_schema: schemas/classify-relevance.output.json
prompt_template: prompts/classify-relevance.md
allowed_context:
  - transcript_segments
  - campaign_glossary
provenance_required: true
```

Every run records:

- Skill ID/version and input/output schema versions.
- Exact input record IDs, correction revision, and context snapshot ID.
- Provider, model/version, parameters, reasoning setting if exposed, and prompt hash.
- Start/end time, status, retries, token/usage and cost data when available.
- Raw provider result, validated structured output, validation errors, and warnings.

An output item must cite one or more source spans unless the schema explicitly
marks it as a derived aggregate. It must carry uncertainty and must be able to say
"insufficient evidence."

## Stage 1: relevance and discourse mode

> The fields below were a first suggestion. The labels in use are defined in
> ADR 0014 (`docs/adr/0014-discourse-classification.md`).

Classify small context windows while returning labels per segment/span. Suggested
non-exclusive fields:

- `relevance`: campaign, mechanics, logistics, unrelated, uncertain.
- `mode`: in_character, out_of_character, narration, mixed, uncertain.
- `speech_act`: assertion, proposal, question, joke, correction, command, other.
- `fictional_status`: occurred, intended, hypothetical, reported, negated, unknown.

Keep the original text and source IDs outside the model response and join by ID.
Labels describe material; they do not gate it. Relevance depends on the consumer:
rules discussion may be noise for a narrative recap yet explain a character's
strategy, and an OOC joke is not canon yet may be a memorable quote. Each later
skill declares in its input contract which labels it selects. Never discard a span,
and never let a single label exclude it from every downstream skill.

Hard fixtures should include sarcasm, cross-talk, a joke about killing an NPC, rules
discussion using character names, a proposal never accepted, and a crucial two-line
decision surrounded by unrelated conversation.

## Stage 2: claims and canon

Extract atomic claims before deciding canon. A claim identifies subject, predicate,
object/value, time scope, modality, speaker/source, and supporting spans. Canon is a
separate assessment with an explicit basis.

Suggested canon states:

- `confirmed`: occurred or was authoritatively established.
- `provisional`: plausible interpretation pending review.
- `proposed`: intended or discussed but not established.
- `rumor`: asserted in fiction without confirmation.
- `contradicted`: conflicts with stronger evidence or later correction.
- `non_canon`: joke, hypothetical, retcon, or explicitly rejected statement.
- `uncertain`: evidence does not support a stronger state.

Never resolve conflicts solely by prose confidence. Return competing claim IDs,
supporting/contradicting spans, and why a decision needs human review. GM authority
and user-confirmed corrections may be policy inputs, but the policy must be visible
and campaign-configurable.

## Stage 3: structured extraction

Run focused skills rather than one unconstrained extractor:

- **Events:** what changed, participants, location, ordering, outcome, evidence,
  canon state, and confidence.
- **Character observations:** action, belief, relationship change, goal, reveal,
  development, and whether it concerns player or character.
- **Entities:** aliases and mentions for PCs, NPCs, factions, places, objects, and
  concepts, without premature merging.
- **Threads:** quests, promises, mysteries, threats, unresolved questions, and their
  opened/advanced/resolved states.
- **Decisions:** options, decision-makers, final choice, dissent/uncertainty, and
  consequences known at the time.

An observation is not a permanent character trait merely because it happened once.
Keep observation, interpretation, and longitudinal conclusion as separate records.

Interpretations need not be canon to be useful. "Aldric is growing protective of
Seryn" may be well supported by evidence even if no player or GM has stated it.
Such records are allowed alongside factual ones, typed as interpretation, with
supporting spans and confidence. They are never promoted to canon by repetition,
and every projection displays them as distinct from canon.

## Stage 4: notes and projections

Build readable artifacts only from cited structured records:

- Session chronology.
- Concise recap.
- Canon changes and corrections.
- Character-specific history.
- New/updated NPCs, locations, items, and factions.
- Open hooks and decisions awaiting consequences.
- Memorable quotes, subject to privacy and source verification.

Notes are projections. They can be regenerated after a transcript correction, skill
upgrade, or canon decision. A note sentence should link back through event/claim IDs
to transcript spans and playable audio.

## Stage 5: spotlight and consistency

### Spotlight balance

Do not reduce spotlight to word count. Compute transparent signals first, then ask a
skill to explain patterns cautiously:

- Speaking duration and number of turns.
- Character-focused scene duration.
- Actions or decisions initiated.
- Ideas accepted or acted upon.
- Key outcomes and character revelations.
- Interruptions, overlap, and uncertainty in attribution.

Report group/session trends, data coverage, and caveats. Avoid competitive rankings
or moral conclusions. A quiet player who makes one decisive contribution should not
vanish from the report; a verbose logistics discussion should not dominate it.

### Consistency

Compare new claims with prior, currently effective canon records. Return:

- Exact new and prior claim IDs.
- Relationship: compatible, elaboration, tension, contradiction, retcon, uncertain.
- Relevant timeline and speaker/authority context.
- Candidate explanations without choosing one unsupported explanation as fact.
- A human-review flag for meaningful conflicts.

Consistency checking must be correction-aware and temporal: characters can lie,
learn, change beliefs, use aliases, and revise plans without the fiction itself
being inconsistent.

## Source-linked corrections

Corrections form an append-only overlay. Supported targets should eventually include
participant mapping, transcript text, time bounds, entity link, claim, canon state,
event field, and note wording.

```mermaid
sequenceDiagram
    actor H as Human reviewer
    participant P as Playback/review UI
    participant C as Correction store
    participant I as Invalidation planner
    participant S as Skill runner
    participant N as Note projections

    H->>P: Select sentence and play source audio
    H->>P: Correct name / speaker / canon state
    P->>C: Append correction with source span + reason
    C->>I: Emit new correction revision
    I-->>H: Show affected derived records
    H->>I: Approve rebuild scope
    I->>S: Re-run only affected stages
    S->>N: Publish new projection revision
```

Do not cascade silently. Show what will be superseded, keep past runs available for
audit, and make current/effective revisions explicit.

## Cross-provider blind evaluation

Claude Code may author the skills, but both Anthropic Opus and OpenAI GPT should run
them on identical inputs. Both can also judge, but judging must be blinded.

```mermaid
flowchart TD
    D[Fixed transcript + skill version + rubric] --> O[Run with Opus]
    D --> G[Run with GPT]
    O --> Z[Strip provider metadata]
    G --> Z
    Z --> AB[Randomly assign Output A / Output B]
    AB --> JO[Opus judge]
    AB --> JG[GPT judge]
    AB --> HR[Human/gold reference]
    JO --> E[Evaluation record]
    JG --> E
    HR --> E
    E --> RR[Repeat with reversed order]
    RR --> P[Per-skill model recommendation]
```

Judges receive the skill objective, rubric, original permitted evidence/context, and
two anonymized outputs. They must not receive provider names, run IDs that reveal
providers, costs, or the other judge's result. Repeat a representative subset with
A/B order reversed to detect positional bias.

### Rubric

Score dimensions separately before selecting a preference:

| Dimension | Meaning | Suggested weight |
|---|---|---:|
| Factual accuracy | Faithful to source evidence; no invention | 30% |
| Canon fidelity | Separates established, proposed, uncertain, and contradicted | 20% |
| Source support | Claims have correct, sufficient citations | 15% |
| Completeness | Important developments are not omitted | 15% |
| Relevance | OOC noise does not become campaign history | 10% |
| Character fairness | Quiet but meaningful contributions remain visible | 5% |
| Narrative utility | Clear and pleasant for the group to use | 5% |

Hard constraints override the weighted total: fabricated facts, unsupported canon,
or source citations that do not support the claim can disqualify an output. Factual
accuracy outranks prose quality.

Store scores, rationales, preference/tie, confidence, order, judge identity, rubric
version, and adjudication. Agreement between AI judges is evidence, not proof; model
families may prefer characteristic styles even under blinding.

## Reference test set

Maintain 10–20 short, synthetic or permission-cleared transcript fixtures with human
annotations. Include difficult patterns:

- Joke versus real action.
- Hypothetical plan versus later chosen action.
- Important quiet contribution versus extended low-impact speech.
- In-character lie versus out-of-character fact.
- GM correction or retcon.
- Overlap and uncertain speaker attribution.
- Fantasy-name STT error corrected by a reviewer.
- Conflicting memories across sessions.

Gold annotations should mark expected inclusions, forbidden conclusions, accepted
alternatives, source spans, and ambiguity. Never use private campaign recordings as
shared fixtures without explicit permission.

## Choosing models

Choose per skill and skill version. GPT may be better for one stage, Opus for
another, and a smaller model sufficient for relevance filtering. Track quality,
latency, cost, failure rate, schema compliance, and human correction burden.

Do not automatically switch a production skill because of one evaluation. Require a
representative dataset, stability across order reversal and judges, and a recorded
human decision. Keep the previous provider configuration available for rollback.
