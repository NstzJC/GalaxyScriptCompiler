"""Generate 98370 map-host virtual AI includes from the current XML snapshot.

The nine phases of 0x6526B0 are independent of main-script generation.
Unsupported XML must leave an explicit gap instead of silently dropping a step.
"""
from __future__ import annotations

import re

from .trigger_rules import TriggerGenerationError, display_identifier, escaped_literal


def _check(node, attributes=(), children=(), *, text=False):
    extra = set(node.attrib).difference(attributes)
    extra.update(child.tag for child in node if child.tag not in children)
    if extra or (not text and (node.text or "").strip()) or any((e.tail or "").strip() for e in node):
        raise TriggerGenerationError(f"unsupported {node.tag} content {sorted(extra)}")


def _number(node, key, maximum=0x7fffffff):
    literal = node.get(key, "")
    if not re.fullmatch(r"[0-9]{1,10}", literal) or int(literal) > maximum:
        raise TriggerGenerationError(f"invalid {node.tag}.{key} {literal!r}")
    return int(literal)


def _value(node, child, key, default=0):
    field = node.find(child)
    if field is None:
        return default
    _check(field, {key})
    return _number(field, key)


def _slots(node, tag):
    """Time and count slots are indexed by difficulty, not XML order."""
    slots = {}
    if node is not None:
        for item in node.findall(tag):
            _check(item, {"DiffLevel", "Value"})
            level = _number(item, "DiffLevel", 31)
            slots[level] = _number(item, "Value", 255 if tag == "Count" else 0x7fffffff)
    return [(d, n) for d, n in sorted(slots.items()) if n]


def _assign_levels(emit, var, slots):
    emit(f"{var} = 0;")
    for level, value in slots:
        emit(f"if (d == {level}) {{ {var} = {value}; }}")


def _guard(emit, fallback=""):
    emit(f"if (p < 0 || p >= 16) {{ return{fallback}; }}")


def _runner(emit, prefix, *, wave):
    tail = ", bool wait" if wave else ""
    wait = "wait" if wave else "false"
    emit(f"void {prefix}_run (int p, playergroup target{tail}) {{")
    emit(f"{prefix}_runPlayer = p;")
    emit(f"{prefix}_runTarget = PlayerGroupCopy(target);")
    emit(f"TriggerExecute({prefix}_trigger, false, {wait});")
    emit("}")


_OPTIONS = {"OnceOnly", "CreateUnits", "InitOff", "NoWait"}
_TIMES = {"Arrival", "GatherTime", "FinalWait", "TurnedOff", "EditorDelay"}
_POINT_TYPES = {"TargetPoint", "Gather", "Create", "Waypoint", "Transport"}


def _points(emit, points, kinds):
    for point in points:
        kind = point.get("Type")
        if kind not in kinds:
            continue
        location = f'PointFromId({_number(point, "Id")})'
        active = set()
        for item in point:
            _check(item, {"DiffLevel"})
            active.add(_number(item, "DiffLevel", 31))
        if active:
            guard = " || ".join(f"(d == {d})" for d in sorted(active))
            emit(f"if ({guard}) {{")
        if kind == "TargetPoint":
            emit(f"AIAttackWaveSetTargetPoint(p, {location});")
        elif kind == "Gather":
            emit(f"gatherPoint = {location};")
            emit("AIAttackWaveSetGatherPoint(p, gatherPoint);")
        elif kind == "Create":
            emit(f"createPoint = {location};")
        else:
            transport = "true" if kind == "Transport" else "false"
            emit(f"AIAttackWaveAddWaypoint(p, {location}, {transport});")
        if active:
            emit("}")


def _units(emit, prefix, units, create, points):
    if create:
        emit("createPoint = gatherPoint;")
        _points(emit, points, {"Create"})
        emit(f"{prefix}_lastUnits[p] = UnitGroupEmpty();")
    for unit in units:
        _check(unit, {"Type"}, {"Count"})
        if not unit.get("Type"):
            raise TriggerGenerationError("missing Unit.Type")
        # 6584DA..65851F copies the unit ID and inserts two literal quotes.
        kind = '"' + unit.get("Type") + '"'
        counts = _slots(unit, "Count")
        if create:
            _assign_levels(emit, "createCount", counts)
            emit("if (createCount > 0) {")
            emit(f"UnitCreate(createCount, {kind}, 0, p, createPoint, PointGetFacing(createPoint));")
            emit("AIAttackWaveUseGroup(p, UnitLastCreatedGroup());")
            emit(f"UnitGroupAddUnitGroup({prefix}_lastUnits[p], UnitLastCreatedGroup());")
            emit("}")
        else:
            for level, count in counts:
                emit(f"AIAttackWaveAddUnits({level + 1}, {count}, {kind});")


def _wave_state(emit, name, once, create, enabled):
    fields = [("bool", "enabled", "true" if enabled else "false")]
    if once:
        fields.append(("bool", "hasRun", "false"))
    if create:
        fields.append(("unitgroup", "lastUnits", "null"))
    fields.append(("wave", "lastWave", "null"))
    for kind, field, _ in fields:
        emit(f"{kind}[17] {name}_{field};")
    emit(f"trigger {name}_trigger = null;")
    emit(f"int {name}_runPlayer;")
    emit(f"playergroup {name}_runTarget;")
    emit(f"void {name}_init () {{")
    emit("int init_i;")
    emit("for (init_i = 0; init_i <= 16; init_i += 1) {")
    for _, field, value in fields:
        emit(f"{name}_{field}[init_i] = {value};")
    emit("}")
    emit(f'{name}_trigger = TriggerCreate("{name}_runFunc");')
    emit("}")
    emit(f"void {name}_enable (int p, bool val) {{")
    _guard(emit)
    emit(f"{name}_enabled[p] = val;")
    emit("}")
    getters = [("bool", "isEnabled", "enabled", "false")]
    if create:
        getters.append(("unitgroup", "createdUnits", "lastUnits", "null"))
    getters.append(("wave", "createdWave", "lastWave", "null"))
    for kind, method, field, fallback in getters:
        emit(f"{kind} {name}_{method} (int p) {{")
        _guard(emit, " " + fallback)
        emit(f"return {name}_{field}[p];")
        emit("}")


def _selectors(emit, script, waves):
    # 0x65CF60 dispatches over actual waves. A Link schedules one but
    # contributes neither a function nor another selector arm.
    for kind, action, signature, args, fallback in (
        ("void", "enable", ", bool val", ", val", ""),
        ("bool", "isEnabled", "", "", "false"),
        ("unitgroup", "createdUnits", "", "", "null"),
        ("wave", "createdWave", "", "", "null"),
        ("void", "run", ", playergroup target, bool wait", ", target, wait", ""),
    ):
        emit(f"{kind} {script}_wave_{action} (int w, int p{signature}) {{")
        for ident, step in waves.items():
            if action == "createdUnits" and step.find("CreateUnits") is None:
                continue
            ret = "return " if fallback else ""
            emit(f"if (w == {ident}) {{ {ret}{script}_wave{ident}_{action}(p{args}); }}")
        if fallback:
            emit(f"return {fallback};")
        emit("}")


def _sequence(emit, script, waves, sequence, repeat):
    prefix = script + "_waves"
    emit(f"trigger {prefix}_trigger = null;")
    emit(f"int {prefix}_runPlayer;")
    emit(f"playergroup {prefix}_runTarget;")
    emit(f"void {prefix}_init () {{")
    emit(f'{prefix}_trigger = TriggerCreate("{prefix}_runFunc");')
    emit("}")
    emit(f"bool {prefix}_runFunc (bool c, bool a) {{")
    emit(f"int p = {prefix}_runPlayer;")
    emit(f"playergroup target = {prefix}_runTarget;")
    _guard(emit, " false")

    def run(ident):
        wait = ident not in waves or waves[ident].find("NoWait") is None
        emit(f"{script}_wave{ident}_run(p, target, {str(wait).lower()});")
        if not wait:
            emit("Wait(0, c_timeAI);")

    for ident in sequence:
        run(ident)
    if sequence and repeat:
        emit("while (true) {")
        for ident in sequence[-repeat:]:
            run(ident)
        emit("}")
    emit("return true;")
    emit("}")
    _runner(emit, prefix, wave=False)
    emit(f"void {prefix}_enable (int p, bool val) {{")
    _guard(emit)
    for ident in waves:
        emit(f"{script}_wave{ident}_enable(p, val);")
    emit("}")
    emit(f"void {prefix}_stop () {{")
    emit(f"TriggerStop({prefix}_trigger);")
    for ident in waves:
        emit(f"TriggerStop({script}_wave{ident}_trigger);")
    emit("}")


def _configuration(emit, script, waves, gather, custom_init, emit_init):
    emit(f"void {script}_setDefGather (int p, point val) {{")
    _guard(emit)
    emit(f"{script}_defGather[p] = val;")
    emit("}")
    for kind, name in (("string", "CustomData"), ("wave", "LastWave")):
        emit(f"{kind} {script}_get{name} (int p) {{")
        _guard(emit, " null")
        emit(f"return {script}_{name[0].lower()}{name[1:]}[p];")
        emit("}")
    emit(f"bool {script}_initialized = false;")
    emit(f"void {script}_start (int p) {{")
    emit("int init_i;")
    _guard(emit)
    emit(f"if (!{script}_initialized) {{")
    for ident in waves:
        emit(f"{script}_wave{ident}_init();")
    emit(f"{script}_waves_init();")
    emit("for (init_i = 0; init_i <= 16; init_i += 1) {")
    emit(f"{script}_defGather[init_i] = PointFromId({gather});")
    emit("}")
    emit(f"{script}_initialized = true;")
    emit("}")
    emit("AICampaignStart(p);")
    if custom_init:
        emit_init(f"{custom_init}(p);")
    emit("}")


class WaveGenerator:
    """Resolve AI callback references in the same locale as the main GUI script."""

    def __init__(self, trigger_root, strings):
        self.triggers = {}
        if trigger_root is not None:
            self.triggers = {e.get("Id"): e for e in trigger_root.findall("Element[@Type='Trigger']")}
        self.strings = strings or {}

    def _callback(self, emit, ref, *, after=False):
        if ref is None:
            return
        config = ref.tag == "ConfigTrigger"
        ident = ref.get("Value" if config else "Trigger")
        if not ident or ident == "00000000" or after != (ref.get("TriggerRunAtEnd") == "1"):
            return
        trigger = self.triggers.get(ident)
        if trigger is None:
            raise TriggerGenerationError(f"unresolved AI trigger {ident}")
        name = trigger.findtext("Identifier")
        if not name:
            display = self.strings.get("Trigger/Name/" + ident)
            if display:
                name = display_identifier(display, "Trigger")
        if not name or not re.fullmatch(r"[A-Za-z0-9_]+", name):
            raise TriggerGenerationError(f"unresolved AI trigger name {ident}")
        wait = "true" if not config and ref.get("TriggerWait") == "1" else "false"
        emit(f'TriggerExecute(TriggerFind("gt_{name}_Func"), true, {wait});')
        return ident, f"gt_{name}_Func"

    @staticmethod
    def _timed_wait(emit, time, var, callback):
        _assign_levels(emit, var, _slots(time, "Duration"))
        callback(time)
        emit(f"if ({var} > 0) {{ Wait({var}, c_timeAI); }}")
        callback(time, after=True)

    def _wave(self, emit, script, ident, step, callback):
        prefix = f"{script}_wave{ident}"
        times = {}
        for time in step.findall("Time"):
            _check(time, {"Type", "Trigger", "TriggerRunAtEnd", "TriggerWait"}, {"Duration"})
            key = time.get("Type")
            if key not in _TIMES or key in times:
                raise TriggerGenerationError(f"unsupported or repeated Time type {key}")
            if any(time.get(flag, "0") not in ("0", "1") for flag in ("TriggerRunAtEnd", "TriggerWait")):
                raise TriggerGenerationError("invalid AI callback flags")
            times[key] = time
        points = step.findall("Point")
        for point in points:
            _check(point, {"Type", "Id"}, {"Active"})
            if point.get("Type") not in _POINT_TYPES:
                raise TriggerGenerationError("unsupported AI Point type")
        units = step.findall("Unit")
        once = step.find("OnceOnly") is not None
        create = step.find("CreateUnits") is not None
        _wave_state(emit, prefix, once, create, step.find("InitOff") is None)
        emit(f"bool {prefix}_runFunc (bool c, bool a) {{")
        emit(f"int p = {prefix}_runPlayer;")
        emit(f"playergroup target = {prefix}_runTarget;")
        emit("int d;")
        emit("point gatherPoint = null;")
        if create:
            emit("int createCount = 0;")
            emit("point createPoint = null;")
        for var in ("ta", "tg", "ts", "tf", "td"):
            emit(f"int {var} = 0;")
        _guard(emit, " false")
        emit("d = PlayerDifficulty(p);")
        emit(f"if (!{prefix}_enabled[p]) {{")
        self._timed_wait(emit, times.get("TurnedOff"), "td", callback)
        emit("return true;")
        emit("}")
        if once:
            emit(f"if ({prefix}_hasRun[p]) {{")
            emit("Wait(0, c_timeAI);")
            emit("return true;")
            emit("}")
            emit(f"{prefix}_hasRun[p] = true;")
        config = step.find("ConfigData")
        if config is not None:
            _check(config, {"Value"})
        data = "" if config is None else config.get("Value", "")
        # 657245 invokes 600E30 with escape=1, unlike the unit ID above.
        emit(f"{script}_customData[p] = {escaped_literal(data)};")
        arrival, gather = times.get("Arrival"), times.get("GatherTime")
        _assign_levels(emit, "ta", _slots(arrival, "Duration"))
        _assign_levels(emit, "tg", _slots(gather, "Duration"))
        emit("ts = ta;")
        callback(arrival)
        emit("if (tg > 0 && tg < ta) {")
        emit("Wait(ta - tg, c_timeAI);")
        emit("ts = tg;")
        emit("}")
        callback(gather)
        emit("AIAttackWaveSetTargetPlayer(p, target);")
        _points(emit, points, {"TargetPoint"})
        emit(f"gatherPoint = {script}_defGather[p];")
        emit("AIAttackWaveSetGatherPoint(p, gatherPoint);")
        _points(emit, points, {"Gather"})
        emit("AIAttackWaveClearWaypoints(p);")
        _points(emit, points, {"Waypoint", "Transport"})
        _units(emit, prefix, units, create, points)
        config_trigger = step.find("ConfigTrigger")
        if config_trigger is not None:
            _check(config_trigger, {"Value"})
        callback(config_trigger)
        if units:
            emit("AIAttackWaveSend(p, ts, false);")
            emit(f"{prefix}_lastWave[p] = WaveLastCreated();")
            emit(f"{script}_lastWave[p] = {prefix}_lastWave[p];")
        emit("Wait(ts, c_timeAI);")
        callback(arrival, after=True)
        callback(gather, after=True)
        self._timed_wait(emit, times.get("FinalWait"), "tf", callback)
        emit("return true;")
        emit("}")
        _runner(emit, prefix, wave=True)

    def render(self, node, script, *, ranges=None, callbacks=None):
        _check(node, {"Id", "Color"}, {"SourcePlayer", "TargetPlayer", "GatherDefault", "RepeatWaves",
                                        "CustomScript", "CustomInit", "Step"})
        for key in ("CustomScript", "CustomInit", "GatherDefault", "RepeatWaves"):
            if len(node.findall(key)) > 1:
                raise TriggerGenerationError(f"multiple {key} elements")
            if key in ("CustomScript", "CustomInit") and node.find(key) is not None:
                _check(node.find(key), text=True)
        lines = ['include "TriggerLibs/natives"', 'include "TriggerLibs/AI"', 'include "TriggerLibs/Computer"',
                 f"point[17] {script}_defGather;", f"string[17] {script}_customData;", f"wave[17] {script}_lastWave;"]
        # ScriptCode can span several physical lines. Track intervals at
        # emission time, never by searching for the first matching substring.
        extra_lines = 0

        def locate(start, path):
            nonlocal extra_lines
            first = start + extra_lines + 1
            extra_lines += sum(line.count("\n") for line in lines[start:])
            if ranges is not None:
                ranges.append((first, len(lines) + extra_lines, path))

        def emit_init(text):
            lines.append(text)
            locate(len(lines) - 1, "CustomInit")

        def emit_callback(ref, *, after=False):
            target = self._callback(lines.append, ref, after=after)
            if target and callbacks is not None:
                field = "ConfigTrigger" if ref.tag == "ConfigTrigger" else f"Time[@Type='{ref.get('Type')}']"
                callbacks.append({"definition": script[2:], "wave_id": ident,
                                  "xml_path": f"{path}/{field}", "trigger_id": target[0], "function": target[1],
                                  "generated_line": len(lines) + extra_lines})

        if node.findtext("CustomScript"):
            lines.append(node.findtext("CustomScript"))
            locate(len(lines) - 1, "CustomScript")
        sequence, waves = [], {}
        for index, step in enumerate(node.findall("Step"), 1):
            path = f"Step[{index}]"
            start = len(lines)
            try:
                _check(step, {"Id", "Type", "Text", "SkipInEditor"},
                       _OPTIONS | {"ConfigTrigger", "ConfigData", "Time", "Unit", "Point"})
                if step.get("Type") == "Comment":
                    continue
                ident = _number(step, "Id")
                sequence.append(ident)
                if step.get("Type") == "Link":
                    continue
                if step.get("Type") != "Wave" or ident in waves:
                    raise TriggerGenerationError(f"unsupported or duplicate Step {ident}")
                path = f"Step[@Type='Wave'][@Id='{step.get('Id')}']"
                for key in _OPTIONS | {"ConfigTrigger", "ConfigData"}:
                    if len(step.findall(key)) > 1:
                        raise TriggerGenerationError(f"duplicate {key}")
                    if key in _OPTIONS and step.find(key) is not None:
                        _check(step.find(key))
                waves[ident] = step
                self._wave(lines.append, script, ident, step, emit_callback)
            except TriggerGenerationError as exc:
                exc.xml_path = path
                raise
            locate(start, path)
        _selectors(lines.append, script, waves)
        _sequence(lines.append, script, waves, sequence, _value(node, "RepeatWaves", "Value"))
        _configuration(lines.append, script, waves, _value(node, "GatherDefault", "Id"),
                       (node.findtext("CustomInit") or "").strip(), emit_init)
        return "\n".join(lines) + "\n"
