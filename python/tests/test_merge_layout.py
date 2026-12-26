"""Regression tests for layout data shared across the two input fonts."""

import pytest
from fontTools.ttLib import TTFont

from conftest import EN_FULL, _merge_full


@pytest.mark.parametrize("tag, attr", [("ss01", "UINameID"), ("cv01", "FeatUILabelNameID")])
@pytest.mark.parametrize("base_named", [False, True])
def test_combined_feature_uses_first_available_params(tag, attr, base_named):
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    from fontTools.ttLib import newTable
    import merge_fonts as mf

    def make_font(letter, named):
        font = TTFont()
        font.setGlyphOrder([".notdef", letter, letter + ".alt"])
        font["name"] = newTable("name")
        label = f'name "{letter} alternate";'
        params = (f"featureNames {{ {label} }};" if tag == "ss01" else
                  f"cvParameters {{ FeatUILabelNameID {{ {label} }}; }};")
        addOpenTypeFeaturesFromString(font, f"""
            feature {tag} {{
                {params if named else ""}
                sub {letter} by {letter}.alt;
            }} {tag};
        """)
        return font

    merged = make_font("a", base_named)
    sub = make_font("b", True)
    merged.setGlyphOrder(merged.getGlyphOrder() + ["b", "b.alt"])
    mf.merge_feature_tables(sub, None, merged)
    layout = merged["GSUB"].table
    index, = layout.ScriptList.ScriptRecord[0].Script.DefaultLangSys.FeatureIndex
    record = layout.FeatureList.FeatureRecord[index]
    assert record.Feature.LookupListIndex == [0, 1]
    assert getattr(record, "_lat_origin", False) == (not base_named)
    donor = merged if base_named else sub
    name_id = getattr(record.Feature.FeatureParams, attr)
    assert donor["name"].getDebugName(name_id) == ("a alternate" if base_named else "b alternate")


@pytest.mark.parametrize("table", ["GSUB", "GPOS"])
def test_one_feature_per_tag_in_each_language(table):
    layout = _merge_full()[table].table
    records = layout.FeatureList.FeatureRecord
    for sr in layout.ScriptList.ScriptRecord:
        languages = [sr.Script.DefaultLangSys]
        languages.extend(r.LangSys for r in sr.Script.LangSysRecord)
        for lang in languages:
            tags = [records[i].FeatureTag for i in lang.FeatureIndex]
            assert len(tags) == len(set(tags))
        if table == "GSUB" and sr.ScriptTag in ("DFLT", "grek", "cyrl"):
            indices = sr.Script.DefaultLangSys.FeatureIndex
            feature, = [records[i].Feature for i in indices
                        if records[i].FeatureTag == "ccmp"]
            with TTFont(EN_FULL) as sub:
                source = sub["GSUB"].table
                default = next(r.Script.DefaultLangSys for r in source.ScriptList.ScriptRecord
                               if r.ScriptTag == "DFLT")
                sub_feature, = [source.FeatureList.FeatureRecord[i].Feature
                                for i in default.FeatureIndex
                                if source.FeatureList.FeatureRecord[i].FeatureTag == "ccmp"]
                assert feature.LookupCount > sub_feature.LookupCount


def test_missing_base_classes_use_unicode_marks_and_sub_classes():
    from fontTools.fontBuilder import FontBuilder
    import merge_fonts as mf

    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder([".notdef", "a", "over", "spacing", "circle", "b", "accent"])
    builder.setupCharacterMap({
        0x61: "a", 0x0305: "over", 0x0903: "spacing", 0x20DD: "circle", 0x0301: "b",
    })
    merged = builder.font
    mf.merge_feature_tables(_font_with_mark("b", "accent"), None, merged)
    gdef = merged["GDEF"].table
    assert gdef.GlyphClassDef.classDefs == {
        "over": 3, "spacing": 3, "circle": 3, "b": 1, "accent": 3,
    }
    assert gdef.MarkAttachClassDef.classDefs == {"accent": 1}
    assert gdef.MarkGlyphSetsDef.Coverage[0].glyphs == ["accent"]


def _font_with_mark(letter, mark):
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString

    font = TTFont()
    font.setGlyphOrder([".notdef", letter, mark])
    addOpenTypeFeaturesFromString(font, f"""
        table GDEF {{ GlyphClassDef [{letter}], , [{mark}], ; }} GDEF;
        feature kern {{
            lookupflag MarkAttachmentType [{mark}];
            pos {letter} {letter} -20;
            lookupflag UseMarkFilteringSet [{mark}];
            pos {letter} {letter} -30;
        }} kern;
    """)
    return font


def test_dropped_mark_still_gets_a_distinct_attachment_type():
    import merge_fonts as mf

    merged = _font_with_mark("a", "accent")
    merged.setGlyphOrder([".notdef", "a", "accent", "b"])
    sub = _font_with_mark("b", "dropped")
    mf.merge_feature_tables(sub, None, merged, lat_glyph_names_override={"b"})
    base_type, _, sub_type, _ = merged["GPOS"].table.LookupList.Lookup
    assert base_type.LookupFlag == 0x100
    assert sub_type.LookupFlag == 0x200
    assert merged["GDEF"].table.MarkAttachClassDef.classDefs == {"accent": 1}


def test_no_empty_gdef_when_no_classes_survive():
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    import merge_fonts as mf

    merged = TTFont()
    merged.setGlyphOrder([".notdef", "a"])
    sub = TTFont()
    sub.setGlyphOrder([".notdef", "dropped"])
    addOpenTypeFeaturesFromString(sub, "table GDEF { GlyphClassDef , , [dropped], ; } GDEF;")
    mf.merge_feature_tables(sub, None, merged, lat_glyph_names_override=set())
    assert "GDEF" not in merged


def test_replaced_slot_uses_sub_glyph_and_attachment_classes():
    import merge_fonts as mf

    merged = _font_with_mark("a", "accent")
    sub = _font_with_mark("b", "accent")
    merged["GDEF"].table.GlyphClassDef.classDefs["accent"] = 1
    merged.setGlyphOrder([".notdef", "a", "accent", "b"])
    mf.merge_feature_tables(sub, None, merged, lat_glyph_names_override={"b", "accent"})
    gdef = merged["GDEF"].table
    base_type, _, sub_type, _ = merged["GPOS"].table.LookupList.Lookup
    assert base_type.LookupFlag == 0x100
    assert sub_type.LookupFlag == 0x200
    assert gdef.MarkAttachClassDef.classDefs["accent"] == sub_type.LookupFlag >> 8
    assert gdef.GlyphClassDef.classDefs["accent"] == 3


def test_gdef_remaps_marks_and_keeps_base_lookup_ids():
    import merge_fonts as mf

    merged = _font_with_mark("a", "accent")
    sub = _font_with_mark("b", "accent")
    merged.setGlyphOrder([".notdef", "a", "accent", "b", "accent.sub"])
    mf.merge_feature_tables(sub, None, merged, lat_name_map={"accent": "accent.sub"})
    gdef = merged["GDEF"].table
    assert gdef.GlyphClassDef.classDefs["accent.sub"] == 3
    assert gdef.MarkAttachClassDef.classDefs == {"accent": 1, "accent.sub": 2}
    assert [c.glyphs for c in gdef.MarkGlyphSetsDef.Coverage] == [["accent"], ["accent.sub"]]
    base_type, base_set, sub_type, sub_set = merged["GPOS"].table.LookupList.Lookup
    assert (base_type.LookupFlag, base_set.MarkFilteringSet) == (0x100, 0)
    assert (sub_type.LookupFlag, sub_set.MarkFilteringSet) == (0x200, 1)


def test_composites_keep_metric_inheritance_and_share_vertical_origin():
    from fontTools.ttLib.tables._g_l_y_f import USE_MY_METRICS

    font = _merge_full()
    glyf = font["glyf"]

    def origin(name):
        return getattr(glyf[name], "yMax", 0) + font["vmtx"][name][1]

    cmap = font.getBestCmap()
    for char, base in (("i", "ı"), ("é", "e")):
        name, ref = cmap[ord(char)], cmap[ord(base)]
        assert origin(name) == origin(ref)
        component, = [c for c in glyf[name].components if c.glyphName == ref]
        assert component.flags & USE_MY_METRICS

    # Horizontal discrepancies are outside vertical synthesis.
    import merge_fonts as mf
    name, ref = cmap[ord("i")], cmap[ord("ı")]
    advance, lsb = font["hmtx"][name]
    font["hmtx"][name] = advance + 1, lsb
    mf._synthesize_vertical_metrics(font, [name, ref])
    assert any(c.flags & USE_MY_METRICS for c in glyf[name].components)
