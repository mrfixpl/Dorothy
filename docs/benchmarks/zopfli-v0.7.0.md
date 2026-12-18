# Zopfli comparison for Dorothy v0.7.0

Measured on 2026-12-18 using provided vehicle files. No vehicle binaries are distributed with this report.

Environment: Python 3.15.3, zlib 1.2.12, py-zopfli 0.4.3; macOS-15.8.4-x86_64-i386-64bit-Mach-O.

Both variants use the same metadata removal, original-stream candidates, container writers and validation. External image tools are disabled in both runs. Zopfli uses 15 iterations below 1 MiB and 5 otherwise, with block splitting enabled (maximum 15 blocks).

Elapsed times include workflow validation. Independent experiments ran concurrently on a shared host; these timings show approximate cost, not isolated CPU performance. Byte-size comparisons are exact.

## Complete representative containers

| Input relative to kanzi_tests/ | Original B | zlib B | Zopfli B | Extra saved vs zlib | zlib / Zopfli s |
| --- | ---: | ---: | ---: | ---: | ---: |
| `mif/MHIG_EU_SK_K1552/skin0/Images/0303070205/images.mif` | 2,990,347 | 2,927,530 | 2,704,097 | 7.63% | 4.4 / 243.0 |
| `mif/MHIG_EU_SK_K1552/skin1/images.mif` | 3,851,581 | 3,748,551 | 3,514,632 | 6.24% | 6.6 / 673.3 |
| `mif/MHIG_EU_SK_K1552/skin0/Images/RadioPresetLogos/images.mif` | 7,391,558 | 7,238,387 | 6,859,388 | 5.24% | 8.3 / 532.5 |
| `boot/MST2_EU_VW_ZR_P0480T/startup_15.boot` | 797,975 | 797,401 | 719,268 | 9.80% | 1.5 / 82.9 |
| `canim/MHIG_ER_SKG11/skoda_regular1.canim` | 132,741 | 127,006 | 114,763 | 9.64% | 0.3 / 7.4 |
| `canim/MHI2_ER_AU37x/A3_3_Tuerer_NavigationPlus.canim` | 469,703 | 461,170 | 416,596 | 9.67% | 0.6 / 6.9 |
| `canim/MHI2_TT/AudiMIBHigh_SUA_A3.canim` | 358,328 | 349,846 | 319,516 | 8.67% | 0.7 / 10.0 |
| `kzb/ARA_AU493.kzb` | 842,409 | 836,907 | 791,846 | 5.38% | 7.0 / 69.4 |
| `kzb_VC/AU334-5_Basic_Tubes.kzb` | 1,505,761 | 1,501,543 | 1,471,710 | 1.99% | 5.8 / 54.3 |
| `atlas_VC/atlas_full_LA.atlas` | 1,956,087 | 1,956,087 | 1,956,087 | 0.00% | 1.0 / 97.6 |

The raw atlas stays byte-identical. Its exported PNG payloads total **459,618 B (zlib) → 431,502 B (Zopfli)**: an additional **6.12%** saved. These PNG savings are not container savings.

## RSDB: bounded real-logo sample

Source: `rsdb/MQB2_Europe_v1.10.70/stl.1vw` (115,814,400 B; 8428 nonempty logo rows / 8029 distinct logo blobs in the original). Select the first 128 nonempty logo rows ordered by logoId, yielding 128 unique blobs. Matching duplicates are processed consistently; 162 logo rows change. Other blob hashes remain untouched. This is a sampled compression experiment, not optimisation of all logos.

| Metric | zlib | Zopfli |
| --- | ---: | ---: |
| Original unique sampled PNG bytes | 1,170,102 | 1,170,102 |
| Optimised unique sampled PNG bytes | 1,063,833 | 995,848 |
| Complete rebuilt database bytes (sample only) | 115,515,392 | 115,429,376 |
| Whole copy/verification elapsed seconds | 13.3 | 106.1 |

Zopfli saves **67,985 additional sampled PNG bytes (6.39%)**. SQLite page layout means physical database savings differ from summed image savings. Both full database copies passed schema, logical-data, row-identity, foreign-key and integrity checks. No full-database Zopfli ratio is inferred.

The preliminary full-RSDB zlib-only run completed at 109,060,096 B in 180.9 s. The corresponding full Zopfli run was interrupted to bound experiment duration, so it is excluded from paired results. Production Dorothy still processes every logo; the sample limit exists only in the benchmark tool.

## Verification and reproduction

- Every candidate zlib stream must decompress to exactly its input bytes, reach EOF and contain no extra/trailing data.
- MIF native pixels, footer identity and RES/mapping bytes remain unchanged; only stream sizes and offsets change.
- BOOT native packed pixels, decoded padding and animation commands remain unchanged. CANIM retains the complete decoded animation buffer.
- PNG filtered bytes are recompressed without quantisation, colour-layout conversion or transparent-pixel cleanup. Existing image metadata removal applies equally in both runs.
- All generated containers passed the normal integrity checks. Source and companion SHA-256 values were checked after both runs. Hardware rendering was not tested.

See [machine-readable results](zopfli-v0.7.0.json) for source/output hashes, selected RSDB ids, exact sizes, seconds and backend versions. Output paths in each dataset are relative to that experiment directory.

Re-run the recorded file list using `tools/benchmark_compression.py --input-root /path/to/kanzi_tests --output /path/to/new-results ...`. For the RSDB experiment add `--rsdb-logo-limit 128`. Populate the private cache once using Dorothy online, or optionally install requirements.txt in the same interpreter first. The output folder must be new and outside input.
