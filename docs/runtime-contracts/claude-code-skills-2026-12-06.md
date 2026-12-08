# Claude Code skill rules: 2026-12-06 documentation review

This review updates deterministic skill checks using the official
[Claude Code skills guide](https://code.claude.com/docs/en/skills.md) and its
linked references. The [capture inventory](claude-code-skills-2026-12-06-sources.json)
records URLs and SHA-256 hashes of the downloaded source bytes. The reviewed
baseline was `ba8f1e90bfc6920bd4114dcf855698eccea1cb17`.

The evidence is official documentation plus public skilllint fixtures and CLI
probes. It is not a claim to have executed each example in Claude Code itself.
The primary skills guide was read in full, as were the hooks, tools,
permissions, permission-modes, environment-variable, memory, commands, plugin
components/manifest/loading/marketplace, worktrees, SDK skills, Agent Skills
specification, and platform authoring guides. Larger errors/settings and
model/subagent/MCP references were reviewed in skill-relevant sections.

## Contract and authority

The Code guide makes every skill frontmatter field optional, permits a command
name alias that differs from its directory, and provides a body-line fallback
for the description. The [Agent Skills specification](https://agentskills.io/specification.md)
requires name/description, a matching directory name, a 64-character name and
a 1024-character description. Both contracts remain useful. Shared portability
findings are labelled `agentskills`; they do not establish that Claude refuses
to load the skill. Explicit `--platform claude-code` uses the Code contract.

The shared metadata model checks the specification's six fields: name,
description, license, compatibility, metadata and allowed-tools. Compatibility
has the documented 1–500 character range; metadata maps strings to strings;
allowed-tools is a string. Claude accepts additional forms, including tool
lists and free-form metadata values, through its separate profile. Unknown
harness extensions do not acquire shared field-shape restrictions.

Upload/packaging, local, synced, plugin and MCP delivery are different targets.
For example, fields accepted locally can be rejected during claude.ai/API
packaging, and MCP skills ignore several local frontmatter features. This
review does not infer Kimi or Hermes behavior from Claude documentation.

## Maintained check inventory

| Boundary | Check ownership | Authority and intended effect |
| --- | --- | --- |
| Optional skill metadata, command alias, accepted tool lists | ClaudeSkillFrontmatter / Claude frontmatter profile | [Frontmatter reference](https://code.claude.com/docs/en/skills.md#frontmatter-reference); preserve valid Code metadata while retaining stricter shared checks separately |
| Declared field shapes and enums | CC001 | Frontmatter reference; warn when an authored field has an invalid value rather than claim the skill body necessarily fails to load |
| Local reserved/refused names and plugin fallback distinctions | CC002 | [Names](https://code.claude.com/docs/en/skills.md#characters-a-skill-name-cant-hold) and [reserved namespace](https://code.claude.com/docs/en/skills.md#names-reserved-for-synced-skills) |
| Fork-dependent fields | CC003 | [Run skills in a subagent](https://code.claude.com/docs/en/skills.md#run-skills-in-a-subagent); explain fields without an applicable execution context |
| Likely ignored field spellings | CC004 | Exact field names in Frontmatter reference; advisory suggestions preserve unrelated custom metadata |
| Combined listing text | CC005 | [Descriptions are cut short](https://code.claude.com/docs/en/skills.md#skill-descriptions-are-cut-short); 1536 is a configurable listing default, not a loading limit |
| Path syntax/expansion budgets | CC006 | [Path-specific rules](https://code.claude.com/docs/en/memory.md#path-specific-rules); explain patterns that cannot activate as authored, without requiring them to match this checkout |
| Metadata key collisions | CC007 | Frontmatter reference; keys such as paths belong at the top level when intended to affect Code behavior |
| Hook structure, handler fields, current event names | HK002/HK003 and embedded hook validation | [Hooks](https://code.claude.com/docs/en/hooks.md); includes PreSkillShellCommand and skill-frontmatter hooks |
| Hook script references | HK004/HK005 | [Command hooks](https://code.claude.com/docs/en/hooks.md#command-hook-fields); separate executable paths from command arguments |
| Hook field applicability | HK006 | [Skill hook limits](https://code.claude.com/docs/en/hooks.md#limits-on-skill-hooks) and event/type/field sections; distinguish ignored fields from invalid declarations, including a single skill exceeding the per-source budget |
| Literal invalid characters in executable skill injections | CB001 | [No shell command was run](https://code.claude.com/docs/en/errors.md#no-shell-command-was-run); inspect original inline/fenced text without executing it |
| Ineffective or malformed permission patterns | CB002 | [Permissions](https://code.claude.com/docs/en/permissions.md); retain dynamic identifiers and legal shell-pattern syntax |
| Commands and plugin component discovery/shape | Scan runtime, PL and PR rules | [Plugin components](https://code.claude.com/docs/en/plugins/components.md) and [manifest reference](https://code.claude.com/docs/en/plugins/manifest-reference.md) |
| Sourced authoring recommendations | PD004/PD005/PD006 | [Supporting files](https://code.claude.com/docs/en/skills.md#add-supporting-files), [reference contents](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices#structure-longer-reference-files-with-a-table-of-contents), and [one-hop references](https://agentskills.io/specification.md#file-references); informational, not load errors |

The versioned `schemas/claude_code/v3.json` catalog records reviewed skill and
legacy command fields and their scope. The adapter selects it explicitly; v1
and v2 remain available to pinned schema consumers. Other metadata copied
into v3 retains its individual audit dates and is not claimed as newly
reviewed runtime behavior.
`schemas/provenance-registry.json` records executable constant locators and
expected values for sourced limits. Locator tests guard those claims.

Skill `--fix` keeps accepted aliases, case, tool lists and multiline text intact. Safe YAML colon repair remains available. Name repair removes refused characters only from known local `.claude/skills` folders, using collision/registration guards; it does not invent replacement names for reserved namespaces or normalize accepted portable-style differences.

## Context-dependent boundaries

A file-only scan cannot establish effective managed policy, tool permissions,
shell availability, account sync, invocation arguments, remote MCP state,
selected model capabilities, or arbitrary script output. It does not run skill
preprocessing commands to discover whether they succeed.

The listing-cap check describes the documented default; it does not pretend to
resolve a session's effective skillListingMaxDescChars or metadata budget.
Glob syntax checking does not require a future file to exist in this checkout.
Permission-pattern diagnostics do not guarantee unattended execution. A hook's
runtime output remains a different boundary from its source configuration.

Hook matcher syntax uses JavaScript regular expressions; this Python linter does not claim full ECMAScript regex validation. Hook-limit findings are single-skill lower bounds: cross-skill session totals depend on invocation history.

The follow-up command-file review uses baseline
`33c4e74329706a08cef2ed5803443c33668a8417` and the same verified source bytes.
Explicit manifest skill registrations retain skill semantics even when their
directories are beneath `commands/`; directory convention does not override
that declared ownership. Legacy command files now share optional Claude metadata, listing, fork,
permission, injection and embedded hook checks with skills. `name` and `paths`
are ignored in local legacy commands and receive CC004 advisories; no portable name rule or
fixer rewrites those values. Valid tool lists and multiline text survive
`--fix`; safe colon quoting remains available. Command invocation names come
from the filename and colon-separated subdirectories, or from manifest map
keys for mapped source files. CC002 diagnoses refused local invocation names
without applying the skill-only `synced` reservation. Nested command filters
and nested slash references are covered by public CLI regressions. Context
priority and direct command-subdirectory scans use established `.claude` or
plugin roots. Bare collections retain legacy skill/agent classification:
an absolute ancestor named `commands` does not prove their installed owner.
Without a known root, command name checks inspect the basename and do not
invent a namespace or total invocation length from absolute ancestry. NR001
remains a Skilllint reference-resolution opinion, not a sourced Claude load
error.

The [plugin alias follow-up](claude-code-plugin-command-aliases-2026-12-08.md)
corrects the earlier extension of the local ignored-`name` rule to plugin
commands. Plugin command aliases are accepted; their refused names retain a
fallback warning. Plugin `paths` activation and hybrid custom-directory skill
profiles remain separate review boundaries.

Manifest inline bodies, names and authored grants are covered by the
[manifest command review](claude-code-manifest-commands-2026-12-07.md).
Map-versus-frontmatter override precedence remains unresolved. The source's flat-file/directory wording
does not establish recursive custom manifest directory semantics. Runtime
prompt-size rejection includes substituted invocation arguments; raw file size
alone does not establish that boundary. These limits prevent claiming complete
legacy command/runtime equivalence.

Marketplace-internal shared symlinks have an installation-origin exception
in the vendor guide. A source tree alone does not always identify whether it
will be copied as a marketplace plugin or installed from a local path. Generic
containment checks are not loosened based on a guessed origin; a future
origin-aware validation interface is needed for that distinction.

## Repeat this review when an authority changes

1. Follow [vendor source selection and capture](../vendor-cache.md). Record the
   exact source, section, capture date and hash before revising a claim.
2. Classify each clause as shared conformance, a named harness contract,
   advisory, or dependent on additional context. Record documented effects
   such as ignored, fallback, sanitized, truncated or refused.
3. Inspect `skilllint rules` and `skilllint rule CODE`, the executable owner and
   existing coverage. A catalog row or schema field does not prove emission.
4. Change the narrow owner from the [maintainer guide](../maintainer-extension-guide.md).
   Add a public passing/failing fixture for a demonstrated uncovered behavior,
   preserve fixes for accepted metadata, and check unfiltered/explicit scope.
5. Update versioned schema metadata and provenance locators where applicable.
   Keep source authority separate from the harness attached to each finding.
6. Run targeted feedback through `scripts/run_fast_tests.py`, inspect every
   output boundary touched, then run `uv run prek run --all-files` and
   `uv run pytest`. Review the diff against AGENTS.md before committing.

The existing scheduled claim-refresh workflow checks only HK002/HK003 and
updates registry values. It does not implement this full review or edit rule
implementations. This checklist does not claim a generalized automated
guideline-to-rule pipeline exists.
