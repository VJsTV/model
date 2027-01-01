# Sponsored inventory and offline reservations

Use one owner-controlled SQLite ledger for the physical channel and site pools.
A catalogue fixes each labelled placement to its channel or platform surface,
territory, edition, schedule or site revision and timezone-aware window. Channel
inventory covers sponsored blocks, opening and closing slates, premieres and
festival coverage. Platform inventory covers paid project cards and event and
studio promotions. This ledger supplies paid placement data only. Organic
retrieval and ranking are independent.

A pool limits unit count, broadcast ad seconds and placement separation.
Exclusivity covers the same time bucket for competing brands, including earlier
and later positions within the bucket. Editorial blackout windows supersede
sponsorship. Unit counts are placement capacity. Channel durations are seconds.
A date, quantity or format says nothing about audience size.

The owner may exclude sponsor categories per pool window. A catalogue change
that newly excludes a held sponsor displaces the complete bundle for human
review and frees its capacity. Other categories retain their normal checks.

The service serializes cross-client writes to the same physical capacity.
A bundle holds every requested placement or consumes none. An identical
authorized hold retry returns the saved reservation state. Held capacity expires
at its earliest approved deadline. A separate reviewer and current clearance
are required to approve a hold before its first placement. Quoted packages
must revalidate their proposal on hold and approval. A cancellation or emergency
displacement preserves the audit record and flags the whole bundle for review.
Operators select an alternative through a new review. The ledger performs no
rescheduling or creative substitution.

An approved placement remains a plan. The optional delivery transition needs
independent verified evidence for every exact claim, including the creative
digest and outlet schedule revision. A scheduler acknowledgement is not
delivery evidence. The verified-observation contract is for the delivery owner
under #66. This module does not operate a channel or site.

Use owner-only storage outside Git. The host supplies authenticated readers,
the current evidence admission checks, a clearance probe for the exact
campaign and placement, and an independent reviewer verifier. Slot revisions
advance on every material change and after reinstatement. Keep one authoritative
writer ledger for each shared physical network across all customer tenants.

[Issue #64](https://github.com/VJsTV/model/issues/64) · [Inventory wire schema](../../src/vjstv/schemas/v1/sponsor-inventory.schema.json)

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_sponsor_inventory.py -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```
