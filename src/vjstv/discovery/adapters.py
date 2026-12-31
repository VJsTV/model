"""Public projections from the optional catalogue graph and timed retrieval stacks."""

from collections import defaultdict, deque
from dataclasses import replace

from .search import Relation, SemanticMatch


_STRUCTURE = {"asset_of", "media_edition_of", "recording_of", "performance_of", "part_of_project"}
_LINK_TYPE = {"project": "project", "person": "artist", "studio": "artist",
              "collective": "artist", "team": "artist", "technique": "technique"}


def related_graph(catalog, access, *, as_of, creative=None):
    """Project evidence-bearing paths through the graph's public access policy."""

    def project(assets):
        view = catalog.read(replace(access, public=True), as_of=as_of(),
                            creative=creative() if creative is not None else None)
        nodes = {(key.kind.value, key.id): key for key in view.nodes}
        edges = defaultdict(list)
        for edge in view.links:
            # Follow production lineage in its declared direction only.
            if edge.relation in _STRUCTURE | {"demonstrates"}:
                edges[edge.source].append((edge.target, edge))
            if edge.relation == "credited_on":
                edges[edge.target].append((edge.source, edge))
        for asset in assets:
            key = nodes.get(("asset", asset.asset_id)) or nodes.get(("media_edition", asset.edition_id))
            if key is None:
                continue
            frontier = deque([(key, (view.nodes[key].proof.evidence,), 0)])
            seen = {key}
            while frontier and len(seen) <= 128:
                current, refs, hops = frontier.popleft()
                for target, edge in edges[current]:
                    if target in seen or target not in view.nodes:
                        continue
                    seen.add(target)
                    node = view.nodes[target]
                    evidence = (*refs, edge.evidence, node.proof.evidence)
                    relation = _LINK_TYPE.get(target.kind.value)
                    if relation:
                        yield Relation(asset.asset_id, asset.revision, relation, target.id, node.label,
                                       tuple(dict.fromkeys(evidence)))
                    if hops < 4 and edge.relation in _STRUCTURE:
                        frontier.append((target, evidence, hops + 1))
                    if len(seen) >= 128:
                        break

    return project


def timed_retrieval(index, read_clips, authority, build_query):
    """Use actual clip ranking and evidence only inside eligible asset preview renditions."""

    def rank(query, assets):
        from ..retrieval import search

        by_preview = defaultdict(list)
        for asset in assets:
            if asset.preview is not None:
                key = asset.edition_id, asset.preview.rendition_id, asset.preview.revision, asset.preview.digest
                by_preview[key].append(asset)
        clips = tuple(
            clip for clip in read_clips()
            if (*clip.source.rights.scope.rendition, clip.source.asset_sha256) in by_preview
        )
        if not clips:
            return
        sources = {clip.source for clip in clips}
        original = authority.media.binding_allowed
        media = replace(
            authority.media,
            binding_allowed=lambda source, digest: source in sources and original(source, digest) is True,
        )
        result = search(index, clips, build_query(query), replace(authority, media=media, public=True))
        by_id = {clip.id: clip for clip in clips}
        for hit in result.hits:
            cues = tuple(reason for reason in hit.reasons if reason.model_sha256 is not None)
            if not cues or hit.score <= 0:
                continue
            evidence = tuple(dict.fromkeys(ref for reason in cues for ref in reason.evidence))
            if not 1 <= len(evidence) <= 16:
                continue
            source = by_id[hit.clip_id].source
            for asset in by_preview[(*source.rights.scope.rendition, source.asset_sha256)]:
                yield SemanticMatch(asset.asset_id, asset.revision, hit.score, evidence, hit.clip_id,
                                    (hit.segment.start_ms, hit.segment.end_ms))

    return rank
