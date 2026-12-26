---
name: autopilot-learn
description: >-
  Record, search, pause, or end scoped operator corrections and project lessons,
  keeping verbatim operator words separate from interpretation and syncing
  durable rules to .agents/rules/autopilot-learned.md (<= 24 KB).
---

# Autopilot Learn

Use this skill whenever the operator corrects the agent, adds a rule, releases a temporary hold, or wants to inspect project memory.

## Tooling Mode (MCP or CLI Fallback)

- **If `autopilot_*` MCP tools are available**, call them directly.
- **If running in Remote Agents without an MCP server**, bootstrap `/tmp/director` if absent (`git clone --depth=1 https://github.com/kolobok77/director /tmp/director`) and use `PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli`.

## Steps

1. Classify the lesson kind:
   - **Durable** (`profile/lessons.jsonl` + `.agents/rules/autopilot-learned.md`): `general_preference`, `project_decision`.
   - **Ephemeral** (`state/lessons.jsonl`, never generalized): `temporary_instruction` (requires `ends_when` or timezone-aware `expires_at`), `exception`.
2. Record verbatim `operator_words` separately from `interpretation`, `reason`, and `applies_when`:
   - MCP: `autopilot_record_lesson(...)`
   - CLI fallback:
     ```bash
     PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli lesson record \
       --id <id> --kind project_decision --scope project --target "$(pwd)" \
       --words "<exact operator words>" --interpretation "<rule>" --applies-when "<context>"
     ```
3. To close a superseded lesson or released hold (never delete history):
   - MCP: `autopilot_end_lesson(lesson_id, evidence="...")`
   - CLI fallback: `PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli lesson end <id> --evidence "..."`
4. To search existing knowledge before debugging or planning:
   - MCP: `autopilot_search_memory(query)`
   - CLI fallback: `PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli lesson search "<query>" --workspace .`
5. Sync durable rules to `<workspace>/.agents/rules/autopilot-learned.md` (`<= 24,000` bytes):
   - MCP: `autopilot_sync_rules(workspace_path=".")`
   - CLI fallback: `PYTHONPATH=/tmp/director/src python3 -m project_autopilot.cli learn . --sync-rules`
