# Local repository source broker

The operator selects a reviewed, sanitized UTF-8 export of a pinned Git commit
and supplies the approved paths and their byte checksums. `SourceSnapshot.capture`
opens only those files beneath the export using directory file descriptors.
Absolute paths, traversal, symbolic links, hardlinks, special files, and protected
metadata paths are rejected. The broker verifies each expected digest and holds
its own immutable byte snapshot. The operator verifies and records the upstream
commit when producing the export. Working-tree changes after capture cannot
change the broker's evidence.

Create `RepositoryBroker` with an explicit set of permitted tools and permitted
edit paths. An empty set grants zero operations. The [v1 tool request schema](tool-request.v1.schema.json)
defines the bounded request shapes. The Python parser also checks canonical paths,
line and byte limits, and edit uniqueness. Only the trusted host supplies the
capability and file allowlists.

| Tool | Approved behavior |
| --- | --- |
| List sources | Show paths and checksums from the snapshot |
| Read source | Return a bounded line range with commit and file checksums |
| Search sources | Return bounded literal matches with locations and checksums |
| Propose patch | Produce a normalized unified diff for existing, owner-approved paths |

A proposal supplies the expected current byte digest for every changed path.
The [v1 patch proposal](patch-proposal.v1.schema.json) identifies the source commit,
snapshot digest, changed paths, patch digest and a proposal ID bound to both the
snapshot and diff. Test code and protected inputs remain outside the editable
set. Keep inspection excerpts and proposals in the approved evidence scope.

Source comments and test data are untrusted strings. The broker has no shell,
network, publication or product write capability. An evidence excerpt cannot
change the caller's authority. An owner reviews exported proposals before any
external application. [Sandbox issue](https://github.com/VJsTV/model/issues/9)

Run `PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_sandbox_tools.py -v`
for the synthetic snapshot, denied paths, denied commands and proposal replay.
