# Claude Code plugin command aliases: 2026-12-08 review

The reviewed baseline is `f1ba97a24c0b59311e6003a14bff6dc77a43c4a5`
(PR389). This follow-up to the [manifest command review](claude-code-manifest-commands-2026-12-07.md)
corrects a false ignored-name warning found while investigating custom command
directories. The [source inventory](claude-code-plugin-command-aliases-2026-12-08-sources.json)
separates official guide captures from a pinned published implementation.
No Claude session, authored command or shell injection was executed.

## Plugin aliases differ from local legacy commands

The [skills frontmatter reference](https://code.claude.com/docs/en/skills.md#frontmatter-reference)
excludes `name` and `paths` specifically for files in `.claude/commands/`.
The plugin [command documentation](https://code.claude.com/docs/en/plugins/components.md#commands)
instead says command files take the same frontmatter as skills. Filename-derived
names describe the default; that statement does not prohibit an alias.

The published `@anthropic-ai/claude-code-linux-x64@2.1.337` artifact contains
inspectable embedded JavaScript. Its `QAe` loader sends flat plugin command
files to `nee` with both skill flags false. That factory still reads the
frontmatter `name` and constructs the displayed name and aliases. This positive
code path supports correcting CC004's blanket ignored-name claim. It is
implementation evidence for that version, rather than a newly documented
universal loader contract.

For an actual plugin command source, a valid authored `name` no longer receives
CC004. Refused string aliases receive CC002 fallback warnings, including names
that exceed the runtime bound after adding an established plugin namespace.
Filename and manifest-map name checks remain independent: a valid alias does
not rescue a refused loader name. A map-key defect still belongs to
`plugin.json`; a frontmatter alias defect belongs to its Markdown source.
Unfiltered findings retain `claude-code` scope. Local and unowned command
files retain their existing ignored-name behavior.

This change does not introduce a string coercion or shape constraint for plugin
aliases, calculate a merged manifest/frontmatter listing, or rewrite accepted
metadata during fixing. The catalog descriptions distinguish the contexts;
its field shapes and schema version remain unchanged.
When overlapping registrations produce both accepted and refused display
names, the source-only alias check does not assert that the alias is universally
unavailable. Per-registration alias diagnostics remain a coverage limit.

## Custom directories require a distinct profile

The [2026-12-09 command-directory review](claude-code-command-directories-2026-12-09.md)
follows up on this discovery boundary. The remaining discussion records the
scope and open questions at the time of this alias-only change.

The refreshed [troubleshooting guide](https://code.claude.com/docs/en/plugins/troubleshooting.md)
still documents `SKILL.md` children beneath custom command directories without
fully specifying their metadata profile. The pinned implementation clarifies
why selecting either existing profile wholesale would be wrong:

| Published implementation observation | Consequence for a future discovery change |
| --- | --- |
| `Hus` uses `jin` recursively and stops descending at a folder containing a skill file; `qli` selects that file over its Markdown siblings | Directory traversal must distinguish capabilities from supporting files; a one-level glob is insufficient |
| `Vli` derives command identities from the relative folder path without the normal plugin-skill sanitizer | Normal plugin skill-folder naming cannot be assumed |
| `lKn` supplies a skill-file flag from `V7o`, while `isSkillMode` remains false | The child has separate skill identity and rendering controls |
| `nee` enables some hooks and skill-directory metadata using either flag, but base-directory text and skill-directory substitution require `isSkillMode` | A complete skill profile would imply unsupported behavior |
| `jin` skips child links and has implementation traversal budgets | These are versioned implementation details, not new guideline limits or general installation-origin rules |

The same factory does not assign `paths` to either its command or normal plugin
skill results. Absence in that factory alone does not prove global activation
behavior; downstream matching needs its own review. Plugin command `paths`
semantics remain outside this alias correction, including the existing CC004
path advisory. No new custom-directory discovery or conformance claim is made.

The next discovery change needs an explicit native profile while retaining the
portable SKILL.md role where applicable. It must cover invocation names,
`name`/`paths`, supporting-file pruning, filters, explicit skill registration,
map-source file-only shape, replacements, installation-origin containment,
policy and byte-preserving fixes. Manifest override precedence and inline YAML
parsing remain separate questions.

## Reproduce the evidence

Follow the [vendor cache process](../vendor-cache.md) for the seven recorded
official sources. Six changed since the previous review; the relevant custom
directory and frontmatter scope clauses did not change. Verify actual bytes
against capture sidecars before citing them.

For implementation inspection, download the exact package with
`npm pack --ignore-scripts @anthropic-ai/claude-code-linux-x64@2.1.337` in an
audit directory. Verify the registry integrity and recorded tarball/binary
digests. The inventory records half-open byte ranges and hashes for the
embedded functions. Inspect those ranges without launching the executable.
Vendor code and binaries are not copied into this repository.

Use public root/source checks with accepted and refused aliases, local-command
controls, actual-source suppression, foreign harnesses and byte-preserving
fixes. Run the full repository gates and independent review before merging.
