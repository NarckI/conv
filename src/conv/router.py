"""Find the cheapest chain of backends from one extension to another."""
from __future__ import annotations

import heapq
import itertools
from collections import defaultdict

from .backends import ALL, Backend, Edge
from .formats import NO_INTERMEDIATE, family

HUBS = {"pdf"}  # may sit between any two families
# multi-step routes between these families give junk (e.g. png -> pdf -> md is an empty file)
DENY = {("image", "document"), ("image", "ebook"), ("image", "audio"), ("video", "document"),
        ("video", "pdf"), ("audio", "video"), ("image", "video"), ("data", "document"), ("data", "image")}

MAX_HOPS = 3
HOP_PENALTY = 0.25  # prefer fewer steps when costs tie


class Router:
    def __init__(self, backends: list[Backend] | None = None):
        self.backends = [b for b in (backends if backends is not None else ALL) if b.available()]
        self.graph: dict[str, list[Edge]] = defaultdict(list)
        for b in self.backends:
            for e in b.edges():
                self.graph[e.src].append(e)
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
        sf, df = family(src), family(dst)
        deny = (sf, df) in DENY
        tie = itertools.count()
        heap = [(0.0, next(tie), src, [])]
        seen: dict[tuple[str, int], float] = {}
        while heap:
            cost, _, node, path = heapq.heappop(heap)
            if node == dst:
                if deny and len(path) > 1:
                    continue
                return path
            if len(path) >= MAX_HOPS:
                continue
            key = (node, len(path))
            if seen.get(key, float("inf")) <= cost:
                continue
            seen[key] = cost
            if path and (node in NO_INTERMEDIATE or path[-1].multi):
                continue  # can't continue from here
            visited = {src} | {e.dst for e in path}
            for e in self.graph.get(node, []):
                if e.dst in visited:
                    continue
                if e.dst != dst and e.dst not in HUBS and family(e.dst) not in (sf, df):
                    continue
                heapq.heappush(heap, (cost + e.cost + HOP_PENALTY, next(tie), e.dst, path + [e]))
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
