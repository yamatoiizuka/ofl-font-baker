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
