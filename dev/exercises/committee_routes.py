"""Offline design exercise. No service, project, real chats or native clients are used.

Run with python -m dev.exercises.committee_routes. The graph and the transition
checks are examples for the future service contract, not tests of live delivery.
"""

from dataclasses import dataclass, replace
from itertools import combinations, permutations, product

CHAIR = "chair"
VACANT = ""
GROUPS = ("codex", "antigravity")


@dataclass(frozen=True)
class Member:
    uid: str
    group: str
    number: int
    alias: str
    binding: int = 1
    control: int = 1
    active: bool = True


@dataclass(frozen=True)
class Office:
    uid: str
    revision: int = 1


@dataclass(frozen=True)
class Envelope:
    line: str
    author: str
    to: tuple[str, ...]
    identities: tuple[tuple[str, int, int], ...]
    offices: tuple[tuple[str, Office], ...]
    signatures: tuple[tuple[str, str], ...]


class Committee:
    def __init__(self, line: str, roster: list[Member], heads: tuple[str, str]):
        self.line = line
        self.people = {m.uid: m for m in roster}
        assert len(self.people) == len(roster) and not {CHAIR, VACANT}.intersection(self.people)
        assert len({(m.group, m.number) for m in roster}) == len(roster)
        self.offices = {g: Office(uid) for g, uid in zip(GROUPS, heads, strict=True)}
        assert all(o.uid == VACANT or self.people[o.uid].group == g for g, o in self.offices.items())

    def appoint(self, group: str, uid: str, expected: Office) -> bool:
        candidate = self.people.get(uid)
        if self.offices.get(group) != expected or not candidate or not candidate.active:
            return False
        if candidate.group != group or expected.uid == uid:
            return False
        self.offices[group] = Office(uid, expected.revision + 1)
        return True

    def linked(self, source: str, recipient: str) -> bool:
        if source == recipient:
            return False
        for uid in (source, recipient):
            if uid != CHAIR and (uid not in self.people or not self.people[uid].active):
                return False
        if CHAIR in (source, recipient):
            return True
        a, b = self.people[source], self.people[recipient]
        return a.group == b.group or (
            self.offices[a.group].uid == source and self.offices[b.group].uid == recipient
        )

    def plan(self, author: str, kind: str, value: str = "") -> Envelope | None:
        # The caller has already verified the author. There is no free-text alias lookup.
        roles: set[str] = set()
        if kind == "heads" and author == CHAIR and not value:
            roles.update(GROUPS)
            targets = tuple(self.offices[g].uid for g in GROUPS)
        elif kind == "head" and value in self.offices:
            roles.add(value)
            targets = (self.offices[value].uid,)
        elif kind == "member" and value in self.people:
            targets = (value,)
        elif kind == "chair" and not value:
            targets = (CHAIR,)
        else:
            return None
        if not all(self.linked(author, uid) for uid in targets):
            return None
        participants = [self.people[u] for u in (author, *targets) if u != CHAIR]
        if author != CHAIR and len({p.group for p in participants}) > 1:
            roles.update(GROUPS)
        return Envelope(
            self.line,
            author,
            targets,
            tuple((p.uid, p.binding, p.control) for p in participants),
            tuple((g, self.offices[g]) for g in GROUPS if g in roles),
            tuple((p.uid, p.alias) for p in participants),
        )

    def still_valid(self, item: Envelope) -> bool:
        if item.line != self.line or not all(self.linked(item.author, uid) for uid in item.to):
            return False
        for uid, binding, control in item.identities:
            p = self.people[uid]
            if (p.binding, p.control) != (binding, control):
                return False
        return all(self.offices[g] == office for g, office in item.offices)


def roster():
    return [
        Member(uid, group, n, name)
        for group, seats in (
            ("codex", (("m7", "实验"), ("m2", "统筹"), ("m9", "数据"))),
            ("antigravity", (("m4", "复核"), ("m1", "文献"), ("m8", "验证"))),
        )
        for n, (uid, name) in enumerate(seats, start=1)
    ]


def matrix():
    members = roster()
    groups = [[p.uid for p in members if p.group == g] for g in GROUPS]
    pairs = list(permutations([m.uid for m in members], 2))
    internal = {frozenset(pair) for group in groups for pair in combinations(group, 2)}
    checks = allowed = 0
    for heads in product(*groups):
        edges = internal | {frozenset(heads)}
        for flags in product((True, False), repeat=len(members)):
            seats = [replace(m, active=flag) for m, flag in zip(members, flags, strict=True)]
            line = Committee("alpha", seats, heads)
            active = {m.uid for m in seats if m.active}
            actual = set()
            for a, b in pairs:
                expected = {a, b} <= active and frozenset((a, b)) in edges
                route = line.plan(a, "member", b)
                assert (route is not None) == expected, (heads, active, a, b)
                if route:
                    assert line.still_valid(route) and route.to == (b,)
                    actual.add((a, b))
                    allowed += 1
                checks += 1
            if all(flags):
                assert len(actual) == 14 and set(permutations(heads)) <= actual
            for seat in seats:
                person = line.plan(CHAIR, "member", seat.uid)
                assert (person is not None) == seat.active
                assert (line.plan(seat.uid, "chair") is not None) == seat.active
                assert not line.plan(seat.uid, "member", seat.uid)
                assert not line.plan(seat.uid, "heads")
            both = line.plan(CHAIR, "heads")
            assert (both is not None) == (set(heads) <= active)
            if both:
                assert both.to == heads
    assert (checks, allowed) == (17280, 2016)
    return checks, allowed


def start_and_vacancy():
    c1, c2, _, a1, a2, _ = roster()
    one_each = Committee("alpha", [c1, a1], (c1.uid, a1.uid))
    assert one_each.plan(c1.uid, "head", a1.group).to == (a1.uid,)
    assert one_each.plan(a1.uid, "head", c1.group).to == (c1.uid,)
    one_side = Committee("beta", [c1, c2], (c1.uid, VACANT))
    assert one_side.plan(c1.uid, "member", c2.uid)
    assert not one_side.plan(CHAIR, "heads")
    assert not one_side.plan(c1.uid, "head", a1.group)
    missing = Committee("gamma", [c1, c2, a1, a2], (VACANT, a1.uid))
    assert missing.plan(CHAIR, "member", c2.uid)
    assert missing.plan(c2.uid, "member", c1.uid)
    assert not missing.plan(a1.uid, "member", c2.uid)
    assert not missing.plan(CHAIR, "heads")
    assert missing.appoint(c2.group, c2.uid, Office(VACANT))
    assert missing.plan(CHAIR, "heads").to == (c2.uid, a1.uid)
    assert missing.plan(a1.uid, "member", c2.uid)
    assert not missing.plan(a2.uid, "member", c2.uid)


def transitions():
    codex, antigravity = GROUPS
    team = Committee("alpha", roster(), ("m2", "m4"))
    other = Committee("beta", roster(), ("m2", "m4"))
    personal = team.plan(CHAIR, "member", "m2")
    role = team.plan(CHAIR, "head", codex)
    both = team.plan(CHAIR, "heads")
    intra = team.plan("m2", "member", "m7")
    cross = team.plan("m2", "member", "m4")
    reverse = team.plan("m4", "head", codex)
    assert all((personal, role, both, intra, cross, reverse))
    assert not other.still_valid(cross)
    assert not team.plan("m9", "head", antigravity)
    assert not team.plan("m9", "all")
    assert not team.plan(CHAIR, "member", "统筹")
    team.people["m2"] = replace(team.people["m2"], alias="建模")
    assert personal.signatures == (("m2", "统筹"),) and team.still_valid(personal)
    assert team.still_valid(cross)
    first = team.offices[codex]
    assert not team.appoint(codex, "m4", first)
    assert team.appoint(codex, "m7", first)
    assert not team.appoint(codex, "m9", first)
    assert team.plan(CHAIR, "head", codex).to == ("m7",)
    assert team.plan(CHAIR, "member", "m2").to == ("m2",)
    assert not any(team.still_valid(e) for e in (role, both, cross, reverse))
    assert team.still_valid(personal) and team.still_valid(intra)
    assert team.appoint(codex, "m2", team.offices[codex])
    assert not any(team.still_valid(e) for e in (role, both, cross, reverse))
    assert team.plan("m2", "head", antigravity).to == cross.to
    team.people["m7"] = replace(team.people["m7"], active=False, control=2)
    assert not team.still_valid(intra)
    assert not team.appoint(codex, "m7", team.offices[codex])
    team.people["m7"] = replace(team.people["m7"], active=True, control=3)
    assert not team.still_valid(intra)
    assert team.still_valid(personal)
    team.people["m2"] = replace(team.people["m2"], binding=2)
    assert not team.still_valid(personal)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O so assertions are enabled.")
    checked, accepted = matrix()
    start_and_vacancy()
    transitions()
    print(f"3+3 routes: {checked} checked, {accepted} allowed, {checked - accepted} blocked")
    print("1+1, vacancy, aliases, appointment revisions, binding, control and line isolation: OK")
