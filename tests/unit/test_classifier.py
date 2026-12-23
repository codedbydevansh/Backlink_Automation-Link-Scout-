"""Link classifier: stated policy, observed policy, final label + confidence (every branch)."""

from pathlib import Path

import pytest

from prospector.classifier import classify_site
from prospector.classifier.final import classify, label_from_ratio
from prospector.classifier.observed import (
    ObservedResult,
    observed_from_counts,
    observed_policy,
)
from prospector.classifier.stated import StatedResult, stated_policy
from prospector.config import ClassifierConfig
from prospector.extractors.articles import ArticleData, OutboundLink, extract_article
from prospector.extractors.guest_signs import GuestSign
from prospector.extractors.guidelines import extract_guidelines
from prospector.extractors.site import SiteExtraction
from prospector.extractors.site_info import SiteInfo
from prospector.storage.models import FinalLabel, StatedPolicy

FIX = Path(__file__).resolve().parents[1] / "fixtures"
D, N, S, U, NM = (
    StatedPolicy.DOFOLLOW,
    StatedPolicy.NOFOLLOW,
    StatedPolicy.SPONSORED,
    StatedPolicy.UGC,
    StatedPolicy.NOT_MENTIONED,
)

# ------------------------------------------------------------------ stated


@pytest.mark.parametrize(
    ("text", "policy"),
    [
        # affirmative
        ("We allow one dofollow link to your website in the author bio.", D),
        ("You get 2 do-follow backlinks.", D),
        ("All links are Do Follow links.", D),
        ("All outbound links are nofollow.", N),
        ("Links will be no-follow.", N),
        ("We add a no follow attribute to every link.", N),
        ('Links in guest posts get rel="sponsored".', S),
        ("Your links are marked as sponsored.", S),
        ("All your links carry the UGC attribute.", U),
        # rules for other links say nothing about a guest author's
        ('Commercial links get rel="sponsored".', NM),
        ("Paid links are marked as sponsored.", NM),
        ("Comment links carry the UGC attribute.", NM),
        # negation
        ("We do not provide dofollow links.", N),
        ("We don't give any do-follow backlinks.", N),
        ("No dofollow links, sorry.", N),
        ("Dofollow links are not provided.", N),
        ("We never use nofollow on author links.", D),
        ("Your link won't be nofollow.", D),
        # bio and body differ
        ("One dofollow link in the bio. Links in the body are nofollow.", StatedPolicy.MIXED),
        ("Body links are nofollow. You get one dofollow bio link.", StatedPolicy.MIXED),
        ("All links are nofollow. Sponsored links are marked sponsored.", N),
        # ordinary English and pricing talk are not link policy
        ("Please do follow our formatting rules.", NM),
        ("Sponsored posts are available for $150.", NM),
        ("We accept guest posts on SEO and PPC.", NM),
        ("", NM),
    ],
)
def test_stated_policy(text, policy) -> None:
    result = stated_policy(text)
    assert result.policy == policy
    if policy == NM:
        assert result.evidence is None
    else:
        assert result.evidence
        assert all(e in text for e in result.evidence.split(" … "))  # the exact sentences


def test_stated_evidence_is_the_deciding_sentence() -> None:
    text = "Write 1,000 words. Sponsored links are nofollow. You get one dofollow bio link."
    assert stated_policy(text) == StatedResult(D, "You get one dofollow bio link.")
    assert stated_policy(None) == StatedResult(NM)


# ---------------------------------------------------------------- observed


def _article(*links: tuple[str, list[str], str], meta=False, header=False) -> ArticleData:
    return ArticleData(
        url="https://s.com/a/",
        links=[OutboundLink(u, rel, "", zone) for u, rel, zone in links],
        meta_nofollow=meta,
        header_nofollow=header,
        guest_sign=GuestSign.CATEGORY,
    )


def test_observed_counts_body_and_bio_only() -> None:
    art = _article(
        ("https://a.com/", [], "body"),
        ("https://b.com/", ["nofollow"], "body"),
        ("https://c.com/", ["sponsored"], "body"),
        ("https://d.com/", ["ugc"], "body"),
        ("https://e.com/", ["noopener", "noreferrer"], "bio"),  # still followed
        ("https://nav.com/", [], "nav"),
        ("https://foot.com/", [], "footer"),
        ("https://side.com/", [], "sidebar"),
        ("https://twitter.com/x", [], "social"),
        ("https://comment.com/", ["ugc"], "comments"),
        ("https://hdr.com/", [], "header"),
    )
    obs = observed_policy([art])
    assert (obs.dofollow, obs.nofollow, obs.total, obs.articles) == (2, 3, 5, 1)
    assert obs.ratio == pytest.approx(0.4)


def test_domain_counts_once_per_article_followed_if_any() -> None:
    art = _article(
        ("https://a.com/", ["nofollow"], "body"),
        ("https://a.com/", [], "body"),
        ("https://b.com/", ["nofollow"], "body"),
        ("https://b.com/", ["nofollow"], "bio"),
    )
    assert art.domain_counts({"body", "bio"}) == (2, 1, 1)
    assert art.counts({"body", "bio"}) == (4, 1, 3)  # raw: every link


def test_one_article_with_many_links_cannot_decide_the_label() -> None:
    spam = _article(*[(f"https://shop.partner.com/p{i}", [], "body") for i in range(20)])
    others = [_article((f"https://site{i}.com/", ["nofollow"], "body")) for i in range(4)]
    obs = observed_policy([spam, *others])
    assert (obs.dofollow, obs.nofollow) == (1, 4)
    assert (obs.raw_dofollow, obs.raw_nofollow) == (20, 4)
    assert classify(StatedResult(NM), obs).label == FinalLabel.NOFOLLOW  # raw would say dofollow


def test_private_suffix_sites_are_different_domains() -> None:
    art = _article(
        ("https://a.blogspot.com/x", [], "body"), ("https://b.blogspot.com/y", [], "body")
    )
    assert art.domain_counts() == (2, 2, 0)


@pytest.mark.parametrize(("meta", "header"), [(True, False), (False, True)])
def test_page_level_nofollow_makes_every_link_nofollow(meta, header) -> None:
    art = _article(("https://a.com/", [], "body"), ("https://b.com/", [], "bio"), meta=meta,
                   header=header)  # fmt: skip
    obs = observed_policy([art])
    assert (obs.dofollow, obs.nofollow) == (0, 2)


def test_observed_across_articles_and_from_rows() -> None:
    arts = [
        _article(("https://a.com/", [], "body")),
        _article(("https://b.com/", ["nofollow"], "body")),
        _article(("https://nav.com/", [], "nav")),  # no counted links
    ]
    obs = observed_policy(arts)
    assert (obs.dofollow, obs.nofollow, obs.articles) == (1, 1, 2)
    same = observed_from_counts([(1, 0), (0, 1), (0, 0)])
    assert (same.dofollow, same.nofollow, same.articles) == (1, 1, 2)
    assert observed_policy([]).ratio is None


def test_observed_on_fixture_article() -> None:
    html = (FIX / "extract" / "article_zones.html").read_text(encoding="utf-8")
    obs = observed_policy([extract_article("https://ledgerlabs.io/a/", html, "ledgerlabs.io")])
    # investopedia + samlee-cpa followed; quickbooks (sponsored) + xero (ugc) not
    assert (obs.dofollow, obs.nofollow) == (2, 2)


# -------------------------------------------------------------------- final


@pytest.mark.parametrize(
    ("ratio", "label"),
    [
        (1.0, FinalLabel.DOFOLLOW),
        (0.8, FinalLabel.DOFOLLOW),  # boundary is inclusive
        (0.79, FinalLabel.MIXED),
        (0.5, FinalLabel.MIXED),
        (0.21, FinalLabel.MIXED),
        (0.2, FinalLabel.NOFOLLOW),  # inclusive
        (0.0, FinalLabel.NOFOLLOW),
    ],
)
def test_label_from_ratio(ratio, label) -> None:
    assert label_from_ratio(ratio, ClassifierConfig()) == label


def test_thresholds_come_from_config() -> None:
    cfg = ClassifierConfig(dofollow_threshold=0.95, nofollow_threshold=0.05)
    assert label_from_ratio(0.9, cfg) == FinalLabel.MIXED
    assert classify(StatedResult(NM), ObservedResult(9, 1), cfg).label == FinalLabel.MIXED
    assert classify(StatedResult(NM), ObservedResult(9, 1)).label == FinalLabel.DOFOLLOW


def _obs(do: int, no: int) -> ObservedResult:
    return ObservedResult(do, no, 3 if do + no else 0)  # from three articles


@pytest.mark.parametrize(
    ("stated", "observed", "label", "confidence", "review"),
    [
        # agree, 10+ links
        (D, _obs(10, 0), FinalLabel.DOFOLLOW, 0.9, False),
        (N, _obs(1, 11), FinalLabel.NOFOLLOW, 0.9, False),
        (S, _obs(0, 12), FinalLabel.NOFOLLOW, 0.9, False),  # sponsored == nofollow
        (U, _obs(0, 10), FinalLabel.NOFOLLOW, 0.9, False),
        # agree, fewer than 10 links
        (D, _obs(4, 0), FinalLabel.DOFOLLOW, 0.75, False),
        (N, _obs(0, 9), FinalLabel.NOFOLLOW, 0.75, False),
        (D, _obs(3, 0), FinalLabel.DOFOLLOW, 0.75, False),  # 3 is enough
        # observed only
        (NM, _obs(8, 2), FinalLabel.DOFOLLOW, 0.7, False),
        (NM, _obs(5, 5), FinalLabel.MIXED, 0.7, False),
        (NM, _obs(0, 9), FinalLabel.NOFOLLOW, 0.6, False),
        (NM, _obs(3, 0), FinalLabel.DOFOLLOW, 0.6, False),
        # stated only
        (D, _obs(0, 0), FinalLabel.DOFOLLOW, 0.4, True),
        (N, _obs(0, 0), FinalLabel.NOFOLLOW, 0.4, True),
        (S, _obs(0, 0), FinalLabel.NOFOLLOW, 0.4, True),
        # fewer than 3 links: treated as not observed, even when they contradict
        (D, _obs(0, 2), FinalLabel.DOFOLLOW, 0.4, True),
        (NM, _obs(2, 0), FinalLabel.UNKNOWN, 0.0, True),
        # nothing
        (NM, _obs(0, 0), FinalLabel.UNKNOWN, 0.0, True),
        # disagree: trust observed, 0.5, review
        (D, _obs(0, 12), FinalLabel.NOFOLLOW, 0.5, True),
        (N, _obs(12, 0), FinalLabel.DOFOLLOW, 0.5, True),
        (D, _obs(5, 5), FinalLabel.MIXED, 0.5, True),
        (S, _obs(3, 0), FinalLabel.DOFOLLOW, 0.5, True),
    ],
)
def test_final_label_and_confidence(stated, observed, label, confidence, review) -> None:
    c = classify(StatedResult(stated, "evidence" if stated != NM else None), observed)
    assert (c.label, c.confidence, c.needs_review) == (label, confidence, review)
    assert c.reason


def test_policy_fields() -> None:
    c = classify(StatedResult(D, "One dofollow link."), _obs(3, 1))
    assert c.as_policy_fields() == {
        "stated_policy": D,
        "stated_evidence": "One dofollow link.",
        "stated_source_url": None,
        "observed_dofollow": 3,
        "observed_nofollow": 1,
        "observed_ratio": 0.75,
        "guest_articles": 3,
        "bio_dofollow": 0,
        "bio_nofollow": 0,
        "body_dofollow": 0,
        "body_nofollow": 0,
        "newest_article": None,
        "weak_evidence": None,
        "raw_dofollow": 0,
        "raw_nofollow": 0,
        "final_label": FinalLabel.MIXED,
        "confidence": 0.5,
        "needs_review": True,
    }


def test_classify_site_uses_guidelines_text_and_articles() -> None:
    page = (FIX / "site" / "write-for-us.html").read_text(encoding="utf-8")
    guidelines = extract_guidelines("https://examplesite.com/write-for-us/", page)
    links = [(f"https://site{i}.com/", [], "body") for i in range(3)]
    ex = SiteExtraction(SiteInfo(), guidelines, [], [_article(*links), _article(*links)])
    c = classify_site(ex)
    assert c.stated.policy == D
    assert c.stated.evidence == "We allow one dofollow link to your website in the author bio."
    assert (c.label, c.confidence) == (FinalLabel.DOFOLLOW, 0.75)

    no_guidelines = classify_site(SiteExtraction(SiteInfo()))
    assert (no_guidelines.label, no_guidelines.stated.policy) == (FinalLabel.UNKNOWN, NM)


@pytest.mark.parametrize(
    ("text", "policy"),
    [
        ("We do not offer dofollow links.", N),
        ("There are no nofollow links on our blog.", D),
        ("NOFOLLOW links only.", N),
        ("Not only do we offer dofollow links, we also share your post.", D),
        ("Dofollow links: no.", N),
        ("Dofollow links cannot be provided.", N),
        ("Dofollow links will not be added.", N),
        ("No more than one dofollow link per article.", D),
        ("You can't include more than 2 do-follow links.", D),
        ("Do you offer dofollow links?", NM),  # a question states nothing
        ("Do you offer dofollow links? No, all links carry a tag.", N),
        ("Do you offer dofollow links? Yes, one per post.", D),
        ("Are links nofollow? No.", D),
    ],
)
def test_stated_policy_wording(text, policy) -> None:
    assert stated_policy(text).policy == policy


@pytest.mark.parametrize(
    ("text", "policy"),
    [
        ("Anyone charging you £50 for a “dofollow” is selling links.", NM),
        ("Most sites only give nofollow links.", NM),
        ("Unlike other blogs, we give one dofollow link.", D),
    ],
)
def test_statements_about_others_are_not_the_sites_policy(text, policy) -> None:
    assert stated_policy(text).policy == policy
