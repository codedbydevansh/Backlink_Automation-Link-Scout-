from prospector.discovery.query_builder import build_queries, footprint_slug


def test_variants_for_one_pair() -> None:
    specs = build_queries(["ai services"], ["write for us"])
    assert [s.query for s in specs] == [
        '"write for us" ai services',
        'intitle:"write for us" ai services',
        "inurl:write-for-us ai services",
    ]
    assert {s.niche for s in specs} == {"ai services"}
    assert [s.variant for s in specs] == ["phrase", "intitle", "inurl"]


def test_cartesian_product_and_order() -> None:
    niches = ["ai services", "digital marketing", "web development"]
    footprints = ["write for us", "guest post", "contribute"]
    specs = build_queries(niches, footprints)
    assert len(specs) == 3 * 3 * 3
    assert specs[0].niche == "ai services" and specs[-1].niche == "web development"


def test_cleaning_and_dedup() -> None:
    specs = build_queries(
        ["  digital   marketing ", "", "Digital Marketing"],
        ['"Write for us"', "write for us", "  "],
    )
    queries = [s.query for s in specs]
    assert queries == [
        '"Write for us" digital marketing',
        'intitle:"Write for us" digital marketing',
        "inurl:write-for-us digital marketing",
    ]


def test_variant_subset() -> None:
    specs = build_queries(["seo"], ["guest post"], variants=("inurl",))
    assert [s.query for s in specs] == ["inurl:guest-post seo"]


def test_footprint_slug() -> None:
    assert footprint_slug("Guest Author Guidelines") == "guest-author-guidelines"
    assert footprint_slug("submit an article!") == "submit-an-article"
