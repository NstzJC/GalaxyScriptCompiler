# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

## [0.7.1]

- Fix branch size estimates for terminal indexed stores. Cover guarded returns, folded base offsets and pre-test loop back edges.
- Include grouping and unary operators in diagnostic expression spans. Report typed parameter mismatches and use them to locate trigger parameters.
- Identify a unique matching local blocker for unmeasured jumps. Trace individual standalone functions and show label destinations and unmatched offsets in `compare_records`.
- Thanks to [@worcher](https://github.com/worcher) for the initial fixes, diagnostics, tracing features and regression tests in [#1](https://github.com/NstzJC/GalaxyScriptCompiler/pull/1).
- Change the license for original code and documentation from GPL-3.0 to Apache-2.0. Include a bilingual NOTICE in source archives and wheels clarifying that Blizzard retains all rights to its bundled libraries and game materials.

## [0.7.0]

- Use `GalaxyScriptCompiler` for the distribution and command, and `galaxy_script_compiler` for Python imports and module execution.
- Remove the previous import path, command alias and launcher script. Update callers before upgrading.
- Ship the compiler independently, with its own documentation, tests and bundled library snapshot.
- The installed library directory now defaults to `~/.galaxy-script-compiler/libraries`. Use `--library-dir` to select an existing local library.

## [0.6.0]

- Generate the main script, build new map copies with supported CustomAI scripts and recheck saved output.

## [0.5.0] - 2026-12-18

- Check a non-void body using the final materialized statement's return predicate. Track reachability, emitted references and diagnostic order independently.
- Preserve the left operand's constant type during fixed-point arithmetic. Account for short-circuit branches with the record backend when the full unit is available.
- Read script text from serialized trigger and AI objects using the editor's line and indentation rules. Identify discarded text and retain the source mapping.
- Separate library headers, implementations and validation scripts. Use physical dependency scripts and support explicit local package paths within authorized roots.
- Add an editor panel prediction alongside raw errors and repair locations. Preserve the verification contract for all four document modes.

## [0.4.0] - 2026-12-18

- Select a complete record layout for eligible documents and control-flow patterns. Track the actual compiler input, backend and prior passes in the verification report.

## [0.3.0] - 2026-12-17

- Inspect local dependencies separately with `galaxy-check dependencies` or `check_dependencies`. Index cached publications, headers and replays and report remaining requirements.
- Report verification blockers, diagnostic groups, source locations and the production layout backend.
- Correct discarded expression calls, short circuit references, return conversions, control-flow sharing and jump targets.
- Preflight supported mod library products and retain gaps for uncertain generation.
- Compare entire maps with the record backend using the exact includes consumed on each pass. Keep this comparison separate from acceptance.

## [0.2.0] - 2026-12-17

- Check the GUI view by default. Select ordinary output, save validation or saved members explicitly. Track input fingerprints and results per pass.
- Resolve component bindings, validate MapInfo when consumed, and generate supported AI waves from the current document.
- Correct private-file lookup, explicit parser recovery, constant updates, inlining and uncertain references. Preserve known failures alongside analysis gaps.
- Add an experimental, opt-in ordered record trace for standalone scripts. Its results remain separate from production verdicts.

### Earlier RC3 development

- Trace Build 98370 expression, array and field accesses, reference calls, inline expansion, shared tails and loop patches. Report per-definition sizes and the first location of each blocking operation.
- Correct byte/int conversions, constant-evaluation diagnostics, lexer limits, and parser stack exhaustion. Retain source coordinates alongside verified editor panel locations.
- Verify selected physical scripts and library identities, and compare coverage even when both revisions contain unknown functions.

- Add offline compile verification, input fingerprints, selected-source and required-script checks, and a full-report coverage comparison tool.
- Detect damaged inputs and diagnostic suppression, provide expression locations, and handle deep composite types iteratively.
- Model more Build 98370 argument, arithmetic, linking, jump and bytecode layouts. Keep incomplete measurements explicit.

- Check the 8 MiB bytecode limit for fully measured scripts using the last instruction's starting offset. Report exact lengths in JSON and summaries, and identify incomplete layouts in full JSON.
- Account for string literals and the reserved 4 bytes in the 16 MiB global storage limit. Keep variable-only statistics and expose literal and combined totals separately.
- Drop unreachable link references after control transfers while retaining semantic checks and warnings. Measure selected two-arm branches and loop steps, and report the first jump or missing-body error in link order.
- Report signed 16-bit jump overflow for simple branches and loops with known encoded widths. Include the source location, displacement and a count of offsets checked in full JSON.
- Rebuild localized map header rows in Build 98370 locale and hash bucket order. Report language and key changes, and clear the word at 0x28 during offline header reconstruction. Preserve original text files.

- Model unused arguments in simple inlined Galaxy functions. Preserve type errors in every argument and use the first emitted reference for missing-body diagnostics.
- Follow Build 98370 Galaxy include layer precedence for maps and dependencies. Add `--include-locale` and report shadowed scripts with `--show-includes` and full JSON.

- Check both arms of a constant `if` for semantic errors and link only the selected arm. Report the first missing function body in emission order and preserve all missing definitions in JSON under `dependencies.undefined_functions`.
- Keep native and user callback templates distinct in prototypes and array types. Explain return type, parameter count and parameter position mismatches while retaining the original diagnostic code.
- Reuse the official library path index within a process, keyed by build root and catalog contents. Re-read map declarations, package selections and script files on every check.

- Refresh the v8 map header player count from MapInfo v31–39 on offline Save As. Report historical CRC matches and preserve saved scripts and player records.
- Accept an in-memory published dependency lock for offline callers alongside the existing checker report file.

- Preserve declared order for multidimensional arrays, including dimensions added through typedefs. Bind matching aggregate function results to reference parameters and local references. Check member writability independently of the base expression.

- Added offline `save-as` for SC2 map metadata with a v8 DocumentHeader. MPQ v4 output now includes HET and BET indices as well as the classic tables.

- Report `e_noImplicitCast` for mixed handle equality and inequality when only assignment conversion is available. Preserve valid handle assignments, arguments and null comparisons.
- Share immutable native signatures across checks and materialize each referenced symbol in the current compilation.

- Resolve the local Battle.net cache from the Windows shared data folder when a stdio client omits `ProgramData`.

- Rebuild materialized section objects, recover missing inline-code names from unique campaign GUI matches, and group repeated fallback warnings in compact reports.
- Match replay titles with dropped periods while retaining root and dependency checks. Report empty trigger packages with no Galaxy entry as `no_checkable_source`.
- Preserve explicit boolean literals with stale picker IDs and use complete target-filter keys for bit selection.

- Generate CustomAI map dispatch with MapInfo v39 player selection, check saved wave-script includes and report the remaining wave generation boundary.
- Support legacy melee trigger XML, maps containing only embedded libraries, array initialization inside libraries, empty action slots and surplus local argument references with all formals bound.
- Correct typed GUI literal selection and extended preset numbering using Build 98370 branches. Extended integers start at 10000 and bit positions descend from 30.

- Added `pack`, `unpack` and `compare` for map archives and component folders, with verified MPQ v4 output, member-level differences and Python APIs. Fixed MPQ lookups for UTF-8 filenames.

- Added `--verify` for strict, complete frontend checks and `--summary` for compact UTF-8 JSON. Full reports remain compatible with dependency locks.
- Isolated compiler state per invocation and rejected conflicting file, stdin and inline input. Standalone scripts reject map-only entry overrides.
- Unified GUI constant classification, inherited preset counting and function naming rules. Runtime initializers are emitted after declarations.
- Expanded support for local templates, copied GUI references, local constant array bounds, typed picker metadata and preset markers. Generation diagnostics now include the owning object and XML path when available.
- Merged localized game text from mounted dependencies, with per-key map overrides and an offline fallback for older cached snapshots.
- Added regression checks for installed package data, Windows pipe encoding, dependency recovery and current trigger generation.

- Checks now use complete Galaxy scripts and their includes. Map generation failures fall back to the saved entry when available. Per-object compilation, the `--snippet` flag and the Python `check_snippet` API were removed. Pass a complete script to `--code`, stdin or `check_code`.

## [0.1.0] - Initial Open-Source Release

### Added
- Standalone StarCraft II Galaxy script compiler front-end with zero third-party runtime dependencies (Python 3.10+ standard library only).
- Stack-based streaming lexer supporting `include`, FourCC integer literals (`'Terr'`), fixed-point literals, and strict Galaxy token rules (rejecting `/* */`, `++`/`--`, `#...`, trailing `_` identifiers, `switch`/`goto`/`new`/`signed`/`unsigned`).
- Full LALR(1) syntax parser with panic-mode error recovery and contextual identifier classification.
- Complete type system and semantic validator: l-values, `const`, implicit conversions, `arrayref<T>` / `structref<S>` / `funcref<F>`, control-flow return-path checks, referenced-function body checks (`e_undefFunction`), 16 MB global and 32 KB local memory limits.
- Built-in registry of 2,874 StarCraft II native function signatures.
- Pure-Python MPQ (v1–v4) reader for directly checking `.SC2Map` / `.SC2Mod` archives as well as component folders (with `--entry` and `-I` include search support).
- Structured JSON diagnostic output (`--json`), strict CI/AI verification gates (`--strict`, `--require-verified`), and trigger Custom Script snippet mode (`--snippet`).
- Standard Python packaging (`pyproject.toml`, `galaxy-check` console entrypoint, `python -m galaxy_checker`), bilingual documentation (`README.md` / `README.zh-CN.md`), and GPL-3.0 license.
