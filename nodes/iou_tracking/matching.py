"""One-to-one matching for a single track priority tier."""

from math import fsum, isclose

Candidate = tuple[float, int, int]  # overlap, detection index, track ID


def _same_total(first: float, second: float) -> bool:
    return isclose(first, second, rel_tol=1e-12, abs_tol=1e-12)


def _improve_competing_groups(candidates: list[Candidate], chosen: dict[int, tuple[int, float]]) -> None:
    import networkx as nx

    graph = nx.Graph()
    graph.add_weighted_edges_from(
        (("box", index), ("track", identifier), score) for score, index, identifier in candidates
    )
    for nodes in nx.connected_components(graph):
        group = graph.subgraph(nodes)
        boxes = [node for node in nodes if node[0] == "box"]
        tracks = nodes.difference(boxes)
        greedy_total = fsum(chosen[index][1] for _, index in boxes if index in chosen)
        # A side cannot contribute more than the sum of its best incident edges.
        bounds = (fsum(max(data["weight"] for data in group[node].values()) for node in side)
                  for side in (boxes, tracks))
        if any(_same_total(greedy_total, bound) for bound in bounds):
            continue
        pairs = nx.max_weight_matching(group, maxcardinality=False)
        best_total = fsum(group.edges[a, b]["weight"] for a, b in pairs)
        if best_total <= greedy_total or _same_total(best_total, greedy_total):
            continue
        for _, index in boxes:
            chosen.pop(index, None)
        for first, second in pairs:
            box, track = (first, second) if first[0] == "box" else (second, first)
            chosen[box[1]] = (track[1], group.edges[box, track]["weight"])


def assign_by_overlap(candidates: list[Candidate], assignments: dict[int, int], claims: set[int]) -> None:
    """Maximize total overlap among free endpoints, keeping greedy order on ties."""
    eligible = sorted((edge for edge in candidates if edge[1] not in assignments and edge[2] not in claims),
                      reverse=True)
    positive = [edge for edge in eligible if edge[0] > 0]
    chosen: dict[int, tuple[int, float]] = {}
    occupied = set()
    for score, index, identifier in positive:
        if index not in chosen and identifier not in occupied:
            chosen[index] = (identifier, score)
            occupied.add(identifier)
    if len(positive) > len(chosen):
        _improve_competing_groups(positive, chosen)
    for index, (identifier, _) in chosen.items():
        assignments[index] = identifier
        claims.add(identifier)
    # A zero threshold permits disjoint boxes to match after positive links.
    for score, index, identifier in eligible:
        if score == 0 and index not in assignments and identifier not in claims:
            assignments[index] = identifier
            claims.add(identifier)
