"""Sainte-Laguë allocation with the NZ 5% / one-electorate threshold and overhang."""

LISTP = ["NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM", "TTT"]


def sainte_lague(votes, seats):
    """votes: dict party -> share (qualifying parties only). Returns dict party -> seats."""
    tot = sum(votes.values())
    s = {p: max(0, int(seats * v / tot) - 1) for p, v in votes.items()}
    n = sum(s.values())
    while n < seats:
        best = max(votes, key=lambda p: votes[p] / (2 * s[p] + 1))
        s[best] += 1
        n += 1
    return s


def allocate(V, elec, n_ind=0, size=120):
    """V: party vote shares (percent); elec: dict party -> electorates won; n_ind: independents elected.
    A party qualifies with 5% or one electorate; it keeps electorates above its entitlement as overhang.
    Returns (seats, house_size, entitlements)."""
    qual = {p: V[p] for p in LISTP if V.get(p, 0) >= 5.0 or elec.get(p, 0) >= 1}
    ent = sainte_lague(qual, size - n_ind)
    seats = {p: 0 for p in LISTP}
    for p in qual:
        seats[p] = max(ent[p], elec.get(p, 0))
    house = sum(seats.values()) + n_ind
    return seats, house, ent
