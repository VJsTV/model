# Licensed digital catalogue and object verification

A release groups versioned files under a pack, slug, currency, server-set
minor-unit price and license revision. Each asset has a canonical creator and
edition reference, a reviewed public metadata proof, and a technical profile.
Loops, textures, shaders, projects and other approved audiovisual assets use
the same release contract. Software compatibility has an inclusive minimum
and exclusive upper version. Unknown alpha and seamless flags remain null.
The marketplace source inventory identified a separate loop-pack collection
and checkout API. The public website compare showed a change to the webhook
since the issue's source pin. No route behavior or payment configuration is
assumed from that source. [Product inventory](../evidence/product/inventory.md) · [Website revision comparison](https://github.com/VJsTV/website/compare/4c35d1ebb9d99fb776a5f238536c5a33202029f2...33adaf75d7a64bd35b088840c5765b4d07af1e24)

## Permission and fulfillment boundaries

- Preview eligibility requires an active pack and asset, current reviewed
  public metadata and the existing layered `RightsEngine` clearing the
  preview rendition for the territory. Preview and master are distinct
  object handles, rendition IDs and content digests.
- The server-side licence issuer and route are fixed. Download requires a
  separate download grant and an entitlement read bound to the authenticated
  buyer and order. The existing commerce simulator's `read_entitlement`
  interface supplies the entitlement. The reader confirms current payment,
  refund and license status. The catalogue compares the exact product and
  license. Product IDs pin the pack version, immutable contents and price.
- The isolated object adapter verifies the manifest's byte count and hash,
  and checks current rights and entitlement again after reading. A missing,
  corrupt or oversized object is denied. Output is a symbolic receipt carrying
  an expiry and no storage handle or URL. Preview grants convey no master
  access. Packaging, extracting, executing or serving real files is outside
  the simulator.
- Canonical IDs, private storage and entitlement status come from their
  owning interfaces. Authentication and the territory decision come from
  the trusted caller. The catalogue integrates synthetically while the
  product and commercial environments remain isolated.

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_digital_assets.py -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

[Asset schema](../../src/vjstv/schemas/v1/digital-asset.schema.json) · [Verification schema](../../src/vjstv/schemas/v1/digital-asset-verification.schema.json) · [Synthetic release](../../tests/fixtures/discovery/asset-release.v1.json) · [Issue #39](https://github.com/VJsTV/model/issues/39)
