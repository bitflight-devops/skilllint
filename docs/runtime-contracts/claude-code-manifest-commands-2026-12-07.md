# Claude Code manifest commands: 2026-12-07 documentation review

This review extends the [skill and command-file review](claude-code-skills-2026-12-06.md)
to command objects in `.claude-plugin/plugin.json`. The reviewed baseline is
`dd90d070ae595766968f2735e44abb24ed2edab4` (PR385). The
[capture inventory](claude-code-manifest-commands-2026-12-07-sources.json) freezes
the verified authority bytes. Evidence consists of official documentation and
public Skilllint scans; no authored command was executed in Claude Code.
The source-name follow-up used baseline
`3e39e2f9dc34067ce6c4dfc61c983e4376e7b062` (PR388). Forced captures of the
manifest, components, skills and troubleshooting guides retained the same
verified bytes; the linked errors and plugin CLI captures were also verified.

## Authored map checks

The [manifest Commands section](https://code.claude.com/docs/en/plugins/manifest-reference.md#commands)
defines map keys as command names after the plugin prefix. Each entry sets
exactly one of `source` or `content`. `source` names a Markdown file; the
top-level path form separately permits a directory. The optional map fields
are `description`, `argumentHint`, `model` (strings) and `allowedTools` (string
array). Existing PL002 checks own these shapes, including a directory used as
a map source. Unknown command-entry keys do not acquire invented constraints.

| Authored input | Check | Source contract |
| --- | --- | --- |
| Inline or source-backed command key | CC002 | The key is the actual invocation name; the skills guide's [refused-character rules](https://code.claude.com/docs/en/skills.md#characters-a-skill-name-cant-hold) apply to custom commands. No portable kebab-case limit or plugin skill-folder sanitization is imposed. |
| Inline `content` | CB001 | The manifest defines it as the command body. The skills guide applies [dynamic context](https://code.claude.com/docs/en/skills.md#inject-dynamic-context) to plugin custom commands, and the [errors reference](https://code.claude.com/docs/en/errors.md#no-shell-command-was-run) documents literal controls refused by either shell. No command or substitution is executed. |
| Map `allowedTools` | CB002 | The manifest defines tools usable without prompting, matching skill preapproval semantics. The [permission grammar](https://code.claude.com/docs/en/permissions.md#permission-rule-syntax) supplies the existing lexical checks for malformed or ineffective grants. This composition does not establish effective runtime permission. |

These findings identify the actual manifest and `commands.<key>` field and
carry `claude-code` scope in unfiltered output. Decoded JSON string offsets are
not JSON source coordinates: a body diagnostic has a manifest file location
without invented line/column values. Source-file body findings retain their
original Markdown coordinates. Fixes do not rewrite inline bodies or grants.
Inline injection messages retain logical body line/column context without
calling it a JSON source position. Repeated identical grant warnings within
one map entry are reported once; different entries remain distinct.

Plugin-root validation also preserves manifest ownership when a command source
is root `SKILL.md`. Explicit Claude scans validate that command once and still
report manifest defects. The separate root-skill fallback remains discoverable
when it is an actual skill rather than a registered command.

Mapped names identify their authored manifest key from root, manifest-only,
source-only, command-filtered and fix scans. The scan collector retains one
name finding per key and harness after all fixes and suppression. Different
keys sharing a source and distinct lexical plugin locations remain separate;
ordinary Markdown diagnostics retain their original multiplicity and spans.
Relative and parent path spellings normalize without resolving symlinks into
a different installed plugin location.
A source separately registered as a skill or agent retains that metadata
profile; an independent map-name check inspects its matching command aliases
even when its frontmatter is missing or malformed.

A map-key name finding uses the manifest's source-specific ignore config. A
Markdown filename-specific CC002 suppression does not suppress a name authored
in JSON. Filename-based commands still use their Markdown filename and config.
For a manifest file symlink, name suppression matches the installed
`plugin.json` path, preserving each plugin's policy rather than matching the
shared target file. Directory aliases still resolve for config lookup.
A well-shaped string source entry has a checkable key even when its file is
missing or its path is invalid: independent path findings remain, and the name
check does not imply the command loaded. Invalid source/content selection or
payload shape remains PL002-owned.

## Unresolved runtime boundaries

The reviewed command sections do not specify precedence between map fields
and source-file frontmatter, including empty overrides. The manifest's
“Metadata precedence” section describes plugin metadata from marketplace
entries; it does not resolve command metadata. File metadata and authored map
grants are reviewed independently. A file warning is not proof that a map
override loses at runtime. No effective merged listing or permission is
calculated from an assumed precedence.

Inline `content` is documented as body Markdown. The sources reviewed here do
not explicitly establish that it parses YAML frontmatter. The linter therefore
does not synthesize a Markdown file or validate YAML-looking inline text as
frontmatter. This is an evidence limit, not a claim about undocumented runtime
implementation. Model selection, shell availability, argument expansion,
session policy and substituted prompt size remain runtime-dependent.

The [troubleshooting guide](https://code.claude.com/docs/en/plugins/troubleshooting.md)
also documents `SKILL.md` children under custom command directories. That is a
separate discovery boundary: the reviewed quote does not settle those
children's invocation naming, `name`/`paths` profile or exact recursion depth.
The prewalk confirmed such a child is currently missed; no production discovery
expansion selects a metadata profile from its filename alone. The quote does
not establish arbitrary recursive flat Markdown loading.

## Repeating this review

Follow the [vendor source process](../vendor-cache.md), retain hashes and
reproduce each changed contract through public manifest/root scans. Pair
positive findings with valid controls, foreign harness filters, byte-preserving
fix checks and source-identity assertions. Resolve override semantics with new
authority before changing precedence. Run the repository's complete pre-commit
and pytest gates and obtain independent source and implementation reviews.
