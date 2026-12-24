import json
import sys
import traceback
import types

import _voktora

_functions = {}
_module = None


def _encode(value):
    if callable(value):
        number = len(_functions) + 1
        _functions[number] = value
        return {"__fn": number}
    if isinstance(value, (list, tuple)):
        return [_encode(v) for v in value]
    if isinstance(value, dict):
        return {k: _encode(v) for k, v in value.items()}
    return value


def call(name, *args):
    out = _voktora.host(json.dumps({"name": name, "args": _encode(list(args))}))
    if out == "":
        return None
    reply = json.loads(out)
    if isinstance(reply, dict) and "__error" in reply:
        raise RuntimeError(reply["__error"])
    return reply


class _Group:
    def __init__(self, prefix):
        self._prefix = prefix

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *args: call(self._prefix + name, *args)


class _Stream:
    def __init__(self, level):
        self.level, self.buffer = level, ""

    def write(self, text):
        self.buffer += text
        *lines, self.buffer = self.buffer.split("\n")
        for line in lines:
            _voktora.log(self.level, line)
        return len(text)

    def flush(self):
        if self.buffer:
            _voktora.log(self.level, self.buffer)
            self.buffer = ""


api = types.ModuleType("voktora")
api.call = call
api.__getattr__ = lambda name: _Group("").__getattr__(name)
for _name in ("net", "fs", "permissions", "options", "settings"):
    setattr(api, _name, _Group(_name + "."))
sys.modules["voktora"] = api
sys.stdout, sys.stderr = _Stream(1), _Stream(3)


def dispatch(raw):
    global _module
    try:
        message = json.loads(raw)
        value = None
        if message["op"] == "load":
            path = "/plugin/" + message["entry"]
            _module = types.ModuleType("plugin_main")
            _module.__file__ = path
            _module.voktora = api
            sys.modules["plugin_main"] = _module
            with open(path, encoding="utf-8") as handle:
                exec(compile(handle.read(), path, "exec"), _module.__dict__)
            activate = getattr(_module, "on_load", None)
            if activate:
                activate(api)
        elif message["op"] == "invoke":
            value = _functions[message["id"]](*message["payload"])
        elif message["op"] == "unload" and hasattr(_module, "on_unload"):
            _module.on_unload()
        return json.dumps(value)
    except BaseException:
        return json.dumps({"__plugin_error": traceback.format_exc()[-4000:]})
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
