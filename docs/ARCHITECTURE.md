# OFL Font Baker ― Architecture

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│  Renderer Process (React)                                    │
│                                                              │
│  FontCard → mergeStore (Zustand) → SettingsPanel             │
│       │          │    ↕ undo/redo      VariableAxes          │
│       ▼          ▼                       │                   │
│  useFontLoader   GlyphPreview       ExportPanel              │
│  (font-source)   (HarfBuzz WASM)        │                   │
│                  + tofu (.notdef)   Metadata Modal           │
│                    rendering             │                   │
│                          IPC: "merge:start"                  │
└──────────────────────────┼───────────────────────────────────┘
                           │
            ┌──────────────▼───────────────────────────────────┐
            │  Main Process (Node.js)                          │
            │                                                  │
            │  ipc-handlers.ts                                 │
            │    ├─ font:check-exists (startup path validation)│
            │    ├─ dialog:missing-font (missing font dialog)  │
            │    ├─ overwrite confirm (overwrite dialog)       │
            │    │                                             │
            │    ▼                                             │
            │  merge-engine.ts                                 │
            │    │  binary or python3 spawn                    │
            │    ▼                                             │
            │  merge_fonts (binary or .py)                     │
            │    │                                             │
            │    ▼                                             │
            │  Output folder:                                  │
            │    ├─ {Family}-{Style}.otf                       │
            │    ├─ {Family}-{Style}.woff2                     │
            │    ├─ OFL.txt                                    │
            │    └─ settings.txt                               │
            └──────────────────────────────────────────────────┘
```

## Data Flow

### 1. Font Loading

```
User drops or clicks to select a font
  → webUtils.getPathForFile() to get the native file path
  → IPC "font:read-file" to read the ArrayBuffer
  → Read name / OS/2 / hhea / head / maxp / fvar directly from the sfnt
    table directory (lib/font-source.ts); cmap coverage comes from HarfBuzz
  → Resolve family name: preferredFamily (nameID 16) takes priority
  → Build style name: preferredSubfamily (nameID 17) + usWeightClass + usWidthClass
  → Cache metadata (copyright, designer, license) for instant modal display
  → Store as FontSource in Zustand + record undo history
```

### 2. Startup Font Validation

```
After restoring persisted state:
  → Verify each font path via IPC "font:check-exists"
  → If missing: show native dialog "Select Font" / "Clear"
  → Auto-select the available font as selectedRole
```

### 3. Preview (HarfBuzz WASM)

```
Whenever a FontSource is updated:
  → Create HB blob/face/font via harfbuzzjs
  → Split text into Latin/CJK runs (splitRuns — based on the Latin font's cmap)
  → Shape each run with the corresponding font
  → Missing runs → shape with the loaded font → render .notdef (tofu)
  → Cache shaping results → render via Canvas 2D Path2D
  → Line wrapping + kinsoku (Japanese line-breaking rules)
  → Highlight glyphs on card hover
```

### 4. Merge (Export)

```
useMerge.startMerge()
  → Directory selection dialog
  → Overwrite confirmation dialog (if folder exists)
  → Send MergeConfig via IPC "merge:start"
  → merge_fonts.py processes:
      1. Variable Font instantiation (bake axis values)
      2. Clone the Japanese font
      3. CID-keyed CFF: skip TT conversion for >60000 glyphs, keep as CFF
      4. cmap-based glyph replacement (Latin → merged glyph name mapping)
      5. CFF-to-CFF: redraw via TransformPen (scale + Private dict rebinding)
      6. GSUB/GPOS merge (skip Latin features for CID fonts)
      7. Re-target retained fwid/hwid, then prune dead GSUB SingleSubst inputs
      8. Set OFL metadata (copyright, license, description)
      9. Drop all Macintosh-platform name records; keep Windows Unicode names
      10. post format 3.0 (for >32767 glyphs)
      11. Write OTF + WOFF2
      12. Generate OFL.txt + Settings.txt
  → Main process: receives JSON manifest (fontPath, woff2Path, oflPath, settingsPath)
```

## Font Merge Engine (merge_fonts.py)

### cmap-based Glyph Replacement

1. Build `lat_to_merged_name` mapping from Latin cmap and merged cmap
2. Overwrite existing slots: Latin `A` (U+0041) → merged `cid00033` (U+0041)
3. Glyph count does not increase → avoids hitting the 65535 limit
4. Only truly new glyphs are counted against the budget

### `subFont.excludeCodepoints`

Caller-supplied list of codepoints that must remain sourced from
`baseFont`. Used by downstream pipelines (e.g. Latin + CJK merges that
want to keep CJK-conventional shapes for symbols like `①`, `◯`, `※`,
`Ⅰ`, `℃` even though the sub-font also covers them).

```jsonc
{
  "subFont": {
    "path": "Inter-Regular.otf",
    "excludeCodepoints": ["U+2460-U+24FF", "U+25A0-U+25FF", "U+203B"]
  }
}
```

Accepted entry forms (any mix in the list): `"U+XXXX"` for a single
codepoint, `"U+XXXX-U+YYYY"` for an inclusive range, or a raw integer.
Entries are stripped from the sub-font cmap before any merge logic runs,
so the base outline at those codepoints survives untouched. font-baker
ships no opinionated default list — policy stays with the caller.

The Electron UI does not surface this field; the Python engine is the
entry point for programmatic use. `app/main/merge-engine.ts` passes
`excludeCodepoints` through when present on `MergeConfig.subFont` but
ignores it on `baseFont`. `build_export_config` persists the list inside
`ExportConfig.json` (only when the package is exported with
`bundleInputFonts: true`) so a saved config round-trips through a
re-merge.

### Cross-codepoint glyph-name collision rename

A sub-font glyph may share a glyph name with a base-font glyph that is
reachable from a *different* codepoint. The textbook case is Inter
encoding U+0298 (`ʘ`, Latin bilabial click) with the glyph name
`uni25CE` while Noto Sans JP uses the same name for U+25CE (`◎`,
bullseye). Without intervention, copying Inter's `uni25CE` would
silently overwrite Noto's bullseye outline at U+25CE — a class of bug
that surfaces only by visual inspection of the merged font.

When the sub-font's cmap codepoints for a glyph name are not a superset
of the base-font's cmap codepoints for the same name, the merge engine
treats the two as unrelated glyphs and renames the sub copy to
`{name}.sub` (deduplicated to `.sub2` etc. on collision). The sub
codepoints (Inter's U+0298) point at the renamed glyph; the stranded
base codepoints (Noto's U+25CE) keep the original base outline. A
warning is emitted to stderr for every rename so downstream tooling can
log the affected glyphs.

This rename is unconditional — same glyph name with disjoint or
partially-disjoint codepoint sets always means the two glyphs are
unrelated, so opting out would re-expose the silent overwrite.

### Glyph Renames and Vertical Layout Data

Glyph names are not semantic vertical-layout markers, but they are the
keys used by fontTools for glyph-indexed tables. When the merge engine
renames or duplicates a glyph slot (`.sub`, `.lat`, `.orig`), every
glyph-keyed table that should continue to describe that slot must be
updated alongside the outline and `hmtx` row.

This matters for vertical text. Noto Sans JP maps U+2027 (hyphenation
point) and U+30FB (katakana middle dot) to the same base glyph
`uni2027`. When Inter replaces U+2027, the merge duplicates the original
base glyph to `uni2027.orig` and repoints U+30FB there. If only the
outline and `hmtx` are copied, the later consistency pass backfills a
default `vmtx` row `(advance=UPM, topSideBearing=0)`, which moves the
middle dot too high in vertical writing.

The same rule applies to renamed replacement glyphs. For example,
cross-codepoint protection may rename Inter's U+2026 glyph to
`ellipsis.sub`; the base Noto glyph `ellipsis` also participates in
`vert` / `vrt2` (`ellipsis` → `uniFE19`). Without copying that
SingleSubst mapping to `ellipsis.sub`, the replacement glyph falls out
of vertical shaping even though the codepoint is still present.

Base-derived duplicates retain their original `vmtx` and `VORG` entries.
Renamed replacements also inherit `vert` and `vrt2` SingleSubst mappings.

When the output has `vmtx` and the sub font lacks it, every copied sub
glyph uses one em of advance and a common vertical origin. Center the
output typographic line in the em using
`round((UPM + sTypoAscender + sTypoDescender) / 2)` (use signed
`hhea` ascent and descent if OS/2 is absent). Subtract the final
glyph's yMax, or zero for an empty glyph, to get its top side bearing.
Use the same origin in VORG when present. This supersedes copying a
replaced glyph's top side bearing, which depends on its old outline.
Copied components and composites share the same vertical advance and
origin. Vertical synthesis leaves TrueType `USE_MY_METRICS` flags unchanged.

The rename strategy remains necessary: without splitting shared glyph
slots, replacing one codepoint would still corrupt collateral CJK
codepoints that happened to share the original base glyph.

### Glyph Copy Strategy

| Source → Target | Method |
|---|---|
| CFF → TrueType | `TransformPen` → `Cu2QuPen` → `TTGlyphPen` |
| TrueType → TrueType | `copy_glyph_tt` (composite dependency resolution) |
| CFF → CFF | T2 CharString program walk: affine-transform operands in place, preserving `hstem`/`vstem`/`hintmask` ops; copy + transform Private dict (`BlueValues`, `StdHW`/`StdVW`, `StemSnap*`) |
| TrueType → CFF | `TransformPen` → `ReverseContourPen` → `T2CharStringPen` |

The output format always mirrors the base font (TT base → TTF, CFF base → OTF). Round-tripping TT↔CFF is avoided because CFF→TT via cu2qu drops hints and TT→CFF via `T2CharStringPen` bloats the point count. WOFF2 output inherits whichever format the base uses.

TT→CFF glyph copy (used for Latin sources that don't match the base) always interposes `ReverseContourPen` before `T2CharStringPen`: TrueType uses outer-CW/inner-CCW winding while CFF uses outer-CCW/inner-CW. Without the reversal, non-zero fill swaps fills and holes, and the glyph renders with hollow intersections at low zoom (especially visible in Illustrator's zoom-out view).

CFF hint preservation: hint operators and `Private` dict blue zones / stem widths are scaled by the same affine (scale, baseline) used on the outlines, so hints continue to align with the transformed glyph after merge.

### TrueType Hinting Policy

TrueType bytecode hinting is font-wide: per-glyph programs depend on `fpgm`, `prep`, `cvt `, and matching `maxp` workspace counters from the same source. Mixing the sub font's glyph bytecode with the base font's hint program is unsafe — function indices, storage slots, and CVT entries collide silently and the rendered output is no longer hinted against any consistent state.

`normalize_truetype_hinting` runs after the maxp recompute, just before save:

- Every glyph's `program.bytecode` is cleared.
- `fpgm`, `prep`, and `cvt ` are deleted.
- `maxp` v1 hint counters (`maxTwilightPoints`, `maxStorage`, `maxFunctionDefs`, `maxInstructionDefs`, `maxStackElements`, `maxSizeOfInstructions`) are zeroed; `maxZones` is forced to `1` because OpenType requires it even for unhinted output.
- `gasp` is left in place — it controls smoothing strategy, not bytecode execution.

Optional post-process: when `output.hinting = "ttfautohint"` (alias `"autohint"`), the merge writes the stripped TTF first, then runs the external `ttfautohint` binary in place. If the tool is missing, the merge raises rather than silently falling back. The default `"strip"` (alias `"unhinted"` / `"none"`) ships unhinted and lets the platform autohinter handle small sizes. CFF output keeps its separate CFF hint-preserving path.

### Unified UPM / Scale / Baseline Transform

`outputUpm` (user-editable, default 1000 in the UI) drives a single affine
pass over the JP side of the merge. The ratio `jp_upm_ratio = outputUpm /
jp_source_upm` is folded into `jp_scale_eff` / `jp_baseline_eff` so the
existing JP transform block handles outlines, hmtx, CFF Private dict
blues/stems, and (for TT) composite components in one shot — there is no
second rounding pass. Latin is scaled directly to `outputUpm` via
`final_lat_scale = lat_scale * (outputUpm / lat_upm)`.

After the glyph transforms, JP-origin metrics (OS/2 sTypo*/usWin*/sxHeight/
sCapHeight, hhea ascent/descent/lineGap, post underline, head bbox) and JP
GPOS lookups are scaled by `jp_upm_ratio`, then `head.unitsPerEm` is set to
`outputUpm`. `reconcile_tables` then compares against the already-scaled JP
values, so the Latin envelope is taken in output UPM units.

### Latin Pair Kerning Preservation

Pan-CJK fonts (e.g. Noto Sans JP) ship Latin glyphs and define their own
Latin pair kerning. After the cmap-based replacement swaps those glyph slots
to the Latin font's outlines, the JP font's Latin kerning lookup still
references the same glyph names — so both the JP and Latin `kern` lookups
fire for pairs like `T+o` / `T+y`, stacking adjustments and producing
visibly broken Latin spacing.

`_strip_latin_first_from_pairpos` runs after JP lookup classification and
removes Latin glyphs from the *first-position* `Coverage` (and `ClassDef1`)
of every JP-side PairPos subtable. The result: JP's PairPos no longer fires
when the first glyph is Latin, so Latin pairs use exclusively the Latin
font's values. Cross-script kerning (JP first, Latin second — e.g. CJK
punctuation followed by a Latin letter) is preserved.

This is intentional even when the second glyph exists only in the JP font.
Once a merged slot starts with a Latin glyph, that slot now carries the
Latin font's outline and spacing model, so JP-origin Latin-first kerning is
treated as subordinate and discarded wholesale rather than partially kept
for JP-only second glyphs.

### Adobe-Compatible `kern` Feature Shape

The merged GPOS `kern` feature intentionally follows the base font's source
shape rather than keeping separate JP and Latin feature records. Noto Sans JP
exposes one `kern` feature record across `DFLT` / `hani` / `kana` / `latn`;
Adobe apps appear to rely on that shape for Japanese metrics kerning. If the
merged font exposes duplicate `kern` records, or if `latn` only points at the
Latin source's kern lookups, Illustrator can apply `palt` while ignoring CJK
pair kerning such as `す。`.

During GPOS merge, JP and Latin `kern` feature records are folded into one
merged feature record. The JP/base PairPos lookup stays first and has already
had Latin-first entries stripped, so CJK pairs keep the base font's values
while Latin pairs fall through to the appended Latin lookups without stacking.
Every script/LangSys that previously referenced either side's `kern` maps to
that single merged record.

After writing the font once, `_save_with_adobe_kern_compat` reloads the output
and checks whether a non-Latin `kern` PairPos was hidden behind GPOS
ExtensionPos (`LookupType 9`). If so, it disables fontTools' HarfBuzz repacker
and saves again so the CJK PairPos remains a direct `LookupType 2`, matching
the source font structure Adobe handles reliably.

### Latin Ligature Preservation

Pan-CJK base fonts pack Latin-input ligatures into the same `dlig` / `liga`
lookup as JP-only ligatures. They typically emit CJK compatibility square
symbols — e.g. `n+s → ㎱` (U+33B1), `S+v → ㎜`, `A+m → ㏟`. The mixed
input set classifies the lookup as `mixed` to `_classify_lookup`, so it
survives merging. With `dlig` enabled in Illustrator / InDesign, the
base-side rules then fire on plain Latin text — typing "Sans" produces
"Sa㎱".

`_strip_latin_only_ligatures` mirrors `_strip_latin_first_from_pairpos` on
the GSUB side: it walks Type 4 LigatureSubst subtables in surviving JP
lookups and drops every ligature entry whose first input *and* every
Component glyph is in the Latin font. Cross-script entries (any CJK input
in the chain) are preserved so JP keeps its legitimate ligatures.

### Latin Single-Glyph Substitution Preservation (Issue #23)

Pan-CJK base fonts also ship Latin-script Type 1 SingleSubst (`locl`,
`fwid`, `hwid`, `tnum`) and Type 3 AlternateSubst (`aalt`) lookups that
map Latin digit / letter glyphs to base-font alternates. After the
cross-codepoint rename in #20, these lookups can be classified `mixed`
rather than `latin` (because at least one Latin-renamed glyph like
`ellipsis.sub` is no longer in the Latin set), so they survive merging.
The base rule then fires on Latin text — plain `0123456789` under
`latn/en` shapes to base-font full-width / locl alternates instead of the
Latin font's digits.

`_strip_latin_owned_substitutions` is the Type 1 / Type 3 analogue of
`_strip_latin_only_ligatures`. It walks SingleSubst (`mapping`) and
AlternateSubst (`alternates`) subtables in surviving base-side lookups
and drops entries whose source glyph is owned by the Latin font.
fontTools rebuilds `Coverage` from the surviving keys at compile time,
so updating the dicts is sufficient.

The strip's preservation set is narrow on purpose: only **cross-codepoint
`.sub` renames** opt out of stripping. When Inter's `ellipsis` collides
with Noto's `ellipsis` at U+22EF, the merge engine renames Inter's to
`ellipsis.sub` so the base glyph survives at U+22EF. `ellipsis.sub` then
inherits base's `vert` / `vrt2` mapping via
`_copy_single_substitutions_for_features`. The strip explicitly excludes
those `.sub` rename targets (tracked as `cross_codepoint_lat_renames`
and threaded through as `preserved_lat_names`) so vertical layout still
works at U+2026.

CID cmap remap is *not* preserved. Inter's `zero` becoming `cid00017`
for Noto Sans CJK is a normal cmap-driven name remap, not a
cross-codepoint rename — those entries are exactly the bug case
(`cid00017 → cid63153`) and must be stripped. Same-name `.lat` collision
renames (`cedilla` → `cedilla.lat`) are also not in the preservation
set: their renamed form lives at a non-cmap address and never receives a
vert/vrt2 cross-copy.

The 65535-glyph budget fallback path also needs the strip. Previously it
called `merge_feature_tables(None, ...)`, leaving `lat_glyph_names`
empty so nothing was stripped. The fallback now passes a
`lat_glyph_names_override` derived from the *post-prune* `all_lat_glyphs`
together with `append_lat_lookups=False`, so base lookups on
already-copied Latin glyphs get cleaned even when the Latin GSUB lookups
themselves can't be appended.

`fwid` / `hwid` are the exception to the "strip Latin-owned source"
cleanup: they are explicit width features, so the base font's retained
SingleSubst behavior should still be available for the glyph that now
occupies the cmap slot. The merge captures `(original base glyph at
codepoint, final merged glyph at codepoint)` before Step 8 overwrites
cmap, then runs `_copy_single_substitutions_for_features` for `fwid` /
`hwid` after `merge_feature_tables` has finished stripping. Same-name
overwrites (for example `A -> A`) replay the captured base target because
there is no distinct surviving source key to copy from after the strip.

As a final GSUB cleanup, `_prune_unreachable_gsub_single_substitutions`
removes Type 1 SingleSubst entries whose input glyph is not reachable.
The reachable set deliberately uses a simple over-approximation: final
cmap glyphs plus every substitution output emitted anywhere in GSUB. This
keeps chained alternates without reindexing lookups. Pruning is limited to
LookupType 1, including Extension-wrapped type 1; it deletes mapping
entries, updates Coverage, removes subtables that become empty, and leaves
the lookup list indices unchanged.

### Shared GSUB and GPOS tags

Each language system references one feature per tag. Combine the reachable
lookup indices in base then sub order, keeping each once. Cache combinations
without editing records shared by other languages. For scripts missing from
the sub font (e.g. Greek or Cyrillic), use its DFLT script. CJK scripts
retain the selective promotion policy below. A required feature stays in
the required slot, with the base taking priority if two tags compete.
Keep the first available FeatureParams in base then sub order, including
its source for name ID remapping. Explicit sub CJK language systems
contribute directly. The promotion rules apply to additional Latin features.

### GDEF classes and mark sets

Map sub-font glyph and mark attachment classes to the copied glyph names.
Replaced slots use sub classes. Retained base glyphs keep their classes.
When importing GlyphClassDef into a base without one, assign class 3
to retained base glyphs mapped from Unicode marks (Mn, Mc, Me). Leave
other base glyphs unclassified. A missing combining mark can then take
the advance of the missing glyph. Reserve attachment types even for
classes with no surviving members. Append mark filtering sets in
source order and remap sub-font lookup references to the new set indices
and attachment types. Base lookup flags and set indices stay unchanged.

### Latin User Features Reachable from CJK Scripts

Apps such as Adobe Illustrator may shape mixed Latin/CJK runs through
the `kana` or `hani` script's LangSys instead of splitting into a
separate `latn` run (the split depends on composer, language attribute,
style runs, document defaults, and font cache state). When the run is
shaped under a CJK LangSys, only features that LangSys references are
reachable — so toggling `ss02` / `tnum` / etc. silently no-ops on the
Latin glyphs as soon as the run also contains a Japanese character.

`CJK_LATIN_USER_FEATURE_ALLOWLIST` exposes a narrow set of explicit
Latin user features (`ss01..ss20`, `cv01..cv99`, `salt`, `zero`,
`tnum`, `pnum`, `frac`, `numr`, `dnom`, `sups`, `subs`, `sinf`, `ordn`)
under CJK script LangSys records when the Latin font defines them.
Default-on / context-sensitive Latin tags (`aalt`, `locl`, `ccmp`,
`liga`, `dlig`, `calt`, `case`) and CJK-meaningful tags (`fwid`,
`hwid`, `vert`, `vrt2`, GPOS defaults) are intentionally excluded —
exposing them under CJK scripts could rewrite text the user never
asked to change.

The candidate set is restricted to features the *Latin font* exposes
under its `latn` / `DFLT` DefaultLangSys. Iterating the full Latin
FeatureList would also pick up orphan features and named-LangSys-only
ones (e.g. a `latn/TUR ` Turkish-specific `tnum`), and promoting those
to `kana/dflt` would expose locale-specific behavior across every
Japanese run. Each surviving candidate is then passed through
`_latin_feature_safe_for_cjk_promotion`, which transitively walks the
feature's lookups — including subordinate lookups reached through
Context / ChainContext `SubstLookupRecord` references — and refuses any
whose input set reaches outside `lat_glyph_names`. This is a
defense-in-depth check so `tnum=1` can never rewrite Japanese glyphs
even if a future Latin source ships a chain-context lookup whose
top-level coverage looks Latin-only but whose subordinate substitution
hits a base glyph.

**Budget path limitation.** The 65535-glyph fallback path
(`merge_feature_tables(None, ...)` in `merge_fonts.merge_fonts`) does
not append Latin lookups at all because the dropped Latin glyphs leave
dangling references. Promotion is therefore unavailable on that path —
both `latn` and CJK scripts lose Latin user features for full
NotoSansCJKjp-class CID merges. Re-enabling it requires lookup pruning
+ chain-context reference remap + feature/LangSys cleanup with
non-trivial regression risk; tracked as a follow-up rather than
shipped with the initial CJK fix. Subset CID merges
(`NotoSansCJKjp-subset.otf`) stay under budget and do get the
promotion.

The pre-computed allowlist is built once per `_merge_ot_table_v2` call
and threaded into `_build_lang_sys` through `extras`.
For each CJK LangSys:

- If the allowlist tag is **not** already on the JP side, the Latin
  feature record is appended directly.
- If the JP side already exposes the same tag (e.g. a CJK font that
  ships its own `tnum` or `salt` for CJK glyphs), creating a second
  feature record would let HarfBuzz shadow one of them — the same
  pattern that bites `ccmp` / `kern` under `latn`. Instead a fresh
  combined `FeatureRecord` (JP lookups + Latin lookups) is appended to
  the merged FeatureList and this LangSys references the new index in
  place of the bare JP one. The combined record is cached by
  `tuple(dict.fromkeys(indices))` so other LangSys that need the same combination
  reuse it. The original JP record stays pristine, so a Latin
  named-only lookup (e.g. `latn/JPN ` `tnum`) cannot leak into
  `kana/dflt` even when both sides reference the same JP feature
  record by index.

Named LangSys handling: `cjk_extras_named[lang_tag]` adds candidates
unique to Latin's `latn/<lang_tag>` (and `DFLT/<lang_tag>`) on top of
the defaults, and CJK scripts auto-create a matching named LangSys
(e.g. `kana/JPN `) whenever Latin contributes unique allowlist
features for that tag — even if neither side defines that tag under
this CJK script. Without this, an Inter `latn/JPN`-only `tnum` would
be unreachable from any Japanese run shaped under `kana/JPN`.

Plain Japanese text shaped under `kana` / `hani` stays unchanged when
these features are toggled — the safety check
(`_latin_feature_safe_for_cjk_promotion`) walks every reachable
lookup, including Context / ChainContext subordinate lookups and
Format 1 rule input sequences and Format 2 ClassDef glyph keys, and
refuses any whose input set reaches outside `lat_glyph_names`.

### Metrics

- `head.unitsPerEm` = `outputUpm` (user-set, default 1000)
- OS/2 and hhea ascender/descender are the envelope of both fonts in output UPM
- Latin scale/baseline do not affect global metrics

### Static output identity

ofl-font-baker only emits static instances. Both the base and sub
fonts are instantiated at their selected axis location before merging,
and any source-font style hierarchy is dropped:

- `STAT` is removed unconditionally. `fontTools.varLib.instancer`
  prunes STAT to the instantiated location and leaves stale axis
  records (or a partial table for off-axis instances such as
  `wght=465`); any subsequent `output.weight/italic/width` override
  would make the inherited STAT contradict the static identity. Static
  TTF families like Inter ship without STAT, so dropping it lets
  `name` / `OS/2` be the single source of truth (Issue #16).
- `OS/2.fsSelection` REGULAR / BOLD / ITALIC and `head.macStyle`
  bold / italic are recomputed from `(weight, italic, width)` so the
  bits agree with `usWeightClass` / `usWidthClass` and the italic
  flag. The static legacy family follows the Google Fonts RIBBI model:
  weight 700 is the only Bold face, and every other non-italic weight
  is the Regular face of its own legacy family (for example
  `Family ExtraLight` / `Regular`). Italic faces clear REGULAR.

In inherit modes, the bits are recomputed only when at least one
style component (`weight` / `italic` / `width`) is overridden; pure
pass-through keeps the source bits untouched.

### OFL Metadata

The default mode (`output.metadataMode = "merge"` or absent) treats the
output as a fresh derivative work. Identity records are rebuilt from the
user's `output.*` fields:

- nameID 0 (Copyright): concatenate both sources' copyright + user addition
- nameID 7 (Trademark): concatenate both sources' trademark + user addition; record is cleared only when all three are empty
- nameID 1/2 (Legacy Family / Subfamily): Google Fonts static naming. Width and non-RIBBI weight move into nameID 1 (for example `Gen Interface JP ExtraLight` or `Gen Interface JP Condensed`); nameID 2 is only `Regular`, `Bold`, `Italic`, or `Bold Italic`. This avoids Windows GDI and PDF fallback paths collapsing every non-RIBBI weight into one family and substituting the first face.
- nameID 4 (Full Font Name): typographic family + typographic style (`outputFamilyName` + `compute_style_name(weight, italic, width)`).
- nameID 16/17 (Typographic Family / Subfamily): nameID 16 is `outputFamilyName`; nameID 17 is `compute_style_name(weight, italic, width)`. When nameID 1/2 differ from the typographic pair, missing nameID 16/17 records are created so modern apps can still group the full family.
- nameID 3 (Unique Font Identifier): auto-built as `{version};{PostScript full name}`. Ensures OS font caches treat distinct versions/styles as separate entries so derivatives don't collide with their base font.
- nameID 5 (Version String): from `outputVersion` (default `1.000`); Python prepends `Version ` if not already present. Resets to the default whenever a font is loaded, so derivative fonts don't inherit the base font's version.
- nameID 6 (PostScript Name): from `outputPostScriptName` if set; otherwise derived from `outputFamilyName` by stripping characters outside printable ASCII 33-126 or in `[]{}<>()/%`, clamped to 63 bytes
- nameID 8 (Manufacturer): user-specified value; cleared if empty
- nameID 9 (Designer): always cleared — source designers are acknowledged via nameID 10 instead
- nameID 10 (Description): "Based on {fonts}. Built with OFL Font Baker."
- nameID 11 (Manufacturer URL): user-specified value; cleared if empty
- nameID 12 (Designer URL): always cleared
- nameID 13/14 (License): OFL 1.1 text + URL
- OS/2 `achVendID`: fixed to four spaces (unknown vendor) so the derivative doesn't claim the base font's registered tag.
- CFF TopDict `FullName` / `FamilyName` / `Notice`: mirror the typographic full name / typographic family / nameID 0 so PDF embedders and Adobe tools see the derivative's name, not the base font's, when reading CFF directly.
- OS/2 `achVendID`: user-specified 4-char tag (right-padded with spaces); defaults to `"    "` (unknown vendor) when empty

### Inherit modes (`output.metadataMode`)

`output.metadataMode` selects the identity policy for the merged font:

| Value | Behavior |
|---|---|
| absent / `null` / `"merge"` | Default. Identity records are rebuilt as a derivative (see above). |
| `"inheritBase"` | Pass base's identity records through untouched. Apply only the explicit `output.*` fields the user supplied as overrides. |
| `"inheritSub"` | Same, but identity is copied from the sub font (errors if `subFont` is absent). |

Inherit modes are useful when the merged font is an intermediate
artifact (e.g. baking glyphs into a base font for further processing) or
when the merge should not announce itself as a new derivative — for
example, adding `Noto Hentaigana` glyphs into `Noto Sans JP` while
keeping the result identifiable as Noto Sans JP.

In inherit modes, the merge engine does **not**:

- force OFL canonical text on nameID 13 / 14
- clear designer (nameID 9 / 12)
- set `OS/2.achVendID` to four spaces
- refresh `head.created` / `head.modified` to the merge time
- strip nameID 25 (Variations PS Prefix)
- append `;ofl-font-baker {appVersion}` to nameID 5

When an `output.*` field IS specified in inherit mode, it overrides the
inherited value:

- `familyName` / `postScriptName` recompose nameID 1 / 4 / 6 / 16, keeping the source font's existing style suffix.
- `weight` / `italic` / `width` recompose nameID 2 / 4 / 6 / 17 and the corresponding `OS/2` and `head.macStyle` bits. Unspecified style fields fall back to the source font's `OS/2` values, not to `400 / non-italic / normal`.
- `version` overwrites nameID 5 and sets `head.fontRevision`.
- `copyright` / `trademark` / `manufacturer` / `manufacturerURL` overwrite the corresponding nameID — they are NOT concatenated with the source's value.
- CFF TopDict `FullName` / `FamilyName` / `Notice` are mirrored to the resulting name records when CFF identity needs to track an override or when inheriting from sub.
- nameID 3 (Unique Font Identifier) is **recomputed** as `{version};{PostScript full name}` whenever any of the above identity overrides (`familyName` / `postScriptName` / `weight` / `italic` / `width` / `version`) is supplied. Pure pass-through (no overrides) leaves nameID 3 untouched so the inherited UID survives.

Each override emits a `progress("info", ...)` line (`[metadata] override
familyName='...'`) so the build log shows which fields were modified.

Note that `inheritBase` produces a font whose name table claims to be
the unmodified base font even though glyphs and features have been
merged in. Distributing such a font as the base font is misleading; the
inherit modes are intended for intermediate artifacts, in-house
pipelines, or knowingly-extended releases (per OFL §1, the result is
still a derivative work even when its name table doesn't say so).

## State Management (Zustand)

### Undo/Redo History

All operations are managed in a single timeline:

- **⌘Z**: undo, **⌘⇧Z**: redo
- Maximum 100 snapshots
- Tracked: font add/remove, sample text, metadata, slider values
- Excluded: hoveredRole, mergeProgress, isMerging
- Sliders: recorded on mouseup/touchend (not during drag)
- Text inputs (Family / Designer / Copyright / UPM / sample text): recorded on blur, not per keystroke
- Changing the Latin or base input font resets `outputWeight`, `outputWidth`, `outputUpm`, and `outputItalic` to their defaults (400 / 5 / 1000 / false)

### Persist

State persisted to localStorage:
- latinFont, baseFont
- sampleText
- outputFamilyName, outputPostScriptName, outputVersion, outputWeight, outputItalic, outputWidth
- outputManufacturer, outputManufacturerURL, outputCopyright, outputTrademark, outputUpm

## IPC Channels

Electron inter-process communication between renderer and main. The renderer cannot access the file system or native UI directly; IPC channels serve as the API.

| Channel | Direction | Purpose |
|---|---|---|
| `dialog:pick-font` | renderer → main | File selection dialog |
| `dialog:pick-output` | renderer → main | Directory selection dialog |
| `dialog:missing-font` | renderer → main | Missing font dialog |
| `font:read-file` | renderer → main | Read font file |
| `font:check-exists` | renderer → main | Check file existence |
| `merge:start` | renderer → main | Start merge |
| `merge:progress` | main → renderer | Progress notification (JSON line) |

## Tests

```bash
npm test                                                # Full pytest suite (~4 min)
python3 -m pytest python/tests/ -k LargeCID -v         # 65535-glyph CID test only (~30 s)
```

Test code is split across four files under `python/tests/`:

- `test_filter_subordinate_lookups.py` — helper-level coverage of
  `_reindex_table`, `_remap_lookup_references`, `_collect_lookup_glyphs`,
  and `_rename_glyphs_in_ot_table` (Issue #2 helpers)
- `test_metadata.py` — name table, OFL text, PostScript name,
  Version / Manufacturer / Trademark, UINameID collision, character
  variant labels
- `test_glyph_data.py` — outlines, metrics, hinting, GSUB/GPOS feature
  preservation, CFF hint / coincidence / FontBBox
- `test_pipeline.py` — CID Japanese, base-only, WOFF2, packaging,
  output dir, large-CID stress test

| Category | Count | Verifies |
|---|---|---|
| Filter subordinate lookups | 7 | Helper-level: ScriptList & cross-lookup remap, Format 1 rule rename, Type 5 F3 collector |
| Variable instantiation | 4 | wght bake, JP weight, fvar removal, default axes |
| Static style identity | 15 | STAT removal across modes, fsSelection REGULAR/BOLD/ITALIC + macStyle bold/italic for merge / inheritBase / inheritSub |
| Baseline offset | 4 | Simple shift, Latin & JP composite double-shift prevention, JP unaffected |
| Scale | 2 | Glyph size, advance width |
| UPM normalization | 3 | 2048→1000 conversion, OS/2 metrics |
| Output UPM | 5 | UPM scaling on hmtx / glyph / OS/2, base-only |
| GPOS scaling | 3 | Kern scale, baseline unaffected, T+o pair kerning |
| Latin kern preservation | 60 | 32 kern pairs (UC-UC, UC-lc, lc-UC, lc-lc, punct, digits) + 27 advance widths + 1 JP PairPos structural strip |
| Latin ligature preservation | 28 | 12 dlig sequences (incl. n+s/S+v/A+m square-symbol traps) + 12 dlig vs Latin-solo + 1 JP LigatureSubst strip + ccmp shaping parity (M̀ / Ê̄ etc.) + latn single-ccmp structural + grek-keeps-jp-ccmp per-LangSys dedupe |
| Inter dlig chain-context | 8 | Inter's fi/fl/ff/ffi/ffl/rf/tt chain-context dlig substitutions match Inter solo through the merge + latn single-dlig structural |
| Feature preservation | 9 | calt / case / frac / ss01 / liga, subordinate Latin removal, chaining remap |
| Same-tag features | 1 | JP-side `aalt` reachable from Latin LangSys |
| Glyph names | 2 | post format 2.0, alternate glyph names |
| Composite integrity | 2 | Reference completeness, hmtx completeness |
| Metrics preservation | 10 | UPM, OS/2, hhea, scale/baseline unaffected |
| TT hinting normalization | 10 | fpgm / prep / cvt dropped, gasp kept, glyph programs cleared, maxp hint counters zeroed, hinted-sub-font regression, ttfautohint policy plumbing |
| Maxp recalc | 1 | maxp sub-fields refreshed after merge |
| CFF hint preservation | 8 | hstem / vstem / BlueValues survive CFF→CFF, TopDict mirrors nameIDs |
| CFF coincidence snap | 3 | Coincident vertices preserved through scale |
| CFF FontBBox | 1 | TopDict.FontBBox envelopes all CharStrings |
| Latin cmap variant collision | 3 | Distinct cmap-target variants survive |
| Shared glyph collateral | 4 | U+2027 / U+30FB middle-dot duplication |
| PostScript name (sanitize / validate) | 17 | Helper unit tests for nameID 6 sanitization & validation |
| Metadata correctness | 39 | familyName / copyright / version / Manufacturer / Trademark / nameID hygiene |
| Metadata (base only) | 5 | familyName, OFL, copyright, designer, "Built with" |
| Output weight | 4 | usWeightClass, nameID 2 / 4 / 17 |
| UINameID collision | 2 | Inter `ss02` UINameID 257 vs NotoSansJP nameID 257 remap; ss02/ss03 keep distinct UINameIDs after collision (Issue #26) |
| FeatureParams nameID allocator | 6 | Single-collision + multi-collision label preservation, distinct targets |
| Character variant labels | 2 | Charis `cv13` label preserved as sub & as base |
| Build OFL text | 4 | source copyright concat, user addition, fallback |
| Build settings text | 3 | summary line, sources line, dimensions |
| CID Japanese font | 4 | CID-keyed CFF merge, Latin / JP outlines, hmtx |
| ChainContext ClassDef rename | 1 | Inter Variable + Shippori `i.numr` no-crash |
| Base-only merge | 2 | Merge without Latin, JP glyphs preserved |
| WOFF2 output | 2 | WOFF2 generation, base-only WOFF2 |
| Large CID font | 1 | One 65535-glyph merge: glyph count limit, cmap replacement, post format 3.0 |
| Helpers (sfnt / style / outdir) | 8 | `detect_sfnt_ext`, `compute_style_name`, `prepare_output_dir` |
| Package output | 12 | Manifest, font / woff2 / ofl / settings, overwrite, options |

`TestLatinKernPreservation` depends on the committed fixture
`python/tests/fonts/TikTok_Sans/static/TikTokSans-Regular.ttf`. It also
locks in the design choice above: once the first glyph is Latin, JP-origin
PairPos data is not preserved.

## Commands

| Command | Purpose |
|---|---|
| `npm run dev` | Start dev server |
| `npm run start` | Build + launch Electron |
| `npm run build` | Build JS/CSS |
| `npm test` | Run pytest tests |
| `npm run test:js` | Run Node unit tests (`scripts/tests/*.test.cjs`) |
| `npm run test:electron` | Build, then run the Electron IPC / external-link security test |
| `npm run python:build` | Generate PyInstaller binary |
| `npm run pack` | Package app (unpacked) |
| `npm run dist` | Build arm64 dmg/zip (Apple Silicon) |

## Distribution Build (macOS)

OFL Font Baker ships **Apple Silicon (arm64) macOS only**. Intel Mac is not
supported: GitHub Actions retired the free `macos-13` Intel runners, and a
universal2 build doubled the Electron Framework inside one .app (~530MB vs
~105MB for arm64-only).

### Local builds

`npm run dist` builds the arm64 dmg/zip on the developer machine. PyInstaller
produces a native arm64 `merge_fonts` using whatever `python3` is on PATH, so
no special Python install is required.

### CI builds (GitHub Actions)

`.github/workflows/release.yml` runs on `macos-14` (arm64), installs Python via
`actions/setup-python`, runs `npm run dist`, and uploads the dmg/zip as an
artifact. Triggered by pushing a `v*` tag (or manually via `workflow_dispatch`);
a downstream `release` job collects the artifacts and creates a draft GitHub
Release.

### Bundle size optimizations

- `electronLanguages: ["en", "ja"]` — strips ~50 unused locale `.lproj` directories
- `compression: "maximum"` — slower build, smaller dmg/zip
- `asar: true` — packs renderer/main JS into a single archive

## Dependencies

### Node.js
- `electron` — Desktop app framework
- `react`, `react-dom` — UI
- `zustand` — State management (persist middleware)
- `harfbuzzjs` — HarfBuzz WASM (text shaping, cmap coverage)
- `tailwindcss`, `@tailwindcss/vite` — Styling
- `@radix-ui/react-dialog` — Modal dialogs
- `tailwind-merge` — Resolves conflicting Tailwind classes in `cn()`
- `electron-builder` — Distribution packaging

### Python
- `fonttools` (>= 4.47.0) — Font parsing, editing, instancer
- `brotli` — WOFF2 compression
- `pyinstaller` — Binary generation (for distribution)
- `pytest` — Testing
