"""Final label and confidence.

Label:
- 3+ observed links: ratio >= dofollow_threshold -> dofollow; <= nofollow_threshold ->
  nofollow; in between -> mixed;
- fewer than 3 observed links count as "not observed": the stated policy (sponsored / ugc
  count as nofollow), else unknown.

"Links" are unique external domains per article (see ``observed.py``).

Confidence                       10+ links   3-9 links
- stated and observed agree         0.9        0.75
- observed only                     0.7        0.6
- they disagree (trust observed)    0.5        0.5     ``mixed`` always disagrees
- stated only                       0.4
- nothing                           0.0

needs_review: confidence below 0.6, or they disagree.
"""

from __future__ import annotations

from dataclasses import dataclass

from prospector.classifier.observed import ObservedResult
from prospector.classifier.stated import StatedResult
from prospector.config import ClassifierConfig
from prospector.storage.models import FinalLabel, StatedPolicy

MANY_LINKS = 10
CONF_AGREE = 0.9
CONF_AGREE_FEW_LINKS = 0.75
CONF_OBSERVED_ONLY = 0.7
CONF_OBSERVED_ONLY_FEW_LINKS = 0.6
CONF_DISAGREE = 0.5
CONF_STATED_ONLY = 0.4
CONF_NOTHING = 0.0
REVIEW_BELOW = 0.6

_STATED_AS_LABEL = {
    StatedPolicy.DOFOLLOW: FinalLabel.DOFOLLOW,
    StatedPolicy.NOFOLLOW: FinalLabel.NOFOLLOW,
    StatedPolicy.MIXED: FinalLabel.MIXED,
    StatedPolicy.SPONSORED: FinalLabel.NOFOLLOW,  # rel=sponsored passes no link equity
    StatedPolicy.UGC: FinalLabel.NOFOLLOW,
}


@dataclass(frozen=True)
class Classification:
    stated: StatedResult
    observed: ObservedResult
    label: FinalLabel
    confidence: float
    needs_review: bool
    reason: str
    stated_source_url: str | None = None  # page the stated evidence was read on

    def as_policy_fields(self) -> dict:
        """Columns of ``link_policies``."""
        return {
            "stated_policy": self.stated.policy,
            "stated_evidence": self.stated.evidence,
            "stated_source_url": self.stated_source_url if self.stated.evidence else None,
            "observed_dofollow": self.observed.dofollow,
            "observed_nofollow": self.observed.nofollow,
            "observed_ratio": self.observed.ratio,
            "guest_articles": self.observed.articles,
            "raw_dofollow": self.observed.raw_dofollow,
            "raw_nofollow": self.observed.raw_nofollow,
            "final_label": self.label,
            "confidence": self.confidence,
            "needs_review": self.needs_review,
        }


def label_from_ratio(ratio: float, cfg: ClassifierConfig) -> FinalLabel:
    if ratio >= cfg.dofollow_threshold:
        return FinalLabel.DOFOLLOW
    if ratio <= cfg.nofollow_threshold:
        return FinalLabel.NOFOLLOW
    return FinalLabel.MIXED


def classify(
    stated: StatedResult, observed: ObservedResult, cfg: ClassifierConfig | None = None
) -> Classification:
    cfg = cfg or ClassifierConfig()
    stated_label = _STATED_AS_LABEL.get(stated.policy)

    def result(label: FinalLabel, confidence: float, reason: str) -> Classification:
        review = confidence < REVIEW_BELOW
        return Classification(stated, observed, label, confidence, review, reason)

    if observed.ratio is None:
        seen = f"{observed.total} link(s) in guest articles, too few to judge"
        if stated_label is None:
            return result(FinalLabel.UNKNOWN, CONF_NOTHING, f"no stated policy; {seen}")
        return result(
            stated_label, CONF_STATED_ONLY, f"stated only ({stated.policy.value}); {seen}"
        )

    label = label_from_ratio(observed.ratio, cfg)
    seen = f"{observed.dofollow}/{observed.total} linked domains dofollow"
    many = observed.total >= MANY_LINKS
    if stated_label is None:
        conf = CONF_OBSERVED_ONLY if many else CONF_OBSERVED_ONLY_FEW_LINKS
        return result(label, conf, f"observed only: {seen}")
    if stated_label == label:
        conf = CONF_AGREE if many else CONF_AGREE_FEW_LINKS
        return result(label, conf, f"stated and observed agree: {seen}")
    return result(
        label, CONF_DISAGREE, f"stated {stated.policy.value} but observed {label.value}: {seen}"
    )
