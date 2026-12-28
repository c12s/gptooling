import random
import string
from typing import Dict, List, Any, Iterator, Optional, Tuple

from model.classes import GraphGenModel, NodeDef, EdgeDef
from model.classes import IntType, FloatType, StringType, EnumType, BoolType, DateType, UNBOUNDED_CAP


class GenerationError(Exception):
    pass


#zahteva pip install exrex
def generate_value(prop_type, index, rng):

    if isinstance(prop_type, IntType):
        lo = prop_type.min if prop_type.min is not None else 0
        hi = prop_type.max if prop_type.max is not None else 1_000_000
        return rng.randint(lo, hi)

    if isinstance(prop_type, FloatType):
        lo = prop_type.min if prop_type.min is not None else 0.0
        hi = prop_type.max if prop_type.max is not None else 1.0
        return round(rng.uniform(lo, hi), 4)

    if isinstance(prop_type, StringType):
        pattern = prop_type.pattern
        if pattern is None:
            return _random_string(rng, length=8)
        return _generate_from_pattern(pattern, index)

    if isinstance(prop_type, EnumType):
        return rng.choice(prop_type.values)

    if isinstance(prop_type, BoolType):
        return rng.choice([True, False])

    if isinstance(prop_type, DateType):
        return _random_datetime(rng)

    raise ValueError(f"Unknown property type: {prop_type}")


def _generate_from_pattern(pattern, index):
    if '{id}' in pattern:
        return pattern.replace('{id}', str(index))

    try:
        import exrex
        return exrex.getone(pattern)
    except ImportError:
        raise ImportError(
            "Package 'exrex', for regex, not installed. Install with: pip install exrex"
        )


def _random_string(rng, length = 8):
    alphabet = string.ascii_lowercase
    return ''.join(rng.choice(alphabet) for _ in range(length))


def _random_datetime(rng):
    import datetime
    start = datetime.datetime(2020, 1, 1)
    delta_days = (datetime.datetime.now() - start).days
    random_day = rng.randint(0, max(delta_days, 1))
    dt = start + datetime.timedelta(days=random_day)
    return dt.isoformat()


def generate_node_properties(node, index, rng):
    props = {}
    for prop in node.properties:
        props[prop.name] = generate_value(prop.type, index, rng)
    return props


def generate_nodes(node, count, rng, batch_size= 5000):
    batch = []
    for i in range(count):
        record = {
            "_id": f"{node.name}_{i}",
            **generate_node_properties(node, i, rng),
        }
        batch.append(record)

        if len(batch) >= batch_size:
            yield batch
            batch = []

    if batch:
        yield batch


def _generate_covering_edges(edge, source_ids, target_ids, rng, sharing_mode="Shared", batch_size=5000):
    card = edge.cardinality
    min_edges = card.min if card else 1
    max_edges = (
        card.max if card and not card.is_unbounded()
        else UNBOUNDED_CAP
    ) if card else 1

    source_count = len(source_ids)
    target_count = len(target_ids)

    if source_count == 0:
        if target_count:
            raise GenerationError(
                f"Covering edge '{edge.name}' has {target_count} targets but 0 sources"
            )
        return

    if sharing_mode == "NotShared":
        if target_count < min_edges * source_count:
            raise GenerationError(
                f"Covering edge '{edge.name}' NotShared is infeasible: "
                f"{source_count} sources * minimum {min_edges} = "
                f"{min_edges * source_count} required targets, but only "
                f"{target_count} targets exist"
            )
        if target_count > max_edges * source_count:
            raise GenerationError(
                f"Covering edge '{edge.name}' NotShared is infeasible: "
                f"{target_count} targets exceed {max_edges * source_count} capacity "
                f"({source_count} sources * maximum {max_edges}); "
                f"change percentages or cardinality"
            )

        shuffled_targets = list(target_ids)
        rng.shuffle(shuffled_targets)

        counts = [min_edges] * source_count
        remaining = target_count - min_edges * source_count
        source_order = list(range(source_count))
        rng.shuffle(source_order)

        while remaining:
            placed_extra = False
            for source_index in source_order:
                if remaining == 0:
                    break
                if counts[source_index] < max_edges:
                    counts[source_index] += 1
                    remaining -= 1
                    placed_extra = True
            if not placed_extra:
                break

        batch = []
        target_offset = 0
        for source_index, source_id in enumerate(source_ids):
            count = counts[source_index]
            for target_id in shuffled_targets[target_offset:target_offset + count]:
                record = {
                    "from": source_id,
                    "to": target_id,
                    **generate_node_properties(edge, source_index, rng),
                }
                batch.append(record)
                if len(batch) >= batch_size:
                    yield batch
                    batch = []
            target_offset += count

    else:
        if target_count == 0:
            return

        if target_count > max_edges * source_count:
            raise GenerationError(
                f"Covering edge '{edge.name}' Shared is infeasible: "
                f"{target_count} targets exceed {max_edges * source_count} capacity "
                f"({source_count} sources * maximum {max_edges}); "
                f"change percentages or cardinality"
            )

        shuffled_sources = list(range(source_count))
        rng.shuffle(shuffled_sources)
        shuffled_targets = list(target_ids)
        rng.shuffle(shuffled_targets)

        counts = [0] * source_count
        assigned_targets = [set() for _ in range(source_count)]
        covered_target_indices = set()
        source_cursor = 0

        for target_index in range(target_count):
            while counts[shuffled_sources[source_cursor]] >= max_edges:
                source_cursor = (source_cursor + 1) % source_count
            source_index = shuffled_sources[source_cursor]
            assigned_targets[source_index].add(target_index)
            covered_target_indices.add(target_index)
            counts[source_index] += 1
            source_cursor = (source_cursor + 1) % source_count

        remaining_pool = [
            target_index for target_index in range(target_count)
            if target_index not in covered_target_indices
        ]
        desired_counts = [rng.randint(min_edges, max_edges) for _ in range(source_count)]
        rng.shuffle(remaining_pool)

        batch = []
        # Shared covering only needs every target assigned once. Extra target edges
        # are added below to satisfy the source cardinality range.
        remaining_cursor = 0
        for source_index in range(source_count):
            target_cursor = rng.randrange(target_count) if target_count else 0
            while counts[source_index] < desired_counts[source_index] \
                    and counts[source_index] < target_count:
                target_index = target_cursor % target_count
                target_cursor += 1
                if target_index not in assigned_targets[source_index]:
                    assigned_targets[source_index].add(target_index)
                    counts[source_index] += 1

        for source_index, source_id in enumerate(source_ids):
            for target_index in assigned_targets[source_index]:
                record = {
                    "from": source_id,
                    "to": shuffled_targets[target_index],
                    **generate_node_properties(edge, source_index, rng),
                }
                batch.append(record)
                if len(batch) >= batch_size:
                    yield batch
                    batch = []

    if batch:
        yield batch


def generate_edges(edge, source_ids, target_ids, rng, sharing_mode="Shared", batch_size=5000):
    if edge.is_covering():
        yield from _generate_covering_edges(
            edge, source_ids, target_ids, rng,
            sharing_mode=sharing_mode,
            batch_size=batch_size,
        )
        return

    card = edge.cardinality
    min_edges = card.min if card else 1
    max_edges = (
        card.max if card and not card.is_unbounded()
        else UNBOUNDED_CAP
    ) if card else 1

    no_self_loop = edge.no_self_loop()
    acyclic = edge.is_acyclic()
    same_type = edge.source.name == edge.target.name

    batch = []

    if sharing_mode == "NotShared":
        pool = list(target_ids)
        pool_size = len(pool)

        for src_idx, src_id in enumerate(source_ids):
            if pool_size <= 0:
                break

            num_edges = rng.randint(min_edges, max_edges) if max_edges >= min_edges else min_edges
            num_edges = min(num_edges, pool_size)

            chosen = []
            for _ in range(num_edges):
                idx = rng.randrange(pool_size)
                candidate = pool[idx]

                if no_self_loop and same_type and candidate == src_id:
                    if pool_size <= 1:
                        continue
                    idx2 = rng.randrange(pool_size)
                    candidate = pool[idx2]
                    idx = idx2
                    if candidate == src_id:
                        continue

                chosen.append(candidate)
                pool_size -= 1
                pool[idx] = pool[pool_size]

            for tgt_id in chosen:
                record = {
                    "from": src_id,
                    "to": tgt_id,
                    **generate_node_properties(edge, src_idx, rng),
                }
                batch.append(record)

                if len(batch) >= batch_size:
                    yield batch
                    batch = []

        if batch:
            yield batch
        return

    m = len(target_ids)

    for src_idx, src_id in enumerate(source_ids):
        num_edges = rng.randint(min_edges, max_edges) if max_edges >= min_edges else min_edges

        if acyclic and same_type:
            available = m - (src_idx + 1)
            if available <= 0:
                continue
            k = min(num_edges, available)
            offset = src_idx + 1
            picks_idx = rng.sample(range(offset, m), k=k)
            chosen = [target_ids[i] for i in picks_idx]
        else:
            k = min(num_edges, m)
            if k <= 0:
                continue
            chosen = rng.sample(target_ids, k=k)

            if no_self_loop and same_type and src_id in chosen:
                chosen = [t for t in chosen if t != src_id]
                if len(chosen) < k and m > k:
                    extra = rng.sample(target_ids, k=1)[0]
                    tries = 0
                    while (extra == src_id or extra in chosen) and tries < 5:
                        extra = rng.sample(target_ids, k=1)[0]
                        tries += 1
                    if extra != src_id and extra not in chosen:
                        chosen.append(extra)

        for tgt_id in chosen:
            record = {
                "from": src_id,
                "to": tgt_id,
                **generate_node_properties(edge, src_idx, rng),
            }
            batch.append(record)

            if len(batch) >= batch_size:
                yield batch
                batch = []

    if batch:
        yield batch


def _sharing_mode_for(model, edge):
    spec = model.spec.sharing_for(edge.name) if model.spec else None
    return spec.mode if spec else "Shared"


def generate_dataset_streaming(model, seed= None, batch_size= 5000):

    rng = random.Random(seed)
    node_ids_by_type: Dict[str, List[str]] = {}

    for node in model.nodes:
        count = model.count_for(node.name)
        ids_accum: List[str] = []

        for batch in generate_nodes(node, count, rng, batch_size):
            ids_accum.extend(r["_id"] for r in batch)
            yield ("node", node.name, batch)

        node_ids_by_type[node.name] = ids_accum

    height_starts = None
    height_lengths = None
    height_roots = None
    height_edge = _height_self_edge(model)

    if model.spec is not None and model.spec.height is not None and height_edge is not None:
        layer_type = height_edge.source.name
        height_starts, height_lengths, height_roots = _plan_height_chains(
            model,
            node_ids_by_type.get(layer_type, []),
            rng,
        )

    for edge in model.edges:
        if height_edge is not None and edge is height_edge:
            layer_ids = node_ids_by_type.get(height_edge.source.name, [])
            for batch in _generate_height_next_edges(
                height_edge,
                layer_ids,
                height_starts,
                height_lengths,
                rng,
                batch_size,
            ):
                yield ("edge", height_edge.name, batch)
            continue

        source_ids = node_ids_by_type.get(edge.source.name, [])
        target_ids = node_ids_by_type.get(edge.target.name, [])

        if (
            height_edge is not None
            and edge.target is not None
            and edge.target.name == height_edge.source.name
            and edge.source is not None
            and edge.source.name != height_edge.source.name
        ):
            target_ids = height_roots

        sharing_mode = _sharing_mode_for(model, edge)

        for batch in generate_edges(
            edge, source_ids, target_ids, rng,
            sharing_mode=sharing_mode, batch_size=batch_size,
        ):
            yield ("edge", edge.name, batch)


def generate_dataset(model, seed = None, batch_size = 5000):
    rng = random.Random(seed)
    nodes_by_type: Dict[str, List[Dict]] = {}
    node_ids_by_type: Dict[str, List[str]] = {}

    for node in model.nodes:
        count = model.count_for(node.name)
        all_records = []
        for batch in generate_nodes(node, count, rng, batch_size):
            all_records.extend(batch)
        nodes_by_type[node.name] = all_records
        node_ids_by_type[node.name] = [r["_id"] for r in all_records]

    height_starts = None
    height_lengths = None
    height_roots = None
    height_edge = _height_self_edge(model)

    if model.spec is not None and model.spec.height is not None and height_edge is not None:
        layer_type = height_edge.source.name
        height_starts, height_lengths, height_roots = _plan_height_chains(
            model,
            node_ids_by_type.get(layer_type, []),
            rng,
        )

    edges_by_type: Dict[str, List[Dict]] = {}
    for edge in model.edges:
        if height_edge is not None and edge is height_edge:
            all_edges = []
            layer_ids = node_ids_by_type.get(height_edge.source.name, [])
            for batch in _generate_height_next_edges(
                height_edge,
                layer_ids,
                height_starts,
                height_lengths,
                rng,
                batch_size,
            ):
                all_edges.extend(batch)
            edges_by_type[edge.name] = all_edges
            continue

        source_ids = node_ids_by_type.get(edge.source.name, [])
        target_ids = node_ids_by_type.get(edge.target.name, [])

        if (
            height_edge is not None
            and edge.target is not None
            and edge.target.name == height_edge.source.name
            and edge.source is not None
            and edge.source.name != height_edge.source.name
        ):
            target_ids = height_roots

        if model.spec is not None and model.spec.height is not None:
            sharing_mode = _sharing_mode_for(model, edge)
            all_edges = []
            for batch in generate_edges(
                edge,
                source_ids,
                target_ids,
                rng,
                sharing_mode=sharing_mode,
                batch_size=batch_size,
            ):
                all_edges.extend(batch)
        else:
            all_edges = []
            sharing_mode = _sharing_mode_for(model, edge)
            for batch in generate_edges(
                edge,
                source_ids,
                target_ids,
                rng,
                sharing_mode=sharing_mode,
                batch_size=batch_size,
            ):
                all_edges.extend(batch)

        edges_by_type[edge.name] = all_edges

    return {"nodes": nodes_by_type, "edges": edges_by_type}

def _height_self_edge(model):
    if model.spec is None or model.spec.height is None:
        return None

    matches = [
        edge for edge in model.edges
        if edge.source is not None
        and edge.target is not None
        and edge.source.name == edge.target.name
    ]
    return matches[0] if len(matches) == 1 else None


def _plan_height_chains(model, layer_ids, rng):
    height = model.spec.height
    starts = []
    lengths = []
    i = 0

    while i < len(layer_ids):
        start = i
        length = min(
            rng.randint(height.effective_min(), height.max),
            len(layer_ids) - i,
        )
        starts.append(start)
        lengths.append(length)
        i += length

    roots = [layer_ids[start] for start in starts]
    return starts, lengths, roots


def _generate_height_next_edges(edge, layer_ids, starts, lengths, rng, batch_size):
    batch = []

    for chain_index, start in enumerate(starts):
        length = lengths[chain_index]
        for j in range(length - 1):
            record = {
                "from": layer_ids[start + j],
                "to": layer_ids[start + j + 1],
                **generate_node_properties(edge, start + j, rng),
            }
            batch.append(record)

            if len(batch) >= batch_size:
                yield batch
                batch = []

    if batch:
        yield batch