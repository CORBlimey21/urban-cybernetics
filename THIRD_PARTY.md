# Third-party code and data findings

Project-authored Urban Cybernetics software is licensed under Mozilla Public
License 2.0 (`MPL-2.0`). That licence applies only to material the project can
license; it does not relicense the separately identified data or external
material below.

## Published data and evidence records

- Cork GraphML: [10.5281/zenodo.22981344](https://doi.org/10.5281/zenodo.22981344),
  ODbL-1.0, © OpenStreetMap contributors. The exact filename, install path and
  checksum are in [the provenance record](docs/paper1/CORK_GRAPHML_PROVENANCE.md).
- Paper 1 evidence, archive version 1.0.0:
  [10.5281/zenodo.23000309](https://doi.org/10.5281/zenodo.23000309).
  Project-generated evidence is CC BY 4.0 unless otherwise stated. The three
  compiler packages listed in [the archive manifest](docs/paper1/EVIDENCE_ARCHIVE_MANIFEST.md)
  retain embedded OpenStreetMap-derived database portions under ODbL 1.0,
  © OpenStreetMap contributors; CC BY does not override those rights.

Both supporting records were published on 2026-10-02. Third-party source material
not licensed for redistribution is excluded from the evidence bundle. Raw TNTP
benchmark files and digitised de Souza reference CSVs are also omitted from
the v1.0.0 software release.

## Data requiring separate treatment

- The compact Boreenmanna and Maryville OSM XML fixtures identify OpenStreetMap
  and contributors and declare ODbL 1.0 in their file headers. The external Cork
  GraphML is an OSMnx extraction of OpenStreetMap and should be treated as an
  ODbL database. Distribution requires OpenStreetMap attribution, an ODbL notice,
  retention of notices, and share-alike treatment for the database. Keep these
  data outside any blanket statement that everything is MPL-2.0.
- The Sioux Falls and Anaheim TNTP files trace to Transportation
  Networks for Research/Bar-Gera. That repository says the donated datasets are
  for academic research only and requires source acknowledgement, but does not
  provide a standard open-data licence. The five raw `.tntp` files are therefore
  removed from the release tree. The [Anaheim](data/benchmarks/anaheim/README.md)
  and [Sioux Falls](data/benchmarks/sioux_falls/README.md) READMEs provide exact
  filenames, historical checksums, upstream acquisition and attribution.
- Twelve digitised de Souza figure CSVs derive from published reference figures
  (DOI [10.1016/j.simpat.2025.103088](https://doi.org/10.1016/j.simpat.2025.103088)).
  No express redistribution right is recorded. They are removed from the
  release tree; ten remain named and hashed in the immutable historical
  `data/validation/loading_kernel_freeze_manifest_v1.json`. Comparison runners
  require these inputs separately and stop clearly if they are absent. Retained
  UC-generated comparison summaries may contain extracted comparison values;
  review their redistribution scope separately before publication.
- The external de Souza PDF is not in the release tree. Continue linking to the
  DOI or lawful preprint; do not add a publisher PDF without confirmed rights.

## Code and generated assets

No vendored third-party Python or JavaScript source tree was found. Python and
npm packages are installed dependencies with their own licences; the lockfile is
metadata, not a vendored `node_modules` tree. Generated replay/evidence JSON is
project output, though records derived from third-party data retain the source
data's attribution and licence obligations.

## Scope of the software licence

MPL-2.0 applies to the project-authored source code. It does not alter the
licences, attribution requirements, or redistribution status of material listed
above.

The project-authored software, including the checksum-controlled source listed
in `data/validation/loading_kernel_freeze_manifest_v1.json`, is subject to the
terms of the Mozilla Public License, v. 2.0. A copy is provided in [LICENSE](LICENSE).
Those 25 frozen source files retain their exact bytes instead of receiving
inline SPDX comments. Other project-authored release source carries
`SPDX-License-Identifier: MPL-2.0`. No Exhibit B designation is applied.

The separate historical pipelines `legacy/`, `scripts/02_build_od_matrix.py`
and `scripts/05_calibrate_validate.py` are excluded from this public repository.
No licensing grant for those excluded materials is asserted here. Manuscripts, papers,
datasets, frozen evidence and generated outputs receive no MPL grant through
this software-licensing pass.

The TNTP and digitised-reference rights are data-distribution issues
independent of the software licence. ODbL share-alike applies to the OSM-derived
database/fixtures, not automatically to independent simulator code collected
beside them. Use explicit path-level notices and a third-party/data section in
the release record rather than representing the entire archive as governed only
by MPL-2.0.

## Version 2.0.0 external inputs

- ABMMeso's original public implementation is acquired separately at commit `80ac0fa290a45ba024829b2f47283cad98c55157`. Its root licence is GNU AGPL version 3. Preserve upstream copyright and licence notices and follow the AGPL source and modified-network-use terms if redistributing or deploying an adapted implementation. Urban Cybernetics does not vendor that code. Felipe de Souza supplied and authorised redistribution of the discrete reference series and benchmark inputs. The supporting-evidence export credits him and carries a separate rights notice. Literature-digitised curves are separate. [Pinned sample directory](https://github.com/felasouza/abmmeso/tree/80ac0fa290a45ba024829b2f47283cad98c55157/samples/simpatpaper) · [Upstream licence](https://github.com/felasouza/abmmeso/blob/80ac0fa290a45ba024829b2f47283cad98c55157/LICENSE) · [Article](https://doi.org/10.1016/j.simpat.2025.103088)
- FHWA NGSIM I-80 is acquired from the U.S. DOT ITS DataHub. The catalogue marks the trajectory dataset as public and the site documentation directs users to obtain it from the official distributor. The release provides query identities and hashes. Raw trajectories, supporting documents and vehicle-level derived material are external. Credit FHWA and NGSIM. [Data record](https://doi.org/10.21949/1504477) · [FHWA programme](https://ops-dr.fhwa.dot.gov/trafficanalysistools/ngsim.htm)
- Caltrans PeMS measurements, the May 2019 I-210 research export, station data and historical infrastructure documents are acquired separately. The current download page describes access and formats. It does not establish a redistribution grant for the exact research export. Cite Caltrans PeMS and the underlying study for geometry and station decisions. [PeMS](https://pems.dot.ca.gov/) · [I-210 study report](https://connected-corridors.berkeley.edu/sites/default/files/ams_phase_1_report_-_version_2.pdf)
- I-24 MOTION usage terms permit sharing derived products subject to attribution and the data use terms, including the prohibition on re-identification. Raw tutorial data stays external. WaveX is separately licensed CC BY 4.0, with copyright held by the I-24 MOTION team. Neither dataset is bundled. [MOTION use agreement](https://github.com/I24-MOTION/data_tutorial#use-agreement) · [WaveX record](https://doi.org/10.5281/zenodo.17122740)
- The existing OSM fixtures retain their notices and ODbL terms. Use the existing Cork GraphML DOI and checksum for the frozen network. OSMnx's MIT software terms are separate. [OpenStreetMap copyright](https://www.openstreetmap.org/copyright) · [OSMnx licence](https://osmnx.readthedocs.io/en/stable/)
- Python and npm dependencies retain upstream licences. The release includes dependency specifications and the npm lock, with no installed dependency trees. The corrected Rust crate and occupancy crate have no Cargo dependencies outside the Rust standard toolchain. Build artefacts and platform runtime libraries are acquired or built separately.

### ABMMeso and output rights

UC publishes its comparison adapter as MPL-2.0 source. The optional workflow uses an independently acquired AGPL v3 checkout. Its Python imports, subclass and calls run in the same process. Separate acquisition limits which files this release conveys. It does not settle whether a conveyed or hosted integration is a combined work. Keep the independent UC release and the upstream checkout separate. Before conveying a combined implementation or offering a modified ABMMeso over a network, assess AGPL v3 §§ 4–6 and 13, including Corresponding Source and notices. MPL 2.0 § 3.3 addresses eligible larger works under Secondary Licenses. It does not create an exception to ABMMeso's terms. [AGPL v3 at the pinned revision](https://github.com/felasouza/abmmeso/blob/80ac0fa290a45ba024829b2f47283cad98c55157/LICENSE) · [MPL 2.0](LICENSE)

Felipe de Souza authorised distribution of the supplied numerical reference series and benchmark inputs with this work. The separate evidence notice identifies those files and credits him. The permission recorded for this deposit does not state a licence for downstream modification, republication or sublicensing. It also does not cover literature digitisation. The remaining supporting-evidence files have the rights identified in the evidence deposit.

The historical validation SVGs and the workbench screenshot are UC documentation. The analytical specification PDF is a historical UC document. The source ships these assets without a font installation or built browser bundle. OSM XML fixtures carry their source attribution and ODbL notice. The workbench uses the dependency lock and its installed packages' notices when built locally.
