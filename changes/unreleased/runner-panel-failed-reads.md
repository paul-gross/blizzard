---
kind: fixed
surfaces: [board]
---

The runner panel no longer passes a failed read off as current. Once every runner's read fails, each runner's
unreachable line says its items aren't shown rather than that they may be stale. A binding whose runner has not been
read shows no agents-in-use count instead of 0. The board rail's host panel names each runner, among those the Runner
filter leaves, whose status could not be read, and shows no light, brakes, or counts from that runner's earlier reading.
At phone width the stacked Chunks panel keeps its empty and unavailable line whole.
