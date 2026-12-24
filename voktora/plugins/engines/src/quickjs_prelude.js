(function (g) {
  'use strict';
  const fns = new Map(), cache = new Map();
  let counter = 0, onUnload = null;
  const enc = (a) => {
    if (typeof a === 'function') { fns.set(++counter, a); return { __fn: counter }; }
    if (Array.isArray(a)) return a.map(enc);
    if (a && typeof a === 'object') return Object.fromEntries(Object.entries(a).map(([k, v]) => [k, enc(v)]));
    return a;
  };
  const call = (name, args) => {
    const out = __host(JSON.stringify({ name, args: args.map(enc) }));
    if (out === '') return undefined;
    const r = JSON.parse(out);
    if (r && typeof r === 'object' && r.__error !== undefined) throw new Error(r.__error);
    return r;
  };
  const group = (prefix, extra) => new Proxy(extra || {}, {
    get: (target, name) => (name in target ? target[name] : (...args) => call(prefix + String(name), args)),
  });
  g.voktora = group('', {
    call: (name, ...args) => call(name, args),
    net: group('net.'), fs: group('fs.'), permissions: group('permissions.'),
    options: group('options.'), settings: group('settings.'),
  });
  const print = (level) => (...args) => __log(level, args.map((a) => (typeof a === 'object' ? JSON.stringify(a) : String(a))).join(' '));
  g.console = { log: print(1), info: print(1), debug: print(1), warn: print(2), error: print(3) };

  const resolve = (path, from) => {
    const parts = path.startsWith('.') ? from.split('/').slice(0, -1) : [];
    for (const p of path.split('/')) {
      if (p === '..') { if (!parts.length) throw new Error('Chemin hors du plugin : ' + path); parts.pop(); }
      else if (p && p !== '.') parts.push(p);
    }
    return parts.join('/');
  };
  const load = (path, from, entry) => {
    let file = resolve(path, from), source = null;
    for (const candidate of [file, file + '.js', file + '.json']) {
      source = __read(candidate);
      if (source !== null) { file = candidate; break; }
    }
    if (source === null) throw new Error('Module introuvable : ' + path);
    if (cache.has(file)) return cache.get(file).exports;
    const module = { exports: {} };
    cache.set(file, module);
    if (file.endsWith('.json')) return (module.exports = JSON.parse(source));
    const tail = entry ? '\n;return typeof onUnload === "function" ? onUnload : null;' : '';
    const fn = new Function('require', 'module', 'exports', source + tail);
    const result = fn((p) => load(p, file, false), module, module.exports);
    if (entry) onUnload = result;
    return module.exports;
  };

  return (raw) => {
    try {
      const m = JSON.parse(raw);
      let value = null;
      if (m.op === 'load') load(m.entry, '', true);
      else if (m.op === 'invoke') {
        const fn = fns.get(m.id);
        if (!fn) throw new Error('Rappel inconnu : ' + m.id);
        value = fn(...m.payload);
      } else if (m.op === 'unload' && onUnload) onUnload();
      return JSON.stringify(value === undefined ? null : value);
    } catch (e) {
      return JSON.stringify({ __plugin_error: e && e.stack ? String(e) + '\n' + e.stack : String(e) });
    }
  };
})(globalThis)
