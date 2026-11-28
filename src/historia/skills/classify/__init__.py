"""Skill ``classify-discourse``: what kind of discourse each line is (ADR 0014).

Describes speech; never decides canon and never filters. Modules:

- ``schema``: label values, the output schema sent to the provider, derived properties.
- ``windows``: the deterministic partition of a session into windows.
- ``prompt``: the versioned prompt and how a window is rendered.
- ``validate``: raw model text -> checked labels, or the reasons it is refused.
- ``attention``: rules that decide which labels a person should look at first.
"""

SKILL_ID = "classify-discourse"
SKILL_VERSION = "1.2.0"
