"""Positions des fichiers selon la forme choisie. Coordonnées dans un carré [-1, 1] ; sans dépendance Qt."""

from __future__ import annotations

import math
import random

SHAPES = {"network": "Réseau", "sphere": "Sphère 3D", "radial": "Radial par dossier", "treemap": "Carte des tailles"}


def network(names: list[str], links: list[tuple[str, str]], steps: int = 0) -> dict[str, tuple[float, float]]:
    """Forces : les fichiers liés s'attirent, tous se repoussent. Les fichiers isolés forment une couronne. Déterministe."""
    degree = dict.fromkeys(names, 0)
    pairs = [(a, b) for a, b in links if a in degree and b in degree]
    for a, b in pairs:
        degree[a] += 1
        degree[b] += 1
    linked = [n for n in names if degree[n]]
    alone = [n for n in names if not degree[n]]
    out = {}
    for i, name in enumerate(alone):
        angle = 2 * math.pi * i / len(alone)
        out[name] = (math.cos(angle), math.sin(angle))
    if not linked:
        return out
    rng = random.Random(7)
    pos = {n: [rng.uniform(-1, 1), rng.uniform(-1, 1)] for n in linked}
    k = 1.8 / math.sqrt(len(linked))
    steps = steps or max(40, min(200, 30000 // len(linked)))
    for step in range(steps):
        move = {n: [-pos[n][0] * 0.02, -pos[n][1] * 0.02] for n in linked}
        for i, a in enumerate(linked):
            ax, ay = pos[a]
            for b in linked[i + 1:]:
                dx, dy = ax - pos[b][0], ay - pos[b][1]
                f = k * k / (dx * dx + dy * dy or 1e-6)
                move[a][0] += dx * f
                move[a][1] += dy * f
                move[b][0] -= dx * f
                move[b][1] -= dy * f
        for a, b in pairs:
            dx, dy = pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]
            # un fichier utilisé partout n'aspire pas tout le graphe : l'attraction est partagée entre ses liens
            f = math.hypot(dx, dy) / k * 0.12 / math.sqrt(max(degree[a], degree[b]))
            move[a][0] -= dx * f
            move[a][1] -= dy * f
            move[b][0] += dx * f
            move[b][1] += dy * f
        limit = 0.12 * (1 - step / steps) + 0.004
        for n in linked:
            mx, my = move[n]
            size = math.hypot(mx, my) or 1e-6
            pos[n][0] += mx / size * min(size, limit)
            pos[n][1] += my / size * min(size, limit)
    # répartition par rang de distance : la forme est gardée, le centre reste lisible
    cx = sum(p[0] for p in pos.values()) / len(pos)
    cy = sum(p[1] for p in pos.values()) / len(pos)
    ranked = sorted(linked, key=lambda n: math.hypot(pos[n][0] - cx, pos[n][1] - cy))
    room = 0.86 if alone else 1.0
    for rank, name in enumerate(ranked):
        angle = math.atan2(pos[name][1] - cy, pos[name][0] - cx)
        radius = room * math.sqrt((rank + 0.5) / len(ranked))
        out[name] = (radius * math.cos(angle), radius * math.sin(angle))
    return out


def sphere(names: list[str]) -> dict[str, tuple[float, float, float]]:
    """Répartition régulière (spirale de Fibonacci)."""
    out = {}
    for i, name in enumerate(sorted(names)):
        y = 1 - 2 * (i + 0.5) / len(names)
        r, a = math.sqrt(max(0.0, 1 - y * y)), i * math.pi * (3 - math.sqrt(5))
        out[name] = (r * math.cos(a), y, r * math.sin(a))
    return out


def radial(names: list[str]) -> dict[str, tuple[float, float]]:
    """Un secteur par dossier ; les fichiers plus profonds sont plus loin du centre."""
    ordered = sorted(names, key=lambda n: (n.rsplit("/", 1)[0] if "/" in n else "", n))
    depth = max((n.count("/") for n in ordered), default=0) + 1
    out = {}
    for i, name in enumerate(ordered):
        angle = 2 * math.pi * i / len(ordered)
        r = 0.45 + 0.55 * (name.count("/") + 1) / depth - (0.07 if i % 2 else 0)
        out[name] = (r * math.cos(angle), r * math.sin(angle))
    return out


def treemap(weights: list[tuple[str, float]], x: float = -1, y: float = -1, w: float = 2,
            h: float = 2) -> dict[str, tuple[float, float, float, float]]:
    """Rectangles proportionnels aux tailles, par découpes successives en deux moitiés équilibrées."""
    items = sorted(weights, key=lambda item: -item[1])
    out: dict[str, tuple[float, float, float, float]] = {}

    def split(part, x, y, w, h):
        if len(part) == 1:
            out[part[0][0]] = (x, y, w, h)
            return
        total, acc, cut = sum(v for _, v in part), 0.0, 1
        for i, (_, value) in enumerate(part[:-1]):
            acc += value
            cut = i + 1
            if acc >= total / 2:
                break
        ratio = sum(v for _, v in part[:cut]) / total
        if w >= h:
            split(part[:cut], x, y, w * ratio, h)
            split(part[cut:], x + w * ratio, y, w * (1 - ratio), h)
        else:
            split(part[:cut], x, y, w, h * ratio)
            split(part[cut:], x, y + h * ratio, w, h * (1 - ratio))

    if items:
        split([(n, max(v, 1.0)) for n, v in items], x, y, w, h)
    return out
