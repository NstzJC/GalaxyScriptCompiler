"""Build 98370 CustomAI dispatch and per-compilation virtual wave sources."""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import re
from xml.etree import ElementTree as ET

from .include_paths import galaxy_path, script_prefixes
from .script_text import parse_trigger_xml
from .map_info import read_players
from .trigger_rules import TriggerGenerationError


def looks_like_wave(name: str, raw: bytes) -> bool:
    """Recognize the common generated scaffolding for review prompts only.

    Matching it cannot establish ownership or rule out edits inside the body.
    Do not use this test for deletion, source selection or compile verification.
    """
    leaf = name.replace("\\", "/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"ai[0-9a-f]{8}\.galaxy", leaf, re.I | re.ASCII):
        return False
    script = "ai" + leaf[2:10].upper()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    lines = (line.strip() for line in text.splitlines())
    code = (line for line in lines if line and not line.startswith("//"))
    for header in ('include "TriggerLibs/natives"', 'include "TriggerLibs/AI"', 'include "TriggerLibs/Computer"',
                   f"point[17] {script}_defGather;", f"string[17] {script}_customData;"):
        if next(code, None) != header:
            return False
    # Older generated scripts lack the definition-level lastWave. The
    # sequence and startup declarations are common across those versions.
    if f"void {script}_waves_init () {{" not in code or f"void {script}_start (int p) {{" not in code:
        return False
    if "AICampaignStart(p);" not in code:
        return False
    last = next(code, None)
    if last and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*\(p\);", last):
        last = next(code, None)
    return last == "}" and next(code, None) is None


def wave_target(name: str, names) -> str:
    """Select an unambiguous neutral map member for a generated definition.

    A locale-specific overlay can shadow the new body on another installation.
    Leave those members intact and report the conflict to the complete builder.
    """
    if not re.fullmatch(r"ai[0-9a-f]{8}\.galaxy", name, re.I | re.ASCII):
        raise ValueError(f"Invalid CustomAI wave name: {name}")
    matches = []
    for member in names:
        path = member.replace("\\", "/")
        layer, sep, leaf = path.rpartition("/")
        if leaf.casefold() != name.casefold():
            continue
        if sep and ("/" in layer or not layer.casefold().endswith((".sc2data", ".sc2assets"))):
            continue
        if (layer + sep).casefold() not in {prefix.casefold() for prefix in script_prefixes()}:
            raise ValueError(f"CustomAI wave has a non-neutral overlay: {path}")
        matches.append(path)
    if len(matches) > 1:
        raise ValueError(f"Ambiguous CustomAI wave targets: {matches}")
    return matches[0] if matches else name


def computer_players(raw: bytes, *, dynamic=False) -> tuple[int, ...]:
    """The live host consumes the versioned player table, in record order."""
    if not raw:
        raise TriggerGenerationError("CustomAI requires MapInfo")
    if not dynamic and raw[:8] != b"IpaM\x27\0\0\0":
        raise TriggerGenerationError("CustomAI requires a supported MapInfo (version 39)")
    try:
        players = read_players(raw)
    except ValueError as exc:
        raise TriggerGenerationError(str(exc)) from exc
    return tuple(slot for slot, controller in players.slots if controller == 2)


@dataclass(frozen=True)
class Definition:
    script: str
    player: int
    targets: tuple[int, ...]


# 0x64FF30 describes the twelve wrappers in the order used by 0x65E430.
# The 'ai' selector is consumed by the wrapper, not forwarded to the script.
_DISPATCH = (
    ("start", "void", "string ai, int p"),
    ("setDefGather", "void", "int p, point val"),
    ("getCustomData", "string", "int p"),
    ("getLastWave", "wave", "int p"),
    ("waves_run", "void", "int p, playergroup target"),
    ("waves_enable", "void", "int p, bool val"),
    ("waves_stop", "void", "string ai"),
    ("wave_run", "void", "int w, int p, playergroup target, bool wait"),
    ("wave_enable", "void", "int w, int p, bool val"),
    ("wave_isEnabled", "bool", "int w, int p"),
    ("wave_createdUnits", "unitgroup", "int w, int p"),
    ("wave_createdWave", "wave", "int w, int p"),
)


def _ai_error(reason, ident=None, path=None):
    error = TriggerGenerationError(reason, xml_path=path)
    error.trigger_object = "CustomAI / " + (f"Definition {ident}" if ident else "AIData")
    return error


def _player(element, ident):
    value = element.get("Value", "")
    if not re.fullmatch(r"[0-9]{1,2}", value) or int(value) > 15:
        raise _ai_error(f"CustomAI: invalid {element.tag} {value!r}", ident, element.tag)
    return int(value)


@dataclass(frozen=True)
class CustomAI:
    definitions: tuple[Definition, ...]
    computers: tuple[int, ...]
    generated_scripts: dict[str, str] = field(default_factory=dict, compare=False, repr=False)
    fallbacks: dict[str, str] = field(default_factory=dict, compare=False)
    document_sha256: str = ""
    line_ranges: dict[str, list[tuple[int, int, str]]] = field(default_factory=dict, compare=False, repr=False)
    callbacks: tuple[dict, ...] = field(default_factory=tuple, compare=False, repr=False)

    def _callback_targets(self, main):
        # 6538D0 uses a string lookup. A successful compile does not ensure
        # the referenced GUI trigger was emitted in this particular pass.
        if not self.callbacks:
            return []
        targets = {}
        if main is not None:
            for line, text in enumerate(main.text.split("\n"), 1):
                owner = main.line_origins.get(line, "")
                if owner.startswith("Trigger ") and text.startswith("bool gt_"):
                    targets[owner, text.split(" ", 2)[1]] = line
        return [{**row, "target_line": targets.get(("Trigger " + row["trigger_id"], row["function"]))}
                for row in self.callbacks]

    def outputs(self) -> dict[str, bytes]:
        """Use exactly the bodies offered to the include callback in this pass."""
        outputs = {}
        for definition in self.definitions:
            name = definition.script + ".galaxy"
            body = self.generated_scripts.get(name.casefold())
            if body is None or name in self.fallbacks:
                raise ValueError(f"CustomAI: no current output for {name}")
            outputs[name] = body.encode("utf-8")
        return outputs

    def report(self, document, names, loaded_includes, *, main=None):
        """Keep planned writes separate from observed include winners."""
        digests = {key: sha256(body.encode("utf-8")).hexdigest()
                   for key, body in self.generated_scripts.items()}
        loaded = {galaxy_path(row["include"]).casefold(): row for row in loaded_includes}
        waves = []
        for definition in self.definitions:
            name = definition.script + ".galaxy"
            key = name.casefold()
            observed = loaded.get(key)
            row = {"definition": definition.script[2:], "include": name,
                   "generated_sha256": digests.get(key), "loaded_from": None}
            if observed:
                row["loaded_from"] = ("generated" if observed.get("generated_from") == "CustomAI"
                                      else "saved" if observed.get("map_member") else "external")
                row["resolved_path"] = observed["resolved_path"]
                row["loaded_sha256"] = observed.get("sha256")
            if key in digests:
                try:
                    row["target"] = wave_target(name, names)
                except ValueError as exc:
                    row["target_error"] = str(exc)
            waves.append(row)
        callbacks = self._callback_targets(main)
        return {"document": document, "dispatch": "generated", "document_sha256": self.document_sha256,
                "callbacks": callbacks, "unresolved_callbacks": [c for c in callbacks if c["target_line"] is None],
                "saved_scripts": list(self.fallbacks), "fallbacks": self.fallbacks,
                "generated_scripts": digests, "waves": waves}

    def origin(self, name, line):
        key = name.casefold()
        if key not in self.generated_scripts:
            return None, None
        path = next((path for first, last, path in self.line_ranges[key] if first <= line <= last), None)
        return "CustomAI / Definition " + key[2:10].upper(), path

    @classmethod
    def read(cls, read_member, members, *, dynamic=False, trigger_root=None, trigger_strings=None, records=None,
             include_roots=("",)):
        raw = read_member("CustomAI")
        if raw is None:
            return None
        try:
            root = parse_trigger_xml(raw, records=records) if dynamic else ET.fromstring(raw)
        except (ET.ParseError, LookupError) as exc:
            raise _ai_error(f"CustomAI: {exc}") from exc
        if root.tag != "AIData" or any(e.tag not in {"Definition", "RepeatShow"} for e in root):
            raise _ai_error("unsupported CustomAI document")
        definitions = []
        callbacks = []
        generated, fallbacks, line_ranges = {}, {}, {}
        if dynamic:
            from .ai_waves import WaveGenerator
            generator = WaveGenerator(trigger_root, trigger_strings)
        seen = set()
        for node in root.findall("Definition"):
            ident = node.get("Id", "").upper()
            if not re.fullmatch("[0-9A-F]{8}", ident) or ident in seen:
                raise _ai_error(f"CustomAI: invalid or duplicate Definition ID {ident!r}", ident, "@Id")
            seen.add(ident)
            script = "ai" + ident
            filename = script + ".galaxy"
            key = filename.casefold()
            saved = any(prefix.casefold() + key in members for prefix in include_roots)
            # The host emits one include for each definition. Only cache within
            # this host pass, never reuse an ID after a source/locale change.
            if dynamic:
                try:
                    ranges = []
                    refs = []
                    generated[key] = generator.render(node, script, ranges=ranges, callbacks=refs)
                    callbacks.extend(refs)
                    line_ranges[key] = ranges
                except TriggerGenerationError as exc:
                    if not saved:
                        raise _ai_error(f"CustomAI: missing {filename}, {exc}", ident, exc.xml_path) from exc
                    fallbacks[filename] = str(exc)
            elif saved:
                fallbacks[filename] = "saved wave script requested"
            else:
                raise _ai_error(f"CustomAI: missing {filename}, rebuild AI scripts in SC2Editor", ident)
            sources = node.findall("SourcePlayer")
            if len(sources) > 1:
                raise _ai_error(f"CustomAI {ident}: multiple source players", ident, "SourcePlayer")
            # 16 is the editor's unassigned player sentinel.
            source = _player(sources[0], ident) if sources and sources[0].get("Value") != "16" else 16
            targets = tuple(sorted({_player(t, ident) for t in node.findall("TargetPlayer")}))
            definitions.append(Definition(script, source, targets))
        if not definitions:
            return None
        return cls(tuple(definitions), computer_players(read_member("MapInfo"), dynamic=dynamic),
                   generated, fallbacks, sha256(raw).hexdigest(), line_ranges, tuple(callbacks))

    def emit_dispatch(self, emit, default_value):
        emit("string[17] cai_playerAI;")
        emit("void InitCustomAI () {")
        emit("    int init_i;")
        emit("    for (init_i = 0; init_i <= 16; init_i += 1) {")
        emit("        cai_playerAI[init_i] = null;")
        emit("    }")
        emit("}")
        for name, result, signature in _DISPATCH:
            emit(f"{result} cai_{name} ({signature}) {{")
            arguments = [param.split()[1] for param in signature.split(", ")]
            by_player = "p" in arguments
            selector = "cai_playerAI[p]" if by_player else "ai"
            fallback = "return;" if result == "void" else f"return {default_value(result)};"
            if by_player:
                emit(f"    if (p < 0 || p >= 16) {{ {fallback} }}")
            if name == "start":
                emit("    cai_playerAI[p] = ai;")
            actuals = ", ".join(arg for arg in arguments if arg != "ai")
            prefix = "" if result == "void" else "return "
            for ai in self.definitions:
                call = f"{prefix}{ai.script}_{name}({actuals});"
                emit(f'    if ({selector} == "{ai.script}") {{ {call} }}')
            if result != "void":
                emit("    " + fallback)
            emit("}")

        emit("void cai_startall () {")
        assigned = set()
        for ai in self.definitions:
            if ai.player != 16:
                assigned.add(ai.player)
                emit(f'    cai_start("{ai.script}", {ai.player});')
        for player in self.computers:
            if player not in assigned:
                emit(f"    AICampaignStart({player});")
        emit("}")
        emit("void cai_runall () {")
        emit("    playergroup target = PlayerGroupEmpty();")
        for ai in self.definitions:
            if ai.player == 16 or not ai.targets:
                continue
            emit("    PlayerGroupClear(target);")
            for target in ai.targets:
                emit(f"    PlayerGroupAdd(target, {target});")
            emit(f"    cai_waves_run({ai.player}, target);")
        emit("}")
