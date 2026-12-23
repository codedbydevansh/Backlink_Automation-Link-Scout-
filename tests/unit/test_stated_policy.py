"""ACC-03, ACC-12: what a guidelines page says about links. All sentences are made up.

Reading a refusal, an explanation or a rule for other links as "dofollow" is the worst mistake
this program can make, so most of them are here."""

from __future__ import annotations

import pytest

from prospector.classifier.final import classify
from prospector.classifier.observed import ObservedResult
from prospector.classifier.stated import StatedResult, stated_policy
from prospector.storage.models import FinalLabel, StatedPolicy

D, N, M, S, U, X = (
    StatedPolicy.DOFOLLOW,
    StatedPolicy.NOFOLLOW,
    StatedPolicy.MIXED,
    StatedPolicy.SPONSORED,
    StatedPolicy.UGC,
    StatedPolicy.NOT_MENTIONED,
)

SENTENCES = [
    ("We no longer offer dofollow links.", N),
    ("Links are not nofollow.", D),
    ("We do not offer dofollow links.", N),
    ("We stopped giving dofollow links in 2024.", N),
    ("Dofollow links are not allowed.", N),
    ("We don't add nofollow to your links.", D),
    ("Please don't ask for dofollow links.", N),
    ("Requests for dofollow links will be rejected.", N),
    ("Dofollow links are only given to paying partners.", N),
    ("Instead of dofollow we use nofollow.", N),
    ("We used to give dofollow links.", N),
    ("Links in the bio are dofollow, links in the body are nofollow.", M),
    ("What is a dofollow link? A dofollow link passes authority.", X),
    ("A dofollow link passes link juice, a nofollow link does not.", X),
    ("Sponsored posts are marked as sponsored.", X),
    ("One dofollow link is $50.", D),
    ("We refuse to offer dofollow links", N),
    ("We hardly ever give dofollow links.", N),
    ("We change dofollow links to nofollow.", N),
    ("Dofollow vs nofollow: what is better?", X),
    ("In return you will get a high-quality do-follow link back to your blog.", D),
    ("Each accepted article earns one contextual dofollow backlink.", D),
    ("We offer do follow links to all our contributors.", D),
    ("Links: dofollow", D),
    ("Link type - Do-Follow", D),
    ("Your bio may include one dofollow link to your homepage.", D),
    ("You may include up to two do-follow links in the content.", D),
    ("Contributors get a permanent dofollow link, no strings attached.", D),
    ("Yes, all links are dofollow.", D),
    ("Do you offer dofollow links? Yes, we do.", D),
    ("Are links nofollow? No, they are dofollow.", D),
    ("There is no charge, and you receive a dofollow link.", D),
    ("We do not charge a fee and all links are dofollow.", D),
    ("Unlike most sites, we give dofollow links.", D),
    ("We don't accept spun articles, but you will get a dofollow link for good ones.", D),
    ("Free guest posts include one dofollow link in the author bio.", D),
    ("A dofollow link to your site is included in every guest post.", D),
    ("We will never change your dofollow link to nofollow.", D),
    ("Not only do you get exposure, you also get a dofollow link.", D),
    ("If you want a dofollow link, we can provide one for $50.", D),
    ("You are allowed one dofollow link; other links are nofollow.", D),
    ("Links back to your site are do-follow, affiliate links are nofollow.", D),
    ("Please note that all links are no-follow.", N),
    ("All links in guest posts will carry the nofollow attribute.", N),
    ("Links are set to nofollow by default.", N),
    ("We nofollow all external links.", N),
    ("External links will be nofollowed.", N),
    ("Our site uses no-follow links only.", N),
    ("Dofollow links are no longer available.", N),
    ("We don't sell or give away dofollow links.", N),
    ("We never provide dofollow or follow links.", N),
    ("Any dofollow links will be removed.", N),
    ("Dofollow links will be changed to nofollow.", N),
    ("Do not request dofollow links.", N),
    ("Do you offer dofollow links? No.", N),
    ("Can I get a dofollow link? Unfortunately not.", N),
    ("As of January 2025, links were switched to nofollow.", N),
    ("Dofollow links are reserved for our advertisers.", N),
    ("We cannot offer dofollow links to guest authors.", N),
    ("Links used to be dofollow.", N),
    ("Google asks us to make all links nofollow, so we do.", N),
    ("Author bio links are nofollow.", N),
    ("Neither the bio nor the article may contain dofollow links.", N),
    ("Your author bio gets a dofollow link, but links in the article are nofollow.", M),
    ("Contextual links are dofollow while bio links are nofollow.", M),
    ("Bio: dofollow. Body: nofollow.", M),
    ("We use a mix of dofollow and nofollow links.", M),
    ("Links can be either dofollow or nofollow.", M),
    ("Links in the article are nofollow and the link in your bio is dofollow.", M),
    ("The difference between dofollow and nofollow links matters for SEO.", X),
    ("Nofollow links tell Google not to pass authority.", X),
    ("Many blogs charge for dofollow links.", X),
    ("Looking for dofollow links?", X),
    ("If you are only after a dofollow link, please look elsewhere.", X),
    ("We may nofollow links at our discretion.", X),
    ("We reserve the right to add nofollow to any link.", X),
    ("Paid posts come with a dofollow link.", X),
    ("Sponsored content includes dofollow links and costs $200.", X),
    ("Affiliate links must be nofollow.", X),
    ("Comments are moderated and comment links are nofollow.", X),
    ('Links in guest posts are marked rel="sponsored".', S),
    ("All outbound links use rel=ugc.", U),
]


@pytest.mark.parametrize(("text", "policy"), SENTENCES)
def test_sentence(text, policy) -> None:
    result = stated_policy(text)
    assert result.policy == policy
    assert (result.evidence is None) == (policy == X)


@pytest.mark.parametrize(
    ("text", "policy"),
    [
        # general statement, then an exception
        ("All links are nofollow. You get one dofollow link in your bio.", M),
        ("All links are dofollow. Bio links are nofollow.", M),
        ("All links are dofollow. Links in the article are dofollow too.", D),
        # the page contradicts itself: not for a program to decide
        ("You get a dofollow link. All links on our blog are nofollow.", M),
        # the first sentence is noise, the second one counts
        ("Many sites offer dofollow links. We do not offer dofollow links.", N),
        ("Affiliate links are nofollow. Your links are dofollow.", D),
    ],
)
def test_several_sentences(text, policy) -> None:
    assert stated_policy(text).policy == policy


def test_a_mixed_policy_shows_both_sentences() -> None:
    result = stated_policy("Bio links are nofollow. We like cats. Body links are dofollow.")
    assert result.evidence == "Bio links are nofollow. … Body links are dofollow."


def test_mixed_policy_and_label() -> None:
    mixed = StatedResult(M, "x")
    assert classify(mixed, ObservedResult()).label == FinalLabel.MIXED
    agrees = classify(mixed, ObservedResult(6, 6, 3))
    assert agrees.label == FinalLabel.MIXED and agrees.confidence > 0.6
    assert classify(mixed, ObservedResult(12, 0, 3)).needs_review  # they disagree
