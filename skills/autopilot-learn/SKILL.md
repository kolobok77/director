---
name: autopilot-learn
description: >-
  Record, search, pause, or end scoped operator corrections and project lessons,
  keeping verbatim operator words separate from interpretation and syncing
  durable rules to .agents/rules/autopilot-learned.md (<= 24 KB).
---

# Autopilot Learn

Use this skill whenever the operator corrects the agent, adds a rule, releases a temporary hold, or wants to inspect project memory.

## Steps

1. Classify the lesson kind:
   - **Durable** (`profile/lessons.jsonl` + `.agents/rules/autopilot-learned.md`): `general_preference`, `project_decision`.
   - **Ephemeral** (`state/lessons.jsonl`, never generalized): `temporary_instruction` (requires `ends_when` or timezone-aware `expires_at`), `exception`.
2. Call `autopilot_record_lesson` preserving exact `operator_words` separately from `interpretation`, `reason`, and `applies_when`.
3. To close a superseded lesson or released hold, call `autopilot_end_lesson(lesson_id, evidence="...")` — never delete historical records.
4. To search existing knowledge before debugging or planning, call `autopilot_search_memory(query)`.
5. Call `autopilot_sync_rules(workspace_path)` to regenerate `<workspace>/.agents/rules/autopilot-learned.md` within the 24,000-byte limit.
