# Claude Code command directories: 2026-12-09 review

Reviewed baseline: `c7eb166626f683e349219904358f689d090fc62e`.
This follows the [plugin alias review](claude-code-plugin-command-aliases-2026-12-08.md).
The [source inventory](claude-code-command-directories-2026-12-09-sources.json)
distinguishes official documentation from published
Linux x64 Claude Code 2.1.337 implementation evidence. No Claude session,
authored command, or shell injection was executed for this review.

## Directory registrations select capabilities

The [manifest reference](https://code.claude.com/docs/en/plugins/manifest-reference.md#commands)
accepts command paths, arrays, and maps. An explicit `commands` declaration
replaces default `commands/` discovery. The
[troubleshooting guide](https://code.claude.com/docs/en/plugins/troubleshooting.md#warning-no-commands-found-in-plugin-name-custom-directory)
explicitly expects Markdown files or `SKILL.md` in subdirectories of a custom
command directory. A map's `source` remains a Markdown file, not a collection.

The pinned implementation supplies the remaining directory behavior. `QAe`
sends default and custom command directories through `lKn` and `Hus`. Their
`jin` walker recurses, stops below a folder with a case-insensitive `SKILL.md`,
and `qli` prefers that file over its Markdown siblings. Thus:

- `custom/review/SKILL.md` is a capability in `commands: "./custom"`.
- `custom/group/review/SKILL.md` is also eligible unless an intervening
  capability folder stops traversal.
- `custom/SKILL.md` makes the collection itself a capability and stops traversal
  below it.
- A capability's sibling Markdown and descendants are supporting material;
  they are not additional discovered commands through that collection.
- Flat Markdown in other branches remains eligible.

The same registration owner must drive root discovery, command filters, direct
collection scans, and direct-source profile lookup. A containing plugin marker
alone does not register arbitrary support files or restore replaced defaults.
Explicitly linting a support file is distinct from discovering it as an active
plugin capability.

## Native behavior is a hybrid

`lKn` calls `nee` with a skill-file flag for a directory capability while its
separate `isSkillMode` flag remains false. An explicit file registration calls
the factory with the skill-file flag false, even when that file is named
`SKILL.md`. Neither filename alone nor an undifferentiated command/skill switch
describes all of these behaviors.

| Behavior | Directory capability through `commands` | Ordinary plugin `skills` directory |
| --- | --- | --- |
| Initial identity | Raw collection-relative folder path from `Vli` | Sanitized skill name from the skill loader |
| Frontmatter alias | Read; preserves the enclosing namespace | Read; preserves the enclosing namespace |
| Hooks and skill-directory metadata | Enabled by the skill-file flag | Enabled |
| Prompt base-directory prefix | Omitted by command rendering mode | Added |
| `CLAUDE_SKILL_DIR` substitution through this factory | Omitted by command rendering mode | Enabled |

For example, a child `custom/group/review/SKILL.md` starts with
`plugin:group:review`; the collection's own `custom/SKILL.md` starts with
`plugin:custom`. Refused raw folder characters are not sanitized by this
command loader. An accepted frontmatter alias cannot rescue an initially
refused registration. Alias defects belong to the Markdown field; source-map
key defects belong to the manifest.

The native hybrid profile checks shared capability metadata, raw command
identities, string aliases, hooks, and the existing body checks. It does not
apply ordinary plugin-skill folder sanitization or skill-location discovery
advice to an established command-directory capability. Canonical directory
capabilities named `SKILL.md` retain their portable comparison role in unfiltered linting. Explicit skill
registration remains a separate role rather than being erased by command
discovery.

PR005 remains informational for an explicitly registered capability folder.
Its recommendation concerns the base-directory prefix and skill-directory
substitution; it must not claim that supporting files are unavailable.

## Activation and installation limits

The plugin factory does not assign `paths`. The separately observed conditional
activation pipeline consumes a conditional-skill map populated by non-plugin
skill discovery, while plugin commands join the global list separately. This
is stronger evidence than one missing property, but it is still a bounded
review of the pinned implementation. The new hybrid profile makes no shape,
expansion, or effective-activation claim for `paths`. Existing ordinary skill
and flat-command path diagnostics are outside this change. Do not infer a
global ignored-field rule from this review.

The pinned walker skips child links and child `.mcpb-cache` directories. Its
cache-directory predicate removes the recorded invisible characters, folds
case and trims trailing dots/spaces; the explicitly submitted collection root
is exempt. Existing skilllint scan exclusions are its own policy rather than
proof of identical Claude traversal. The runtime also has traversal budgets;
this review does not turn its depth/count guards into lint policy. Containment is evaluated
against the supplied plugin tree. A source checkout cannot establish every
installed plugin's original location or post-install symlink layout.

This review does not calculate merged registration precedence or command-map
metadata overrides, parse inline-map YAML, or prove live activation/rendering.
Mixed same-source alias outcomes, ordinary plugin-skill alias bounds, and the
older full plugin-prefixed initial-name bound remain separate coverage limits.
NR001 still resolves conventional file locations rather than all command
registrations: custom flat commands, directory capabilities and map sources
can receive false missing-reference findings. This was reproduced in both the
reviewed baseline and this change and requires a separate resolver review.
Multiple differently cased skill filenames in one directory are another limit:
the pinned loader uses locale sorting before choosing one, so this review does
not claim that skilllint reproduces that collision ordering.

## Reproduce and revise

Follow the [vendor cache process](../vendor-cache.md): inspect maintained local
sources first, then force-fetch the recorded official URLs to disk and verify
their sidecars and byte hashes. All seven pages were refreshed for this review
and their content hashes matched the preceding review.

For the published implementation, obtain the exact native package with
`npm pack --ignore-scripts @anthropic-ai/claude-code-linux-x64@2.1.337` in an
audit directory. Verify registry integrity, tarball and executable hashes,
then inspect the inventory's half-open byte ranges without launching Claude.
The inventory records the current loader and downstream activation evidence;
vendor binaries and source excerpts are not committed here.

Exercise public root, collection, source and filtered routes with independent
visible controls. Check support pruning, map file-only boundaries, raw-name
versus alias attribution, explicit shared skill roles, foreign harnesses,
active-working-directory policy/ignores and unchanged fix bytes. Use the full
repository gates and independent review before merging a rule revision.
