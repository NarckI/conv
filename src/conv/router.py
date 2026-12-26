"""Find the cheapest chain of backends from one extension to another."""
from __future__ import annotations

import heapq
import itertools
from collections import defaultdict
from dataclasses import replace

from .backends import ALL, Backend, Edge
from .formats import NO_INTERMEDIATE, families

HUBS = {"pdf"}  # may sit between any two families
# multi-step routes between these families give junk (e.g. png -> pdf -> md is an empty file)
DENY = {("image", "document"), ("image", "ebook"), ("image", "audio"), ("video", "document"),
        ("video", "pdf"), ("audio", "video"), ("image", "video"), ("data", "document"), ("data", "image"),
        ("comic", "document")}

MAX_HOPS = 3
HOP_PENALTY = 0.25  # prefer fewer steps when costs tie


def denied(sf: frozenset[str], df: frozenset[str]) -> bool:
    """True unless at least one family of the source may become every family of the target."""
    return all(any((s, d) in DENY for d in df) for s in sf)


class Router:
    def __init__(self, backends: list[Backend] | None = None, everything: bool = False):
        """With everything=True, tools that aren't installed take part too, at a price that keeps them a last resort."""
        self.known = backends if backends is not None else ALL
        self.backends = [b for b in self.known if everything or b.available()]
        self.graph: dict[str, list[Edge]] = defaultdict(list)
        for b in self.backends:
            have = {(e.src, e.dst) for e in b.edges()} if b.available() else set()
            for e in b.possible() if everything else b.edges():
                self.graph[e.src].append(e if not everything or (e.src, e.dst) in have else replace(e, cost=e.cost + 100))
        # keep only the cheapest edge per (src, dst)
        for src, edges in self.graph.items():
            best: dict[str, Edge] = {}
            for e in edges:
                if e.dst not in best or e.cost < best[e.dst].cost:
                    best[e.dst] = e
            self.graph[src] = list(best.values())

    def route(self, src: str, dst: str) -> list[Edge] | None:
        """Cheapest path src -> dst using at most MAX_HOPS steps."""
        if src == dst:
            return None
        sf, df = families(src), families(dst)
        ok = sf | df
        max_hops = 1 if denied(sf, df) else MAX_HOPS  # a direct edge is always fine
        tie = itertools.count()
        heap = [(0.0, next(tie), src, [])]
        seen: dict[tuple[str, int], float] = {}
        while heap:
            cost, _, node, path = heapq.heappop(heap)
            if node == dst:
                return path
            if path and (node in NO_INTERMEDIATE or path[-1].multi):
                continue  # can't continue from here
            key = (node, len(path))
            if seen.get(key, float("inf")) <= cost:
                continue
            seen[key] = cost
            last = len(path) + 1 >= max_hops
            visited = {src} | {e.dst for e in path}
            for e in self.graph.get(node, []):
                if e.dst in visited:
                    continue
                if e.dst != dst and (last or (e.dst not in HUBS and not families(e.dst) & ok)):
                    continue
                heapq.heappush(heap, (cost + e.cost + HOP_PENALTY, next(tie), e.dst, path + [e]))
        return None

    def missing(self, src: str, dst: str) -> list[str]:
        """Tools to install before src -> dst works, or [] when that wouldn't help."""
        here = {b.name: {(e.src, e.dst) for e in b.edges()} for b in self.backends}
        route = Router(self.known, everything=True).route(src, dst) or []
        return list(dict.fromkeys(e.backend.name for e in route if (e.src, e.dst) not in here.get(e.backend.name, ())))

    def same(self, ext: str, option: str) -> Edge | None:
        """A step from a format to itself, for changing only the size or quality."""
        for b in self.backends:
            edges = b.edges()
            if (b.accepts(ext, ext, option) and any(e.src == ext for e in edges) and any(e.dst == ext for e in edges)):
                return Edge(ext, ext, 1, b)
        return None

    def targets(self, src: str) -> dict[str, list[Edge]]:
        """Every extension reachable from src, with its route."""
        out = {}
        for dst in sorted(self.all_formats()):
            if dst != src:
                r = self.route(src, dst)
                if r:
                    out[dst] = r
        return out

    def all_formats(self) -> set[str]:
        fm = set(self.graph)
        for edges in self.graph.values():
            fm.update(e.dst for e in edges)
        return fm
