[简体中文](README.md)

# GalaxyScriptCompiler

**A standalone Galaxy script checker and map script generator for StarCraft II.**

**Once your AI assistant writes a trigger script, how does it know whether the script will compile?**

With GalaxyScriptCompiler, your assistant can run the check itself, fix errors using compiler diagnostics and try again. You no longer have to open the Galaxy Editor and compile every revision on its behalf.

The project studies the compiler built into the StarCraft II Editor and recreates its behavior as closely as possible in Python. This includes parsing, semantic analysis, function linking, instruction layout checks and script generation from map triggers.

Without opening the editor, you and your AI assistant can check Galaxy source files, read maps and mods, generate `MapScript.galaxy` and build a map copy for playtesting. The tool provides a CLI and Python API. A separate MCP service can also call it.

```text
Galaxy source ────────┐
                      │
SC2Map maps ──────────┼── GalaxyScriptCompiler
                      │          │
SC2Mod mods ──────────┘          ├── Compilation checks and diagnostics
                                 ├── Dependency resolution and validation
                                 ├── MapScript.galaxy generation
                                 └── Map builds and read-back checks
```

**Python 3.10+** · **Pure Python core** · **Offline operation** · **SC2Editor Build 98370** · [**Apache-2.0**](#license)

[Quick start](#quick-start) · [How it works](#how-it-works) · [Scope and limitations](#scope-and-limitations) · [CLI and API reference](REFERENCE.md)

## Why GalaxyScriptCompiler?

If you have asked an AI assistant to write StarCraft II triggers, this may sound familiar.

> I’ve made the changes. Could you open the Galaxy Editor, compile the map and send me the errors?

Galaxy has a relatively closed toolchain. An AI assistant can write plausible code, but reading the source alone rarely tells it whether the editor will accept that code. The editor knows.

Getting that answer usually falls to you. After each edit, you open or switch back to the editor, load the map, compile it and copy the errors into the conversation. Once the assistant fixes the first error, you do it all again.

**GalaxyScriptCompiler aims to cut the number of manual compilation checks by at least 90% by letting the assistant run those checks and correct its own work.** This is a workflow target. Actual savings depend on the project and the availability of its dependencies.

To make compiler feedback useful to an AI assistant, the project exposes repeatable checks with structured results. The assistant can see error codes, source locations, the files actually loaded and any checks that remain incomplete.

Suppose the assistant changes a trigger parameter from an integer to a string but misses one caller. The saved `MapScript.galaxy` might still contain the old signature and pass every check. The assistant can now regenerate the script from the current triggers, find the mismatched call, fix the project source and rerun the same command.

That leaves you time to judge what happens in the game. Did the right player receive the reward? Was the encounter fun?

| When you are… | You can… |
|---|---|
| Working with an AI assistant | Let it check its own changes, locate errors, edit the source and run the check again |
| Writing Galaxy scripts | Locate syntax, type and reference errors in your own editor |
| Editing GUI triggers | Check newly generated code and trace diagnostics to trigger objects and XML nodes where available |
| Maintaining a large map | Check cross-file references, mod overrides, jump distances and compiler limits |
| Picking up an older project | Find local dependencies and distinguish missing libraries from source errors |
| Automating builds | Generate the main script and AI companions, write a new map and check the saved contents |

## Features

### Galaxy compilation checks

- Lexing and parsing, scope analysis and symbol resolution.
- Type checks, implicit conversions, constant evaluation, arrays, structs and reference types.
- Built-in signatures for 2,874 native functions, with argument count, type and callback checks.
- Function declarations, definitions and retained references, including the effects of inlining, constant folding and selected control-flow optimizations.
- Link checks, jump offsets, local and global storage, and measurable bytecode size.

### Maps, mods and dependencies

- Read `.SC2Map` and `.SC2Mod` files as MPQ archives or component directories.
- Follow the dependencies in `DocumentInfo` recursively to load official libraries, local mods and trigger libraries.
- Resolve `include` directives in load and override order, recording which source supplied each file.
- Search existing Battle.net caches and replay records for local dependencies. If identity or version remains uncertain, report candidate packages, missing evidence and suggested next steps.

### Script generation and map builds

- Resolve GUI triggers, functions, variables, arguments, cross-library references and localized names.
- Rebuild `MapScript.galaxy` from `Triggers` and generate AI wave scripts from supported CustomAI definitions.
- Model GUI compilation and save validation separately, including the extra checks for templates.
- Export the main script, pack or unpack maps, compare archives, or build a new map and recheck the scripts read from it.

## Quick start

The core tool uses only the Python standard library at runtime. With **Python 3.10 or later**, run the following commands from the directory containing `pyproject.toml`.

```sh
python -m pip install .
GalaxyScriptCompiler --version
```

To run directly from source, replace `GalaxyScriptCompiler` with `python -m galaxy_script_compiler` in the examples below.

### Your first check

You can try this without a map. Start with a C-style array declaration.

```sh
GalaxyScriptCompiler --code "void InitMap() { int score[4]; }" --offline --verify-compile
```

The checker reports `e_oldStyleDimension` at line 1, column 29. Galaxy puts the array dimension after the type.

```sh
GalaxyScriptCompiler --code "void InitMap() { int[4] score; }" --offline --verify-compile
```

This time you should see `[Compile] verified` and exit code `0`.

### Check your project

Replace the example paths with your own. Checks leave the source project unchanged. The `--offline` flag disables dependency downloads and interactive prompts.

```sh
GalaxyScriptCompiler "Scripts/Combat.galaxy" --offline --verify-compile
GalaxyScriptCompiler "MyMap.SC2Map" --offline --verify-compile
GalaxyScriptCompiler "MyMod.SC2Mod" --offline --verify-compile
```

If many functions are suddenly undeclared or an `include` is missing, inspect the dependency graph first.

```sh
GalaxyScriptCompiler dependencies "MyMap.SC2Map" --json
```

This command only searches locally and skips compilation. Check `dependencies.required` for missing items, the map or mod that requested each one, and suggested actions. For mods outside the default search paths, supply `--package-root` during both dependency resolution and compilation.

## How it works

### Where do the rules come from?

The reference target is **SC2Editor Build 98370**. The project uses static reverse engineering to study the editor’s grammar tables, semantic actions, instruction generation, optimizations and trigger generation. It implements the corresponding behavior independently in Python.

| Method | Question it answers |
|---|---|
| Static analysis of the editor | How does the editor handle a statement, function reference or trigger object? |
| Comparing actual compilations and saves | Does the editor accept the same input? Which error appears first? What gets written to the map? |
| Differential and regression tests | What is the smallest input that reproduces a difference? Does a fix preserve previously correct behavior? |

These methods inform development and testing. Day-to-day checks run locally without connecting to an editor process.

### From source to diagnostics

```mermaid
flowchart TD
    A["Galaxy source files"] --> I["Resolve the entry script and includes"]
    B["SC2Map or SC2Mod"] --> C["Read project components and dependencies"]
    C --> D["Determine library and override order"]
    D --> E["Generate scripts from current triggers"]
    D --> F["Read saved scripts"]
    E --> I
    F --> I
    I --> G["Lex and parse"]
    G --> H["Resolve types, scopes and symbols"]
    H --> J["Analyze function references and control flow"]
    J --> K["Model instructions, optimization and layout"]
    K --> L["Check links, jumps and storage limits"]
    L --> M["Return diagnostics and verification results"]
```

### Why can a syntactically valid script fail to compile?

This script declares a function to give out a reward but provides no body.

```galaxy
void GiveReward();

void InitMap() {
    if (true) {
        GiveReward();
    }
}
```

The declaration provides enough information to check the arguments and return type. The call survives until linking, where the compiler needs a definition. Compiling this example on its own produces `e_undefFunction`.

Changing the condition reveals the difference between semantic analysis and linking.

| Condition and call | Result | Reason |
|---|---|---|
| `if (true) { GiveReward(); }` | `e_undefFunction` | The call remains and needs a function body. |
| `if (false) { GiveReward(); }` | Verified | The constant condition eliminates the branch. Linking no longer requires the function body. |
| `if (false) { GiveReward(1); }` | `e_paramCountMismatch` | The arguments must still match the declaration, even in a branch that never executes. |

### Why model instruction layout?

Loops, branches and early returns can all produce jumps. The distance to a jump target depends on which instructions remain, how wide they are and where the target ends up. Two functions with the same number of source lines can have very different jump distances after inlining and optimization.

| Compiler limit | Build 98370 |
|---|---:|
| Signed jump offset | −32,768 to 32,767 bytes |
| Local storage per function | 32 KiB |
| Global storage | 16 MiB |
| Bytecode size | 8 MiB |

The checker applies an instruction or layout model to evaluate these limits. It reports a verification gap if an instruction width or jump target cannot be determined reliably. These models support compilation checks. The tool does not emit standalone executable Galaxy VM bytecode.

## How map scripts are generated

**`MapScript.galaxy` is a generated build artifact.** Maintain your trigger definitions, CustomAI sources and separate Galaxy files. A complete build regenerates the main script and discards edits made only to the previous `MapScript.galaxy`.

```mermaid
flowchart TD
    A["Triggers"] --> E["Parse trigger objects"]
    B["TriggerLibs"] --> E
    C["TriggerStrings"] --> F["Resolve names and cross-library references"]
    D["Dependency mods"] --> F
    E --> F
    F --> G["Generate MapScript.galaxy"]
    H["CustomAI wave definitions"] --> I["Generate AI companion scripts"]
    G --> J["Check the main script and individual waves"]
    I --> J
    J --> K["Write a new map copy"]
    K --> L["Read back and check the saved scripts"]
```

### Why can GUI compilation pass while Save As fails?

In a comparison using the original editor, two maps had identical main scripts and both passed GUI compilation. The first map defined and called a function in its second AI wave script. The second map moved the definition to the first wave script, leaving the call in the second.

The first map saved successfully. The second failed with an undefined function. The editor checked the wave scripts separately during the save, so the second script could not see a function defined only in the first.

This is why a complete build checks the main script and its companions separately, then verifies the scripts read back from the output map.

### Choose the input to check

The default map check follows the editor’s GUI compile command. If `Triggers` is missing, the default entry may use a saved script. After editing triggers, require freshly generated input explicitly.

```sh
GalaxyScriptCompiler "MyMap.SC2Map" --compile-mode gui --expected-source generated --offline --verify-compile
```

| `--compile-mode` | Input checked | When to use it |
|---|---|---|
| `gui` | Current triggers, enabled templates and supported dynamic AI waves | Check a recent GUI edit |
| `generated` | Ordinary generated script without templates, using existing AI files | Compare ordinary generation results |
| `save` | In-memory save validation with a template pass when needed, then the ordinary script | Check before writing files |
| `saved` | Scripts already stored in the map | Inspect a finished map or recheck a build |

### Export a script or build a map

Use `export-script` to read the ordinary main script in isolation. Use `build-map` to create a test map that includes companion scripts.

```sh
GalaxyScriptCompiler export-script "MyMap.SC2Map" -o "MapScript.galaxy" --json
GalaxyScriptCompiler build-map "MyMap.SC2Map" -o "MyMap-Test.SC2Map" --json
```

Both commands require new output paths outside the source project. The original map stays unchanged.

- A successful export reports `status=exported` and writes only the main script.
- For a complete build, require `status=ready_for_test`, `compile_verified=true` and `companions_verified=true`.
- If the result is `needs_review`, read `review_reasons`. An output file can exist even when a check needs attention.

## Python API and automation

If your assistant can run shell commands, you can add the following instruction to your project.

> After editing triggers, run `GalaxyScriptCompiler "MyMap.SC2Map" --compile-mode gui --expected-source generated --offline --verify-compile --json` with the actual map path. Confirm that the check used freshly generated code. Fix source errors in the project and rerun the check. Report missing dependencies or unsupported checks explicitly. Only report a successful compilation check when `compile_verified=true`.

You can also check standalone scripts generated by an assistant directly from Python.

```python
from galaxy_script_compiler import check_code

result = check_code(
    "void InitMap() { int[4] score; }",
    strict_includes=True,
    allow_unknown_externs=False,
)

print(result.compile_verified)  # True
for error in result.errors:
    print(error.code, error.line, error.column)
```

Use `--json` for a full report or `--summary` for a compact one. In CI or an AI workflow, first confirm which source was checked. Then decide whether to edit code, supply dependencies or verify the case in the editor.

| Field | What it tells you |
|---|---|
| `source.compile_passes` | Which inputs and compilation passes were used for the map |
| `ok` | Whether the checker found no hard errors |
| `verified` | Whether the front end and its input requirements passed |
| `compile_verified` | Whether all applicable checks, including linking, jumps and bytecode size, were completed and passed |
| `verification.blockers`, `verification.gaps` | What prevented verification and which inputs or rules remain uncertain |
| `errors`, `diagnostic_groups` | Where the errors occurred and which diagnostics may share a cause |
| `dependencies.required` | Which packages need to be supplied or confirmed |

With `--verify-compile`, exit code `0` means verified, `1` means errors or incomplete verification, and `2` means invalid arguments or unusable input. **A script can be valid even when verification is incomplete.** If a mod is missing, restore it before editing code to fix related undeclared symbols.

## Validation against the editor

These results compare the **0.6.0 series with SC2Editor Build 98370**. Version 0.7.0 changes the package name and distribution. The editor blind trials have not been repeated for this release.

| Sample | Result |
|---|---|
| 132 historical editor compilations | All accept and reject decisions matched |
| 16 cases accepted by the editor in an independent comparison | 14 verified, 2 mod saves remained unconfirmed |
| 10 cases rejected by the editor in that comparison | All 10 first error codes matched. Panel locations matched in 7 cases. |
| 88 map archives | 70 passed the default strict check, including 12 where only saved scripts could be verified |
| 58 maps eligible for a complete build | All 58 built successfully and passed read-back checks in a fresh process |

The independent comparison recorded 32 observations. Six XML bodies were truncated on load before reaching the intended behavior, leaving 26 cases for the comparison above. Some maps share libraries and project sources. These counts cannot predict accuracy on arbitrary maps.

## Scope and limitations

| Capability | Support | Limitations |
|---|---|---|
| Galaxy syntax, types and calls | Supported | Rules target Build 98370. Other versions may differ. |
| Cross-file references, linking and layout | Where modeled | Complex inlining, control flow and unmeasured instructions can prevent verification. |
| Reading maps and mods | Supported | Missing packages or uncertain publication identities can leave dependencies unresolved. |
| GUI and CustomAI generation | Depends on project structure | Special mod libraries, session-specific names, templates and dynamic callbacks may need editor checks. |
| Checking saved scripts | Supported | Saved scripts cannot restore the original GUI triggers or prove that recent edits were included. |
| Complete map builds | Eligible `.SC2Map` projects | Requires rebuildable sources, a usable map header and `DocumentInfo`. Generated text and line numbers may differ from the editor. |
| Gameplay and Battle.net publishing | Outside scope | Verify game data references, event timing and gameplay in StarCraft II. |

## Further reading

- [CLI and Python API reference](REFERENCE.md) · Project configuration, dependency locks, archive conversion, coverage and diagnostics
- [Local mod library](libraries/battlenet/README.md) · Private dependency registration and cache directories (Chinese)
- [Changelog](CHANGELOG.md) · From 0.7.0, use `galaxy_script_compiler` for imports and module execution, and `GalaxyScriptCompiler` for the CLI. Pass `--library-dir` to select an existing local library.

## License

GalaxyScriptCompiler's original code and documentation are licensed under the [Apache License 2.0](LICENSE).

**Blizzard Entertainment, Inc.** retains all rights, including copyright, in the bundled StarCraft II Galaxy libraries, scripts, trigger definitions and localized text originating from Blizzard. Apache-2.0 does not cover these materials. See the [rights notice](NOTICE) and [library catalog](libraries/blizzard/98370/catalog.json).

This is an independent, unofficial community project. It is not affiliated with, endorsed by or sponsored by Blizzard Entertainment.
