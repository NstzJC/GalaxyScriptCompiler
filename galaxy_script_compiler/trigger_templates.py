"""Expansion of the command language in GUI FunctionDef/ScriptCode elements."""
import json
import re


class TemplateError(ValueError):
    pass


class Expansion(str):
    """Galaxy text with the emitting FunctionCall attached to its constituent spans."""

    def __new__(cls, parts):
        parts = tuple((text, owner) for text, owner in parts if text)
        result = super().__new__(cls, "".join(text for text, _ in parts))
        result.parts = parts
        return result

    def line_sources(self, default):
        """Keep the first token's owner and the owner emitting the physical newline separate."""
        line, owner = "", None
        for text, origin in self.parts:
            for i, part in enumerate(text.split("\n")):
                if i:
                    yield line, owner if owner is not None else default, origin if origin is not None else default
                    line, owner = "", None
                if owner is None and part.strip():
                    owner = origin
                line += part
        # The statement emitter terminates the last line after a nested call has returned.
        yield line, owner if owner is not None else default, default

    def lines_with_owners(self, default):
        for line, owner, _ in self.line_sources(default):
            yield line, owner


def _arguments(text, index):
    """Read balanced command arguments without treating quoted punctuation as syntax."""
    start = index
    depth = 1
    quoted = escaped = False
    args = []
    while index < len(text):
        ch = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
        elif ch == '"':
            quoted = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return args + [text[start:index]], index + 1
        elif ch == "," and depth == 1:
            args.append(text[start:index])
            start = index + 1
        index += 1
    raise TemplateError("unterminated GUI template command")


_MACRO = re.compile(r"#([A-Za-z_][A-Za-z_0-9]*)")
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')


def automatic_commands(source):
    """Mode 4 scans the current template and skips the arguments of each command as a unit."""
    index = 0
    while match := _MACRO.search(source, index):
        index = match.end()
        if source[index:index + 1] == "(":
            args, index = _arguments(source, index + 1)
            name = match[1].upper()
            if name in {"AUTOVAR", "INITAUTOVAR"}:
                yield name, [arg.strip() for arg in args]


def _command_line(text, start, end, name, parts, marker):
    """Apply the 6C96E0 newline rule to a command on its own line.

    Keep the statement terminator for actions and runtime assignments.
    Empty commands and conditional branches ending in LF need no extra LF.
    A child action inherits the slot's indentation across nested expansions.
    """
    if end < len(text) and text[end] != "\n":
        return end
    prefix = text[text.rfind("\n", 0, start) + 1:start]
    if prefix.strip(" "):
        return end
    last = next((part for part, _ in reversed(parts[marker:]) if part), "")
    if not last:
        literal, origin = parts[marker - 1]
        parts[marker - 1] = literal.removesuffix(prefix), origin
    elif prefix and name == "SUBFUNCS":
        parts[marker:] = [(part.replace("\n", "\n" + prefix), origin)
                          for part, origin in parts[marker:]]
    if not last or (name == "IFHAVESUBFUNCS" and last.endswith("\n")):
        return min(end + 1, len(text))
    return end


def expand_template(source, owner, parameters, subfunctions, *, sibling_index=None, command=None):
    """Evaluate only attested macros. Parameter text is never reinterpreted as a template.

    Each subfunction entry holds its slot kind and an ordered list of (callable, owner).
    Child calls are rendered lazily, inside the selected branch.
    """
    def join_parts(values, sep):
        parts = []
        for i, (value, child) in enumerate(values):
            if i:
                parts.append((sep, owner))
            parts.extend(value.parts if isinstance(value, Expansion) else [(value, child)])
        return parts

    def separator(expr):
        pieces = []
        index = 0
        while index < len(expr):
            if expr[index].isspace():
                index += 1
                continue
            literal = _QUOTED.match(expr, index)
            if literal:
                try:
                    pieces.append(json.loads(literal.group()))
                except ValueError as exc:
                    raise TemplateError("unsupported template delimiter escape") from exc
                index = literal.end()
                continue
            macro = re.match(r"#PARAM\(\s*(\w+)\s*\)", expr[index:], re.I)
            if not macro or len(parameters.get(macro[1].lower(), ())) != 1:
                raise TemplateError("unsupported GUI template delimiter")
            pieces.append(parameters[macro[1].lower()][0])
            index += macro.end()
        return "".join(pieces)

    def render(text):
        out = []
        index = 0
        while match := _MACRO.search(text, index):
            out.append((text[index:match.start()], owner))
            name, index = match[1].upper(), match.end()
            if index == len(text) or text[index] != "(":
                if command is not None and name in {"DEFRETURN", "SMARTBREAK", "SMARTCONTINUE", "CUSTOM"}:
                    out.append((command(name, []), owner))
                    continue
                raise TemplateError(f"unsupported GUI command #{name}")
            args, index = _arguments(text, index + 1)
            key = args[0].strip().lower()
            marker = len(out)
            if name == "PARAM" and key in parameters and len(args) in (1, 2):
                values = parameters[key]
                if not values:
                    continue
                if len(values) != 1 and len(args) == 1:
                    raise TemplateError(f"ambiguous parameter list for #PARAM({key})")
                delim = separator(args[1]) if len(args) == 2 else ""
                out.append((delim.join(values), owner))
            elif name == "SUBFUNCS" and key in subfunctions and len(args) in (1, 2):
                kind, children = subfunctions[key]
                if kind == "Condition" and not children:
                    out.append(("true", owner))
                    continue
                if kind == "Condition" and len(children) > 1 and len(args) == 1:
                    raise TemplateError(f"missing condition separator for #SUBFUNCS({key})")
                delim = separator(args[1]) if len(args) == 2 else "\n"
                values = [(build(), obj) for build, obj in children]
                out.extend(join_parts(values, delim))
            elif name == "IFHAVESUBFUNCS" and key in subfunctions and len(args) == 2:
                if subfunctions[key][1]:
                    out.extend(render(args[1]))
            elif name == "IFSUBFUNC" and len(args) == 2:
                if key not in {"any", "first", "notfirst", "last", "notlast"}:
                    raise TemplateError(f"unsupported #IFSUBFUNC position {key}")
                if sibling_index is not None:
                    idx, count = sibling_index
                    predicates = {"any": True, "first": idx == 0, "notfirst": idx > 0,
                                  "last": idx == count - 1, "notlast": idx < count - 1}
                    if predicates[key]:
                        out.append((args[1], owner))
            elif command is not None and name in {"AUTOVAR", "INITAUTOVAR", "PRESETIDENT"}:
                out.append((command(name, [v.strip() for v in args]), owner))
            else:
                raise TemplateError(f"unsupported GUI command #{name}({key})")
            if name in {"IFHAVESUBFUNCS", "INITAUTOVAR"} or (
                    name == "SUBFUNCS" and subfunctions[key][0] == "Action"):
                index = _command_line(text, match.start(), index, name, out, marker)
        out.append((text[index:], owner))
        return out

    return Expansion(render(source))
