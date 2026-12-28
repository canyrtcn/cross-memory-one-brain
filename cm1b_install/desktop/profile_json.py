"""Edit just the changed values of a JSONC / common JSON5 client profile.

Keep comments, formatting and unrelated settings. Reject ambiguous or unsupported
syntax before writing. Configuration.edit also compares the entire parsed result.
"""

from __future__ import annotations

import json
import re


_SPACE = re.compile(r"(?:\s+|//[^\r\n]*|/\*.*?\*/)*", re.S)
_KEY = re.compile(r"[A-Za-z_$][\w$]*")
_SINGLE = re.compile(r"'(?:[^'\\\r\n]|\\.)*'")


class ProfileJSON:
    def __init__(self, text: str, *, allow_keys: bool):
        self.text = text
        self.allow_keys = allow_keys
        self.spans = {}
        self.members = {}
        self.pos = 0
        self.value = self._read(())
        if self._next() or not isinstance(self.value, dict):
            raise ValueError("Expected one JSON object.")

    def _next(self):
        self.pos = _SPACE.match(self.text, self.pos).end()
        return self.text[self.pos : self.pos + 1]

    def _take(self, char):
        if self._next() == char:
            self.pos += 1
            return True
        return False

    def _scalar(self, *, key=False):
        if self.allow_keys:
            if key and (m := _KEY.match(self.text, self.pos)):
                self.pos = m.end()
                return m.group()
            if m := _SINGLE.match(self.text, self.pos):
                self.pos = m.end()
                raw = m.group()[1:-1].replace("\\'", "'").replace('"', '\\"')
                return json.loads('"' + raw + '"')
        value, self.pos = json.JSONDecoder().raw_decode(self.text, self.pos)
        return value

    def _read(self, path):
        if len(path) > 80:
            raise ValueError("Settings nested too deeply.")
        token = self._next()
        start = self.pos
        if token in ("{", "["):
            obj = token == "{"
            end = "}" if obj else "]"
            value = {} if obj else []
            self.pos += 1
            while not self._take(end):
                member = self.pos
                if obj:
                    key = self._scalar(key=True)
                    if not isinstance(key, str) or key in value or not self._take(":"):
                        raise ValueError("Duplicate or invalid key.")
                    value[key] = self._read((*path, key))
                else:
                    value.append(self._read((*path, len(value))))
                comma = self._take(",")
                if obj:
                    self.members[(*path, key)] = (member, self.pos if comma else None)
                if not comma and self._next() != end:
                    raise ValueError("Missing comma.")
        else:
            value = self._scalar()
        self.spans[path] = (start, self.pos)
        return value

    def merge(self, path, entry):
        server_path = path
        updated = entry
        edits = []
        def dumps(obj):
            return json.dumps(obj, ensure_ascii=False, allow_nan=False)

        while path not in self.spans:
            updated = {path[-1]: updated}
            path = path[:-1]
        old = self.value
        for key in path:
            old = old[key]
        if path != server_path:
            updated = {**old, **updated}

        def visit(scope, before, after):
            added = {}
            for key, new in after.items():
                child = (*scope, key)
                if key not in before:
                    added[key] = new
                elif before[key] == new:
                    continue
                elif isinstance(new, dict) and isinstance(before[key], dict):
                    visit(child, before[key], new)
                else:
                    edits.append((*self.spans[child], dumps(new)))
            for key in before.keys() - after.keys():
                if key != "disabled" or scope != server_path:
                    raise ValueError("Refusing to remove unrelated settings.")
                child = (*scope, key)
                start, comma_end = self.members[child]
                stop = comma_end or self.spans[child][1]
                if not comma_end and len(before) > 1:
                    prior = list(before)[-2]
                    start = self.members[(*scope, prior)][1] - 1
                edits.append((start, stop, ""))
            if added:
                pos = self.spans[scope][0] + 1
                suffix = ", " if before.keys() & after.keys() else ""
                edits.append((pos, pos, dumps(added)[1:-1] + suffix))

        visit(path, old, updated)
        output = self.text
        for start, end, data in sorted(edits, reverse=True):
            output = output[:start] + data + output[end:]
        return output
