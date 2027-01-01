"""Cited catalogue recommendations for projects and complementary production skills."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from ..contracts import ContractError, EvidenceRef
from ..studios import Role
from .contracts import VOCABULARY, Key, Kind, Relation
from .search import EvidencePath, Query, _dedupe_evidence, _experience, _feature_labels, _labels, project_current


@dataclass(frozen=True, slots=True)
class RelatedProject:
    key: Key
    label: str
    techniques: tuple[Key, ...]
    evidence: tuple[EvidenceRef, ...]


def related_projects(catalog, anchor: Key, access, *, as_of: date, creative=None, limit: int = 10):
    """Match admitted projects along shared, verified technique paths."""
    if not isinstance(anchor, Key) or anchor.kind is not Kind.PROJECT or type(limit) is not int or not 1 <= limit <= 20:
        raise ContractError("invalid related project query")

    def rank(view):
        if anchor not in view.nodes:
            return ()
        projects = defaultdict(list)
        for link in view.links:
            if link.relation == Relation.PART_OF_PROJECT:
                projects[link.source].append(link)
        matches = defaultdict(dict)
        for link in view.links:
            if link.relation != Relation.DEMONSTRATES or link.target.kind is not Kind.TECHNIQUE:
                continue
            if link.source.kind is Kind.PROJECT:
                matches[link.source][link.target] = (link,)
            for part in projects.get(link.source, ()):
                matches[part.target].setdefault(link.target, (part, link))
        original = matches.get(anchor, {})
        hits = []
        for project, techniques in matches.items():
            shared = tuple(sorted(original.keys() & techniques.keys()))
            if project == anchor or not shared:
                continue
            links = tuple(link for technique in shared for path in (original[technique], techniques[technique])
                          for link in path)
            refs = _dedupe_evidence(ref for link in links for ref in
                                    (link.evidence, view.nodes[link.source].proof.evidence,
                                     view.nodes[link.target].proof.evidence))
            hits.append(RelatedProject(project, view.nodes[project].label, shared, refs))
        return tuple(sorted(hits, key=lambda hit: (-len(hit.techniques), hit.key))[:limit])

    return project_current(catalog, access, as_of, creative, rank, tuple)


@dataclass(frozen=True, slots=True)
class Skill:
    role: Role
    feature: Key

    def __post_init__(self):
        if (not isinstance(self.role, Role) or self.role is Role.PRODUCTION_STUDIO
                or not isinstance(self.feature, Key) or self.feature.kind not in VOCABULARY):
            raise ContractError("team skills require one practitioner role and a technology or technique")


@dataclass(frozen=True, slots=True)
class TeamMember:
    person: Key
    skill: Skill
    path: EvidencePath


@dataclass(frozen=True, slots=True)
class CreativeTeam:
    members: tuple[TeamMember, ...]
    shared_production: Key | None


def _assign(choices):
    owners = {}
    selected = {}

    def add(skill, seen):
        for person, path in choices[skill].items():
            if person in seen:
                continue
            seen.add(person)
            owner = owners.get(person)
            if owner is None or add(owner, seen):
                owners[person] = skill
                selected[skill] = TeamMember(person, skill, path)
                return True
        return False

    order = sorted(choices, key=lambda skill: (len(choices[skill]), skill.role, skill.feature))
    if not all(add(skill, set()) for skill in order):
        return ()
    return tuple(selected[skill] for skill in choices)


def find_creative_teams(
    catalog, skills: tuple[Skill, ...], access, *, as_of: date, creative,
    same_production: bool = True, since: date | None = None, limit: int = 10,
):
    """Find distinct canonical people for complementary roles with cited technical evidence."""
    if (not isinstance(skills, tuple) or not 2 <= len(skills) <= 6 or
            any(not isinstance(skill, Skill) for skill in skills) or len(set(skills)) != len(skills)
            or type(same_production) is not bool or (since is not None and type(since) is not date)
            or type(limit) is not int or not 1 <= limit <= 20):
        raise ContractError("invalid complementary team request")

    def rank(view):
        choices = defaultdict(lambda: {skill: {} for skill in skills})
        labels = _labels(view)
        for skill in skills:
            query = Query(skill.feature.id, feature=skill.feature, role=skill.role, since=since)
            features = _feature_labels(labels, query)
            results = _experience(view, query, features, as_of)
            for person, paths in sorted(results.items()):
                for path in paths:
                    production = path.links[0].target if same_production else None
                    choices[production][skill].setdefault(person, path)
        teams = []
        for production in sorted(choices):
            team = _assign(choices[production])
            if team:
                teams.append(CreativeTeam(team, production))
                if len(teams) == limit:
                    break
        return tuple(teams)

    return project_current(catalog, access, as_of, creative, rank, tuple)
