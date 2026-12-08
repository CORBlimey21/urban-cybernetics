# Identifying the Paper I reference

Use the version-specific v2.0.0 software and supporting-evidence records for replication. Record the Git release commit and tag, the two version-specific DOIs, and the archive SHA-256 values. The release page supplies the commit and links to the deposits once assigned. For research that precedes deposit assignment, identify the software with its exact Git commit when available. Concept DOIs link version families. The v1.0.0 software and evidence records identify earlier releases.

| Record | Identifies |
| --- | --- |
| v2.0.0 software | Source tree, locked Rust crates, Python version constraints, workbench lockfile, tests and reproduction scripts |
| Paper I supporting evidence | Experimental configurations, verification and reconstruction evidence, numerical summaries and authorised ABMMeso benchmark inputs |
| Cork GraphML | The unchanged ODbL 1.0 driving-network dataset at [10.5281/zenodo.22981344](https://doi.org/10.5281/zenodo.22981344) |

Use the file inventories and SHA-256 values accompanying the archives. The [reproduction guide](REPRODUCTION_V2.md) identifies external data, dependencies and the pinned ABMMeso source. Record the Rust executable hash, physical profile, sending policy, timestep, demand and sampling configuration, input digests, and output event digest with a reproduced result. A rebuild can have a different executable checksum. Establish scientific equivalence using the declared input and event, state and physical-accounting checks.

Future simulator changes should use separate software versions, experiment configurations and result paths. The v2.0.0 tag, deposits and Paper I evidence should be immutable. Maintain the Paper I checks on archived inputs alongside future validation. Give changed physical semantics explicit profile identifiers and compare outputs against the frozen baseline before asserting compatibility. Cite the version actually used.
