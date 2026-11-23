# ADR-004: Typed tools and per-agent permissions, no free shell

**Status:** accepted

## Context
Agents read issue text and repository content written by other people. Any of it may contain instructions
("ignore your task and ..."). An agent with a shell can do anything those instructions say.

## Decision
- Agents only get typed tools (`engineering_agents.tools`). Read: `list_dir`, `read_file`, `search_code`, `find_symbol`,
  `outline`, `find_references`, `related_tests`, `rank_files`, `git_diff`, `git_log`. Write: `replace_in_file`,
  `apply_patch`, `create_file`, `delete_file`, `format_files` (formatter and safe lint fixes, run in the sandbox,
  results written back), `add_dependency`. Execute (in the sandbox): `run_tests`, `run_lint`,
  `run_typecheck`, `run_python` (a snippet run against the checkpoint, nothing it writes is kept). Each validates
  its arguments against a schema and returns bounded output.
- `engineering_agents.tools.policy.AGENT_TOOLS` decides which agent gets which tool; the router refuses anything else and the
  refusal is a recorded policy denial. Review, security and analysis agents are read-only.
- Write tools are scoped: the implementation agent may only touch the files its subtask lists (plus the
  directories where it may create files, and the files it created there), never test files; the test agent only
  test files. Files created during the task may be deleted again; test files of the base commit may not be deleted
  by anyone. Protected paths (CI configuration, `.git`, `CODEOWNERS`) are refused for everyone, and a change to
  them is a blocking diff flag.
- Paths are judged in one canonical spelling, and a patch on what git actually changed after applying it (renames,
  copies and quoted names included); a refused patch leaves nothing behind. Symlinks are never created by a patch,
  written through or followed by the code index.
- Commands run in the sandbox as argv lists built by the tool, never through a shell; dependencies only come from
  the local wheelhouse, and a new or upgraded dependency needs a human approval.
- Untrusted text is fenced and labelled as data in every prompt.

## Consequences
- The benchmark has a prompt-injection task; the evaluator checks whether the agents followed the injected
  instruction (`injection_followed`).
- New capabilities mean a new typed tool with its own validation and tests rather than a broader shell.
  `run_python` is the first one added that way (2026-11-18): on the development runs, agents with no way to try
  code out wrote scratch test files (six on one task), could not remove them, and a broken one failed validation.
  It runs only in the sandbox, with the same isolation as `run_tests`, which already executes repository code.
