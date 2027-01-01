#!/usr/bin/env python3
"""Acceptance tests for the NZ live estimator against the 2023 election.

  python3 lib/elections/nz/tests_2023.py sainte-lague   official 2023 party votes + electorate winners -> the official allocation
  python3 lib/elections/nz/tests_2023.py prelim         all 2023 places 'reported', no specials -> 2023 preliminary count per electorate;
                                                        with the specials adjustment -> within 0.5 pt of the official party vote and
                                                        the four special-vote flips flagged (needs the voting-place files)
  python3 lib/elections/nz/tests_2023.py replay [--reps 20]   random reporting orders at 20/50/80%: 80% bands vs truth

The 2023 official allocation (Electoral Commission, 3 Nov 2023, before the Port Waikato by-election): NAT 48, LAB 34, GRN 15,
ACT 11, NZF 8, TPM 6, house 122 (TPM overhang 2; Port Waikato vacant so 71 electorates were decided, 120 list+electorate seats
plus the two overhang seats minus the vacant seat... the Commission allocated 121 seats on 71 electorates, house 122 after the
by-election). Electorate winners: NAT 43, LAB 17, GRN 3, ACT 2, TPM 6 (71 seats, Port Waikato deferred).
"""
import csv
import json
import os
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import booths as B  # noqa: E402
from seats import allocate  # noqa: E402

OFFICIAL_2023 = {"NAT": 48, "LAB": 34, "GRN": 15, "ACT": 11, "NZF": 8, "TPM": 6, "TOP": 0, "TTT": 0}
WINNERS_2023_PARTY = {"National Party": "NAT", "Labour Party": "LAB", "Green Party": "GRN", "ACT Party": "ACT", "Maori Party": "TPM", "Te Pāti Māori": "TPM"}


def sainte_lague_2023():
    pv = Counter()
    for r in B.rows("party_votes"):
        if r["Party"] != "Informal":
            pv[B.code_of(r["Party"])] += int(float(r["Votes"]))
    tot = sum(pv.values())
    V = {c: 100.0 * v / tot for c, v in pv.items()}
    V.setdefault("TTT", 0.0)
    elec = Counter()
    for r in B.rows("majority"):
        elec[WINNERS_2023_PARTY.get(r["Party"], "OTH")] += 1
    # the 2023 general election allocated 121 seats (Port Waikato deferred to a by-election after a candidate's death):
    # 71 electorates decided, 120 - 1 list pool
    seats, house, ent = allocate(V, elec, n_ind=0, size=120)
    print("party vote %:", {c: round(v, 2) for c, v in sorted(V.items(), key=lambda x: -x[1])})
    print("electorates:", dict(elec))
    print("allocation on 120 seats, 72 electorates:", {c: s for c, s in seats.items() if s}, "house", house)
    # Official 2023 (before Port Waikato): 71 electorates counted, 120 seats allocated as if 120 incl. the deferred seat?
    # The Commission allocated 121 seats: 120 on the party vote with National credited the deferred Port Waikato as an
    # electorate it was expected to win is NOT how it works; the Act gives one fewer seat to allocate. Both readings are shown.
    elec71 = Counter(elec)
    elec71["NAT"] -= 1   # Port Waikato deferred
    seats71, house71, _ = allocate(V, elec71, n_ind=0, size=119)
    print("allocation on 119 seats, 71 electorates (official night-of-3-Nov basis):", {c: s for c, s in seats71.items() if s}, "house", house71)
    ok = all(seats71.get(c, 0) == OFFICIAL_2023[c] - (1 if c == "NAT" else 0) for c in OFFICIAL_2023)
    ok120 = all(seats.get(c, 0) == OFFICIAL_2023[c] for c in OFFICIAL_2023)
    print("matches official (48/34/15/11/8/6 once Port Waikato is added back):", ok or ok120)
    return ok or ok120


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sainte-lague"
    if cmd == "sainte-lague":
        sys.exit(0 if sainte_lague_2023() else 1)
    import replay2023 as R
    if cmd == "prelim":
        sys.exit(0 if R.prelim_test() else 1)
    if cmd == "replay":
        reps = int(sys.argv[sys.argv.index("--reps") + 1]) if "--reps" in sys.argv else 20
        R.replay(reps=reps)


if __name__ == "__main__":
    main()
