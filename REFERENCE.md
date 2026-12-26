# GalaxyScriptCompiler reference

[Back to the README](README.en.md) · [简体中文](REFERENCE.zh-CN.md)

[Generation and builds](#offline-generation-and-builds) · [Dependencies](#offline-inspection) · [Map modes](#map-modes) · [Automation](#for-ai-agents-and-ci) · [Examples](#command-examples) · [Diagnostics](#diagnostic-status--coverage)

## Offline generation and builds

```powershell
GalaxyScriptCompiler export-script Dev.SC2Map -o MapScript.galaxy --json
GalaxyScriptCompiler build-map Dev.SC2Map -o Test.SC2Map --trigger-locale enUS --json
```

Edit Triggers, custom script sources and referenced project files. The complete build regenerates MapScript.galaxy, discarding edits made only to the old main. It can create a missing entry. It checks save passes, writes the ordinary output and generated CustomAI scripts to a new copy, checks each wave separately and compiles the saved entry at its destination. Keep output paths outside the source, with new filenames. The original map stays unchanged.

In Python, `generate_scripts(path)` returns the save check and a dictionary of verified logical filenames to bytes. Empty output means generation failed or remained unverified. Check `result.source["generation"]["issues"]`. Use `export_map_script(source, output)` for the main file alone. Use `build_map(source, output)` for a complete local build. Python and GalaxyScriptCompiler default to complete.

Require `status=ready_for_test` for automatic handoff. A complete build also reports `compile_verified`, `companions_verified`, member digests and per-pass checks. Read `review_reasons` for needs_review. A file may already exist if a final check fails. Check status even when published is true. Neither command starts the game or publishes online.

For a standalone export require `status=exported`. A legal string lookup can still target a trigger omitted from the ordinary script. For `needs_review` inspect `generation.unresolved_callbacks` and the original trigger objects. A successful compile does not prove a runtime lookup succeeds.

For archives with local replay evidence, complete builds resolve dependencies from the original archive before extracting. When a build reports a nonempty `dependency_lock`, save its JSON and pass `--dependency-lock build.json` to a separate saved check. Generation commands also accept full checker reports and compact published locks. Missing or ambiguous package identities require review.

## Offline inspection

For complete map and mod units with resolved includes the checker uses ordered records for linking, relative jumps and image size. It checks the entire unit, including global initialization. Detached scripts keep the compact layout path. Strict scripts with a supported unresolved control-flow construct can also use a complete record layout. Select strict script inputs with `strict_includes=True, allow_unknown_externs=False` in Python or `--verify-compile` on the CLI. A capture or optimization interruption prevents strict acceptance.

Read `source.compile_passes` for each document pass. It includes the pass index, unit digest, parse count, actual backend and first blocker. Input identity is unavailable if the evidence is incomplete. A later public constant colliding with an earlier local may require a second pass over the frozen text. The compiler does not resolve those includes a second time.

Run `GalaxyScriptCompiler dependencies MyMap.SC2Map --json` or call `check_dependencies(path)` to resolve the local package graph without compiling or downloading. Exit 0 means dependencies resolved. Exit 1 indicates missing material or an unmatched lock. Inspect `dependencies.required` for callers, candidates and suggested actions. The incremental `depot-index` in your library directory speeds up subsequent checks. Selection still checks the underlying metadata and archive hashes. Filename matches alone are hints.

Use `GalaxyScriptCompiler MyMap.SC2Map --offline --verify-compile --summary` to check the script as well. Inspect `verification.blockers`, `diagnostic_groups` and `verification.backend`. The Python and CLI field `compile_verified` indicates strict acceptance.

`editor_panel` predicts visible diagnostics for Build 98370. It can show a warning while linking fails. Follow the raw errors and repair locations. Displayed line numbers can differ from physical source lines.

When a blocker suggests `inspect_constant_evaluation`, check the source expression at the reported location. In `void F(){return; DebugInt(1/0);}` the compiler can request the value before discarding dead instructions. Recovery during code generation is uncertain, so `constant_recovery` prevents strict acceptance. A fully resolved frontend can still pass. Unselected constant branches and arguments omitted by inlining are checked according to the actual value requests.

After editing XML, check for `script_text_discarded` even on success. A single line inside `ScriptCode` can load as an empty body. Put each code line on its own line with a leading TAB and put the closing tag on a separate tab-indented line. Inspect `source.trigger_generation.script_text` in a full report to check effective bytes and source lines.

Dependencies use physical library scripts. Use `--package-root` to select the project containing the packages. An explicit absolute local package path must be within the project or a read root supplied by the caller. Only the project root resolves relative package names. Missing scripts and unconfirmed mod library generation prevent strict acceptance.

For a mod in `gui` or `save` mode, inspect `source.trigger_generation.product_verification`. The supported single-library batch covers explicitly named empty actions without parameters and simple integer declarations. Both products must verify, the implementation must load this batch's header and there must be no physical collisions, uncertain inputs or lost script text. Use `--require-script Triggers#LibMain_h.galaxy` to require a generated header. This checks offline compilation only. Templates, natives and other unconfirmed shapes retain per-product diagnostics without certifying the batch.

Run `python -m galaxy_script_compiler.compare_records --map MyMap.SC2Map --function MyFunction` to compare the forced legacy layout with the record layout. The historical `production` field is the legacy reference. Use the normal check command for the current verdict. Each translation unit replays its own include snapshot. Inspect `units[].by_function.first` and `first_edge` for the first observable discrepancy. Use `--trace` without a function name only for small inputs.

## Map modes

Use `--compile-mode` or Python `compile_mode`. By default maps with Triggers use the GUI check (command 1096). Omitting the option still permits saved-only maps.

| Mode | Inputs |
|---|---|
| `gui` | Validate enabled reachable templates and generate dynamic AI includes |
| `generated` | Ordinary generated output with saved AI scripts, for RC3 comparisons |
| `save` | Validate in memory. If active templates exist, check them first and stop on error. Then check ordinary output. No writes |
| `saved` | Use MapScript.galaxy or an explicit `--entry` |

Read `source.compile_passes` for each pass and `verification.gaps` for coverage. Explicit entry selection implies saved mode. The export callback defaults to ordinary generation and never exports GUI-only validation output. Receipts identify the modules and tables at startup via `checker_version` and `checker_sha256`. Restart long-lived processes after updates.

For an experimental differential trace, run `python -m galaxy_script_compiler.compare_records --code "void F(bool a,bool b){while(a){if(b){breakpoint;break;}}}" --trace`. You can also pass a standalone Galaxy file and include directories with `-I`. Only the production result determines acceptance. Equal sizes and offsets do not establish equal operands.

For a standalone file or `--code`, `--function F` implies `--trace` and limits the record trace to definitions named F. Use `--function "<global>"` for initializers. The comparison still covers the whole unit. Jump patches in `initial` and `final` keep their label in `target`. Look up `target_instruction` by record ID in the same snapshot to find the instruction behind the label. An unresolved destination is `null`.

For each differing function, `first_unmatched_offset` identifies the first known legacy offset absent from all candidate edges at the same file, line, column and keyword. Its zero-based `candidate_indices` refer to that function's `candidate_offsets`. The hint requires a located candidate and does not pair repeated edges or affect acceptance.

Check StarCraft II Galaxy scripts, maps and mods locally with Python 3.10+ and the standard library. The checker covers the verified frontend rules for SC2Editor Build 98370.

## For AI agents and CI

From the source directory, run one of these commands. After installation, `GalaxyScriptCompiler` also works in place of `python -m galaxy_script_compiler`.

```bash
python -m galaxy_script_compiler MyScript.galaxy --offline --verify --summary
python -m galaxy_script_compiler MyMap.SC2Map --offline --verify-compile --expected-source generated --trigger-locale enUS --summary
python -m galaxy_script_compiler MyMap.SC2Map --offline --verify-compile --expected-source saved --entry MapScript.galaxy --require-script TriggerLibs/AI --json
```

Use `--verify` for routine feedback. It combines `--strict --require-verified`. Use `--verify-compile` to also require complete linking, relative jumps and the 8 MiB bytecode check. Both check the selected source without running the game. For unattended checks, `--offline` prevents download prompts and network access. It is mutually exclusive with `--candownload`.

| Exit | `--verify` | `--verify-compile` |
|---|---|---|
| 0 | `verified=true` for the supported frontend checks | `compile_verified=true` for the frontend and every applicable compilation stage |
| 1 | Errors, incomplete input or unmet requirements | Also possible with `status="frontend_ok"` when coverage is incomplete. Read `verification.gaps`. |
| 2 | Invalid arguments or unreadable input. Inspect stderr. | Same. JSON may be unavailable. |

`--expected-source` asserts the observed mode (`generated`, `saved`, `file`, `inline`, `stdin`). Select a saved script explicitly with `--entry`. A generation failure followed by `saved_fallback` satisfies neither `generated` nor `saved`. Repeat `--require-script PATH` to require a physical script or virtual include path in the actual load trace. No extra files are loaded. An unmet requirement returns 1 even without source errors. Inspect `dependencies.input_requirements` for each path.

Use a logical include name without `.galaxy` for virtual lookups. Both maps and standalone scripts match `.galaxy` paths against actual files or members. For example, `Combat` accepts the winning include, `Base.SC2Data/Combat.galaxy` requires that member and a hidden root member `Combat.galaxy` reports `shadowed`. A library script with the same name cannot witness a map edit.

For either UTF-8 JSON format, follow these steps.

1. Check the selected source and `fingerprint` in `verification.input`. The fingerprint covers the entry, ordered include paths and contents. Moving a file or changing which file wins can change it. The entry's `raw_sha256` covers input bytes and `sha256` covers lexer text. Lossy decoding or an embedded NUL blocks both verification gates.
2. Read `errors` and `warnings`. For generation failures, look for `trigger_object` and `xml_path`. By default, a summary shows up to 30 of each, with 500 characters around the error on long source lines. `source_line_start_column` is one-based. `verification.truncated` records collection or display limits. `error_count` and `warning_count` give the totals. Full `--json` provides all retained diagnostics, the include trace, dependency lock information and `stats.suppressed_errors`.
3. Read `frontend`, `dependencies`, `linking`, `jump_offsets` and `bytecode_size` in `verification.stages`. Each stage reports `passed`, `failed`, `partial`, `not_run` or `not_applicable`. Inspect `verification.gaps` for missing evidence. Session-specific fallback names, recovered section names and reused CustomAI wave scripts also prevent strict compile verification. [Full coverage](#diagnostic-status--coverage)

Diagnostics keep the original `line` and `column`. Some type errors also provide an `expression` range to locate the offending value. Lines and columns start at 1 and the end is exclusive. Disabling engine signatures with `--no-builtin-natives` prevents `compile_verified` from passing.

An `e_paramTypeMismatch` diagnostic includes `argument` with `callee`, one-based `parameter`, `expected` and `actual` type names. Generated trigger calls use the callee and parameter to locate `argument_origin`. Only the first failed conversion in each call is reported.

Save full `--json` reports before and after an edit, then run `python -m galaxy_script_compiler.compare_coverage before.json after.json`. Exit 1 calls for review of changes to the entry, selected mode or include trace, missing or moved jump sites, new unmeasured functions, regressions in stage coverage, or a failed frontend gate. Exit 0 indicates no such regression was detected. Check the selected verification gate separately. Exit 2 rejects unusable reports, including summaries that lack individual records.

Full reports list definition locations and sizes in `stats.function_layouts`, using `null` for unknown sizes. Inspect `blockers` under `stats.unmeasured_functions` and `stats.unmeasured_global_initializers` for causes. Summaries show `first_blocker` and the top five `blocker_counts` by affected records in `verification.gaps`. Compare `moved_jumps`, `removed_jumps`, `lost_jump_coverage`, `new_unmeasured_jumps` and `unresolved_jumps` separately. A move is inferred from a unique candidate in the same file and function with the same keyword. Review source changes to confirm it.

The `jump_offset_bounds` gap may include `first_blocker` for its first unknown jump. This is a unique operation with the same reason in the same file and function. It is a lead for investigation. The offset remains unknown until the layout is measured.

Custom official libraries remain usable for frontend checks. Compile verification also requires a matching catalog build, dependency graph editor hash and SHA-256 evidence for loaded official scripts. Recreate Python `OfficialLibraries` when switching maps or editing dependency declarations in `DocumentInfo`.

## Command examples

### 1. Check a standalone Galaxy script

Pass the script to check its code and explicit includes. Optionally pass its map's `DocumentInfo` to select libraries. The checker only reads a map entry when the input or project explicitly selects it.

```powershell
GalaxyScriptCompiler MyScript.galaxy
GalaxyScriptCompiler MyScript.galaxy --document-info "MyMap.SC2Map/DocumentInfo"
GalaxyScriptCompiler MyScript.galaxy --document-info "MyMap.SC2Map/DocumentInfo" --strict --require-verified --json
```

To check multiple scripts, pass their paths together. Run this example from the component map directory.

```powershell
GalaxyScriptCompiler MapScript.galaxy Scripts/B.galaxy Scripts/A.galaxy --document-info DocumentInfo --strict --show-includes
```

Multiple scripts use an explicit map project, a supplied `MapScript.galaxy`, or a supplied script that includes the others. DocumentInfo selects libraries only. JSON lists the include trace in `dependencies.loaded_includes` and requested files missed by an explicit entry in `unreached_scripts`. Scripts without a shared entry can be checked individually.

Standalone checks distinguish a call without a visible declaration from a referenced prototype without a body. Both produce warnings by default and leave the result unverified. Check the spelling, earlier includes and source containing the implementation. Explicit `--strict-externs` (included in `--strict`) can promote these warnings to errors. Unavailable map mods are covered below. File-private functions need definitions in the declaring file.

### 2. Supply a complete script inline or on stdin

A script file may lack surrounding declarations. By default `void F(){ Missing(); }` yields `incomplete` for a file and `failed` for complete inline or stdin input. All three exit 1 with `--verify`. Pick one source form among standalone files, `--code` and `-`. Maps and projects can still supply dependency context for inline scripts.

Both inputs use the Galaxy top-level grammar. A script may consist of one function or a set of declarations. Statements inside a function are checked in its scope.

```bash
GalaxyScriptCompiler --strict --json --code "int Score(int p) { return p + 1; }"
echo "int Score(int p) { return p + 1; }" | GalaxyScriptCompiler - --strict
```

### 3. Check `.SC2Map` / `.SC2Mod` Archives or Component Folders

MPQ archives and component directories share the same map entry point. The checker reads the map's own `DocumentInfo` and `Triggers`, generates Galaxy in memory for supported objects and checks its includes and source. Changes saved only in `Triggers` are visible on this path. A standalone `.galaxy` input checks that file and its includes.

```bash
GalaxyScriptCompiler path/to/MyMap.SC2Map
GalaxyScriptCompiler path/to/MyMap.SC2Map --entry MapScript.galaxy
GalaxyScriptCompiler path/to/MyMod.SC2Mod --entry Base.SC2Data/TriggerLibs/MyModLib.galaxy --strict
```

Use `--entry` to select a saved script explicitly, including a module's library entry. A map without `Triggers` defaults to its saved `MapScript.galaxy`. For maps with `Triggers`, JSON reports the source used under `source.trigger_generation.status`.

In Python, `check_sc2map(path, script_details=True)` adds `checked`, `input_saved` and `checked_vs_input` to `result.source["scripts"]`. The two SHA-256 values cover the compiler input encoded as UTF-8 and the original saved bytes, respectively. The normalized hashes ignore one leading UTF-8 BOM in a saved file and differences between CRLF, LF and CR. Invalid UTF-8 retains its raw hash only. A text difference alone cannot establish that a script is out of date. The extra probe is off by default.

With `script_details` enabled, `result.dependencies["loaded_includes"]` records the raw digest and UTF-8 validity of each loaded include alongside the map member name or external origin. To reuse the verified generation without a second pass, pass an `on_verified_generation` callback to `check_sc2map`. It receives the generated UTF-8 `bytes` once, only when GUI generation succeeds and `verified=True`. Saved entries, fallback checks and incomplete or failed checks never invoke the callback. Checking never writes to the map.

| Value | Scope of the result |
|---|---|
| `generated` | The check covers the Galaxy generated from the current document. The report includes its `source_sha256` and, where available, attaches a `trigger_object` to diagnostics. Diagnostics in includes use the original file and line. |
| `saved_fallback` | Whole-map generation stopped. The checker reads the saved entry and the scripts it includes, and reports a generation warning with `verified=false`. Source diagnostics identify the actual file read. Current GUI edits remain unverified. |
| `unavailable` | Generation stopped and no saved entry was available. The checker reports the cause and exits with a failure. |

`no_checkable_source` means the package has empty `TriggerData` and no discoverable Galaxy scripts. For an asset dependency, check the map that uses it. An explicit `--entry` still requests that exact script.

Some published maps keep inline code but omit the object names it references. The checker can fill missing names from a bundled campaign reference when the section declarations, code and reference graph match uniquely. Inspect `source.trigger_generation.section_names` for the recovered keys and values. Existing names, explicit empty values and conflicting translations are preserved. Recovery does not read the input map's saved script. Check the actual names and localized text in the editor.

Terminal output and `--summary` group repeated `session_generated_name` warnings. In grouped summaries, `warning_count` still counts all warnings and `source.trigger_generation.session_generated_name_count` counts the fallback objects. Full `--json` keeps the individual warnings and the `session_generated_names` list.

When a Galaxy identifier comes from a localized display name and the translations differ, pass the map's locale with `--trigger-locale enUS`. Use `--require-verified` to return a failing exit code for an incomplete preflight. Verification covers the supported frontend stages.

When a dependency supplies multiple external GUI libraries, the checker orders the required libraries by the package's `TriggerLibs/LibraryList.xml`. It expands supported nested conditions, branches and loops using the library's `ScriptCode` templates and reads map-local `GameStrings.txt` for localized text values. If a required registration, name or template rule is unavailable, `source.trigger_generation.detail` identifies where map generation stopped.

When a GUI call omits an argument, the checker follows its formal parameter's default, resolving each referenced preset or object by library, type, and ID. An explicit argument overrides that default.

When a map's `Triggers` contains `<Library Id="…">` alongside its `<Root>`, the checker emits each library's declarations and implementation directly into `MapScript.galaxy`, in XML order. `InitLibs()` calls selected external libraries first, then the map's embedded libraries. Library objects can use localized names such as `Variable/Name/lib_1_<object ID>`, and source diagnostics on generated object lines identify their owning library. This runs through the usual map entry point.

For integer and bit-flag presets, the generator ranks enabled members within each group starting at zero. With an active `PresetExtends` reference, integer values start at 10000 and bits descend from 30. Out-of-range bits yield zero. The generator emits named constants and optional `PresetGenIdentFunc` (`_Ident`) helpers. When a dependency omits script identifiers or English `TriggerStrings.txt` (such as retail `SwarmCampaignLib` or `swarmstoryutil`), the checker aligns active library elements in `Root` DFS order against the shipped `*_h.galaxy` header declarations and cross-checks known identifiers, arities, and preset constant values, falling back to the package's `TriggerStrings.txt`.

Supported Build 98370 GUI trigger rules include the verified template macros (`#PARAM`, `#SUBFUNCS`, `#IFHAVESUBFUNCS`, `#IFSUBFUNC`, `#AUTOVAR` including `parent`/`ancestor:`/`param:`, `#INITAUTOVAR`, `#DEFRETURN`, `#SMARTBREAK`, `#SMARTCONTINUE`, `#PRESETIDENT`, `#CUSTOM`), `FlagInline` call-site expansion, `FlagCreateThread` wrappers, `FlagOperator`/`FlagSubFunctions` with or without `ScriptCode`, `FlagRestricted`, `FlagNoScriptPrefix`, `FlagEvent` (`trigger t` injection), `FlagCustomAI` dispatch and fallback, `Deprecated` wrappers, `structref<gs_...>` parameters, `UnitRefFromVariable`/`UnitRefFromUnit` reference wrapping, unit filters (`Hidden` sets the bit, `e_targetFilterHidden` leaves it clear), `layoutframerel`, `datetime`, localized `GameStrings.txt` text/expressions, and mixed standalone + embedded library ordering (`LibraryList.xml` first, then `Triggers` sibling order). When a map object lacks both `<Identifier>` and `TriggerStrings` and no section binding matches, `check_sc2map` synthesizes a deterministic 16-letter `[a-z]` fallback identifier so full-map compilation continues and emits a `session_generated_name` warning.

When generating triggers, the checker merges `GameStrings.txt` by key and locale in package order. Map entries win, including explicit empty values. Older snapshots can use a local archive with a matching digest. If one is unavailable and dependencies supply text, import the full package into a fresh `--library-dir`.

#### Save a map offline

```powershell
python -m galaxy_script_compiler save-as "Original.SC2Map" -o "Saved.SC2Map" --json
python -m galaxy_script_compiler save-as "Saved.SC2Map" -o "work/Map.SC2Map" --components
python -m galaxy_script_compiler save-as "work/Map.SC2Map" -o "Test.SC2Map" --baseline "Saved.SC2Map" --json
python -m galaxy_script_compiler save-as "work/Map.SC2Map" -o "Updated.SC2Map" --package-root "D:/StarCraft II" --rebuild-preload-db --json
```

Use `save_map_as(source, output, components=False, baseline=None, package_root=None, rebuild_preload_db=False)` from Python. This offline operation accepts an archive or directory and requires a new output path, DocumentInfo and an existing v8 map header with flags 0. It refreshes build information, checksums, dependencies, localized metadata and the existing component list using the observed Build 98370 profile. It preserves scripts, MapInfo and existing Preload.xml. Use `pack` or `unpack` to retain every original member exactly.

An optional `--baseline` specifies the original archive or directory. Save As can restore missing `Preload.xml` and `PreloadAssetDB.txt` from it only if all other member paths and SHA-256 hashes match. Both `compare` and `save-as --baseline` report `affected_outputs` for recognized input changes. Without a baseline the Save As field is null.

With `--package-root`, a missing database that could not be restored can be rebuilt from local B98370 CASC data. This supports selected Terrain, Light, Water, Game and Model edits for a single standard Liberty, Swarm or Void dependency. Normal saves preserve existing databases and fall back to an empty placeholder if generation is unavailable, warning when local GameData exists. Use `--rebuild-preload-db` to force regeneration in the new copy and fail on unsupported inputs. Check `preload_report` for actions and data sources. Historical builds may differ. No mode regenerates Preload.xml.

For MapInfo versions 31–39 the header player count includes only controllers 1 and 2. Missing MapInfo or an unsupported version keeps the original count. Invalid signatures and malformed supported player tables stop the save. The report includes `player_count_source`, `player_count_changed`, `input_content.matched_profile`, `added` and `changed`. An unmatched historical CRC alone does not establish corruption. New saves use the full content CRC in both fields.

Save As rebuilds localized header rows using the Build 98370 locale registry and key hash order. An absent GameStrings table preserves the previous rows for that language. Deleting a key from a present table removes that header row. Unregistered language files remain byte-identical and contribute no new rows. The `localization` report lists rebuilt, preserved and ignored locales and entry changes. `field_0x28_changed` records whether the rebuild reset a nonzero word at offset 0x28. Raw pack and unpack preserve the original header.

#### Convert maps between archives and component directories

Run from the source directory or replace `python -m galaxy_script_compiler` with the installed `GalaxyScriptCompiler` command. Use new output paths outside the input directory.

```powershell
python -m galaxy_script_compiler unpack "Original.SC2Map" -o "work/Map.SC2Map"
python -m galaxy_script_compiler pack "work/Map.SC2Map" -o "build/Map.SC2Map"
python -m galaxy_script_compiler compare "Original.SC2Map" "build/Map.SC2Map" --json
```

- `unpack` extracts all listed ordinary files. Missing component lists or GUI trigger sources produce warnings. The converter cannot reconstruct missing editor data.
- `pack` writes every regular file, including hidden and development files, to an MPQ v4 archive. Keep private files outside the map. Existing `DocumentHeader`, `Triggers` and `MapScript.galaxy` bytes pass through unchanged. Regenerate scripts separately after GUI edits. Packing does not compile scripts, refresh headers or publish maps.
- Both commands verify paths and SHA-256 digests by reading the staged output before committing it. Their `verified` field refers to this content check. Compression, indices, `(listfile)` and `(attributes)` are rebuilt, so archive hashes can change. Timestamps, permissions and empty directories are excluded.
- `compare` accepts any two directories or archives and reports `added`, `removed` and `changed` paths relative to the left side. All three commands accept `--json`. Exit codes are 0 for success, 1 for differences and 2 for errors.
- Conversion requires a complete UTF-8 listfile and readable classic hash and block tables. It supports uncompressed, zlib and bzip2 members. Signatures, user data prefixes, encryption, ambiguous paths, links and unsupported encodings cause an error. Limits are 131,072 files, 512 MiB per file, 2 GiB total and a 16 MiB listfile.

Python functions `galaxy_script_compiler.unpack_map(source, output)`, `pack_map(source, output)` and `compare_maps(left, right)` return dictionaries.

### 4. Select official libraries from map dependencies

From the checker source directory, pass a component folder or an MPQ map archive.

```powershell
python -m galaxy_script_compiler MyMap.SC2Map --strict --show-includes
```

The checker uses the bundled build 98370 libraries by default. Use `--official-libs DIRECTORY` to select another local build. It reads the map's own `DocumentInfo`, expands its local official dependencies and loads each Galaxy include from the selected packages. `--show-includes` identifies the owning package and local file. Use `-I` for project-specific sources. For `TriggerLibs/Example`, supply the parent of `TriggerLibs`.

For declarations such as `file:Mods/Example.SC2Mod`, the checker mounts a local component directory or MPQ, follows its parent dependencies and loads GUI library definitions and Galaxy scripts. For inputs under `Maps`, `Mods` or `Campaigns`, it uses the parent of the nearest such directory as the project root. A detached map defaults to its containing directory. Pass `--package-root "D:\StarCraft II"` to check a copy against an installation, or set `package_root` relative to the project JSON file. Official packages with known parent records use the selected build snapshot. Pinned published versions use the Battle.net or private registry. The JSON report lists physical mounts under `dependencies.official_libraries.local_packages`. Local MPQs are cached by SHA-256 under `local-cache` in the library directory.

When package sources are available but their parent list is unknown, the checker reads the sources and reports `unknown_mod_parents`. With that warning alone, `--strict` exits 0 and `--require-verified` exits 1. A valid root-level `DocumentInfo` such as `<DocInfo/>` establishes an empty parent list.

The original 132-file flat collection is still accessible with `-I libraries/blizzard/98370`. Use the build catalog for dependency-aware checks. [Build 98370 file provenance](libraries/blizzard/98370/catalog.json)

#### Published and private Battle.net dependencies

```powershell
GalaxyScriptCompiler MyMap.SC2Map --region cn --candownload --show-includes
GalaxyScriptCompiler Scripts/MyScript.galaxy --document-info MyMap.SC2Map/DocumentInfo --region cn --strict
```

Both inputs resolve a published dependency by region, published name and version. A pin such as `1.13` requires that exact version. A `0.0` or `latest` declaration reuses a local copy, preferring the highest numbered version available locally. On a cache miss, the CLI asks before querying the public catalog or downloading. Enter, a negative answer or end of input skips that dependency. Use `--candownload` to approve these requests for the current run. Downloads are checked against the published SHA-256 before their Galaxy files and DocumentInfo are installed for offline use.

The default region is `cn`, with `us`, `eu` and `kr` also available. Use `--library-dir DIRECTORY` to share a cache or a private library registry. Project JSON accepts `region` and `library_dir`. Register local private mods in `private.json` to resolve their published names exclusively on disk. Missing releases and unavailable archives appear in `dependencies.official_libraries.unresolved_published` and set `verified` to `false`. [Library layout and registry example](libraries/battlenet/README.md)

For a missing publication the checker searches the local Battle.net depot before requesting a download. It matches the region, published name, version and dependency namespace in the `.s2mi` and `.s2mh` records, verifies the archive SHA-256, and mounts its compilation inputs recursively. Windows uses the shared Battle.net Cache under ProgramData. Use `--depot-cache DIRECTORY` to select another cache.

Use `--replay MATCH.SC2Replay` to constrain published archives to a recorded match, or `--editor-log LOG.txt` for an editor mount table containing the input path. A packed map with missing metadata also searches adjacent replays and similarly named account replays for a matching root hash. For component input an explicit replay requires identical dependency declarations in its verified root archive. The report labels name-based associations within a replay as `replay_label`. To reuse published archive hashes, save the complete `--json` result and pass it to `--dependency-lock REPORT.json`. The corresponding project keys are `depot_cache`, `replay`, `editor_log`, and `dependency_lock`. Mutable project directories and the build snapshot remain separate inputs.

### 5. Save a map's preflight configuration

Save a `GalaxyScriptCompiler.json` alongside the project. For a map or a script, only `target` is required. For a standalone script, the optional `document_info` selects libraries. Omit `entry` to check the map's current triggers. Set it to select a saved script.

```json
{
  "target": "Maps/MyMap.SC2Map",
  "include_dirs": ["Libraries/Base.SC2Data"],
  "strict": true
}
```

```bash
GalaxyScriptCompiler --project GalaxyScriptCompiler.json --show-includes
GalaxyScriptCompiler --project GalaxyScriptCompiler.json --json
```

Project paths are relative to the configuration file. The container and including file keep their usual search priority, followed by command-line `-I` directories and then configured directories. Override the entry with `--entry` or the strict setting with `--no-strict`. An explicit target uses its own default entry and shares the configured directories and strict setting.

The first output line identifies the source. Use `--show-includes` to see which file and line loaded each resolved path. JSON reports the input kind, path and selected entry under `source`. A missing entry has `entry: null`. Available scripts appear in `dependencies.available_galaxy_files`.

Map includes search map members, explicit `-I` paths and then mounted packages in reverse mount order. Within a package the default order is Base.SC2Data, Base.SC2Assets, then the root. To search zhCN.SC2Data and zhCN.SC2Assets first, set `--include-locale zhCN` or pass `include_locale` in Python. This works with `--entry MapScript.galaxy` independently of `--trigger-locale`.

The last path segment gets the extension `.galaxy` before lookup. Component folders and MPQs share the same virtual namespace. A component script's physical directory adds no extra search root. Lower-priority matches appear in `--show-includes` and in full JSON under `dependencies.loaded_includes[].shadowed`.

### 6. Python API

A `GalaxyCompiler` can be reused. Each `compile()` call has independent symbols, includes and diagnostics. Use `result.to_dict(summary=True)` for the same view as `--summary`.

For frequent checks of a complete short script, keep the Python process and compiler configuration alive. Built-in native signatures share a read-only index. Each check creates its own symbols on demand and reads includes again. The `builtin_natives_loaded` count describes available signatures.

```python
from galaxy_script_compiler import GalaxyCompiler

compiler = GalaxyCompiler(strict_includes=True, allow_unknown_externs=False)
for text in ['void F(){DebugInt("bad");}', 'void F(){DebugInt(1);}']:
    result = compiler.compile("Main.galaxy", text)
    print(result.verified, [error.code for error in result.errors])
```

```python
from galaxy_script_compiler import check_code

res = check_code("void InitMap() { int a[5]; }")
print(res.ok, res.verified, res.status)  # False False 'failed'
print(res.to_dict())  # Structured dict with line/column, error code `e_oldStyleDimension`, and hints
```

---

## Diagnostic Status & Coverage

For `reason="callback_signature_mismatch"`, inspect the callback declaration first. In `Apply arg #1` with `callback Work differs at parameter #2`, the first argument to Apply is a function, and the second parameter of Work has the wrong type. An ordinary call can promote an integer argument to fixed. Binding a function to a callback requires matching parameter and return types.

In a prototype and its definition, keep the same callback template kind. The checker prints `funcref<native void(int)>` to distinguish a template such as `funcref<DebugInt>` from one based on a user function. In source code use the function name inside `funcref<...>`.

Use each diagnostic's `category` to decide how to act.

| Category | Interpretation |
| --- | --- |
| `source` | Inspect the indicated source, such as an argument of the wrong type in a known call. These checks continue when libraries are missing. |
| `dependency` | Check the entry, include and search paths. JSON includes the origin of each include and the attempted paths on a miss. |
| `context` | Check prerequisite declarations and definitions. Calls without a visible declaration get `unresolved_function_declaration`. Referenced prototypes without a body get `e_undefFunction`. See `dependencies.inferred_externs` for inferred names. Diagnostics that retain a native error code can carry a more specific `reason`. |
| `generation` | Read the object or library named in `detail` and check which source supplied the result. If the checker used a saved script, diagnostics apply to that snapshot. |

When all script includes load and only mods declared in `DocumentInfo` are unavailable, the missing mods and unconfirmed external declarations produce warnings. With warnings alone, `--strict` exits 0 and JSON reports `ok=true`, `verified=false`, and `status="incomplete"`. Add `--require-verified` to return 1 for this result. A missing script include still produces an error under `--strict`.

JSON output includes `status` (`"frontend_ok"`, `"incomplete"`, or `"failed"`), `verified` (`bool`), `dependencies` (loaded includes, missing includes with attempted paths, stubbed `natives`, inferred externs), and `coverage`:

- **Covered Locally (Build 98370 TriggerGen + Compiler Front-End)**:
  - Map `Triggers` → `MapScript.galaxy` reconstruction (the verified template macros, `FunctionDef` flags, `PresetExtends`/`PresetGenIdentFunc`, `_h.galaxy` DFS library recovery)
  - Lexical analysis, LALR(1) syntax parsing, type checking, and semantic validation
  - After the front end succeeds, the checker verifies bodies for calls and function values. Using `Sig` only as a `funcref<Sig>` signature requires no body. When an `if` condition is a known constant, both arms get type checks and only the selected arm contributes link references. A prior hard error sets `coverage.referenced_functions_defined` to `false`.
  - For direct calls to earlier definitions, the checker models inlining of empty void functions and single returns of a known constant or a parameter. It checks every argument for semantic errors and links only the arguments the inlined body reads. Global initializers, indirect calls, discarded non-void results and more complex bodies retain ordinary call handling.
  - Calls removed after `return`, `break` or `continue` need no body. Semantic errors and unreachable-code warnings remain visible. A `for(Init(); false; Step())` loop keeps the initializer and a `do/while(false)` loop keeps the first iteration. Runtime short-circuit evaluation alone does not remove a reference.
  - Strict checks report the first missing body or jump overflow in modeled link order. When definitions are missing, `dependencies.undefined_functions` in `--json` lists each symbol's first emitted use, declaration file and line, and `static` flag, even when the primary error is `e_jumpOutOfBounds`. The `--summary` report gives `dependencies.undefined_function_count` instead. Lenient checks still issue individual warnings for missing external definitions.
  - Global storage (16 MiB) and per-function local frame (32 KiB) limits. In full JSON, `stats.global_memory_bytes` still counts variable storage. `stats.string_literal_bytes` includes an 8-byte record per string literal, its decoded bytes and a trailing zero. `stats.global_storage_bytes` includes both plus 4 reserved bytes. Reaching 16,777,216 bytes triggers `e_noGlobalMemory`. Include filenames do not allocate string records.
  - **8 MiB bytecode limit**. After a successful link, a fully measured script sets `coverage.bytecode_size_limit_8mb` to `true`. Full and summary JSON both report `bytes`, `last_instruction_offset` and `limit_bytes` in `stats.bytecode`. The editor checks the starting offset before writing each instruction. A final start at or above 8,388,608 triggers `e_scriptTooLarge`. Total length alone can give the wrong verdict. Consider replacing repeated operations with a loop or a shared function.
- **Engineering Boundaries — Still Verify in SC2Editor** (also reported in JSON under `editor_verification_boundaries` and CLI `[Editor Verify]`):
  - **Relative jumps**. An offset outside −32768 through 32767 bytes produces `e_jumpOutOfBounds` at the control keyword with the signed offset. Full JSON gives the measured count in `stats.jump_offsets_checked` and tracks sites, locations, offsets and unavailable measurements in `stats.jump_sites`. When verifying a fix, check whether the affected site is still measured. Two identical counts can cover different sites.
  - **Incomplete bytecode layouts**. Measuring one jump does not establish total size. When sizing is incomplete, full JSON reports counts in `stats.bytecode.unmeasured_functions` and `unmeasured_global_initializers`. See `stats.unmeasured_functions` for individual functions. Summaries omit unknown sizes. Frontend errors, incomplete input or dependencies, link failures and uncertain links skip sizing.
  - **Session-random anonymous trigger names**: map objects lacking both `<Identifier>` and `TriggerStrings` receive random 16-letter names per SC2Editor session (flagged via `session_generated_name` warning)
  - **Unmounted local / unpublished Battle.net mods**: cross-mod symbols from unavailable archives
  - **CustomAI wave bodies**. GUI and save modes generate supported definitions in memory. See `source.trigger_generation.custom_ai` for hashes and explicit fallbacks. Reusing a saved body for unsupported steps prevents strict verification.
  - **`.SC2Mod` `<Library>` XML rebuild**: use `--entry Lib<ID>.galaxy` to check saved mod scripts, or rebuild library scripts in SC2Editor
  - **Runtime GameData validation**: `GameLink`, `CatalogFieldPath`, `UserData`, and placed map object IDs against XML data tables

Accordingly, `status: "frontend_ok"` indicates that all dependencies were resolved and the full front-end check passed.

---

## Common Galaxy Pitfalls Caught Automatically

1. **Array dimension syntax**: Must be `int[10] a;`; C-style `int a[10];` reports `e_oldStyleDimension`.
2. **No block comments**: `/* ... */` reports `e_unexpectedComment` (only `//` is allowed).
3. **No increment/decrement**: `i++` / `i--` reports `e_unexpectedOperator` (use `i += 1`).
4. **No preprocessor directives**: `#include` / `#define` reports `e_unexpectedDirective` (use `include "TriggerLibs/natives"` with no `#` and no semicolon).
5. **Unsupported C/C++ keywords**: `switch`, `goto`, `new`, `signed`, `unsigned`.
6. **Top-of-block local declarations**: All local variable declarations must appear before any executable statements inside a function body.
7. **Mandatory braces**: `if` / `else` / `while` / `for` / `do` bodies must use `{ }`.
8. **Strict boolean logic**: Both sides of `&&` and `||` must be strictly `bool` (`e_expectedBoolExpr`).
9. **No implicit `fixed` → `int` conversion**: Reports `e_noImplicitCast` (use `FixedToInt(...)`).
10. **No by-value array/struct parameters or bulk copy**: Pass `arrayref<T>` / `structref<S>` instead (`e_badParameterType`, `e_noBulkCopy`), and do not store data refs in globals, struct fields, or return types (`e_noDataRefGlobals`).
11. **Native signature verification**: Checks all 2,874 StarCraft II native function signatures (`e_paramCountMismatch`, `e_paramTypeMismatch`).

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

---

## License

GalaxyScriptCompiler's original code and documentation are licensed under the [Apache License 2.0](LICENSE). Blizzard Entertainment, Inc. retains all rights, including copyright, in the bundled Blizzard Galaxy libraries and related game materials. Apache-2.0 does not cover these materials. See the [rights notice](NOTICE) and [library catalog](libraries/blizzard/98370/catalog.json).

## Disclaimer

This is an independent, unofficial community tool and is not affiliated with, endorsed by, or sponsored by Blizzard Entertainment, Inc. *StarCraft II* and *Blizzard Entertainment* are trademarks or registered trademarks of Blizzard Entertainment, Inc.
