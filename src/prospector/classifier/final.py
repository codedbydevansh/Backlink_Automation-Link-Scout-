"""Final label and confidence.

Label:
- observed links: ratio >= dofollow_threshold -> dofollow; <= nofollow_threshold ->
  nofollow; in between -> mixed;
- no observed links: the stated policy (sponsored / ugc count as nofollow), else unknown.

Confidence:
- stated and observed agree with 10+ links -> 0.9 (fewer links -> 0.7);
- observed only -> 0.6;  stated only -> 0.4;  nothing -> 0.0;
- they disagree -> trust observed, 0.5, needs_review.
"""

from __future__ import annotations

from dataclasses import dataclass

from prospector.classifier.observed import ObservedResult
from prospector.classifier.stated import StatedResult
from prospector.config import ClassifierConfig
from prospector.storage.models import FinalLabel, StatedPolicy

AGREE_MIN_LINKS = 10
CONF_AGREE = 0.9
CONF_AGREE_FEW_LINKS = 0.7
CONF_OBSERVED_ONLY = 0.6
CONF_DISAGREE = 0.5
CONF_STATED_ONLY = 0.4
CONF_NOTHING = 0.0

_STATED_AS_LABEL = {
    StatedPolicy.DOFOLLOW: FinalLabel.DOFOLLOW,
    StatedPolicy.NOFOLLOW: FinalLabel.NOFOLLOW,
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

    def as_policy_fields(self) -> dict:
        """Columns of ``link_policies``."""
        return {
            "stated_policy": self.stated.policy,
            "stated_evidence": self.stated.evidence,
            "observed_dofollow": self.observed.dofollow,
            "observed_nofollow": self.observed.nofollow,
            "observed_ratio": self.observed.ratio,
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

    if observed.ratio is None:
        if stated_label is None:
            return Classification(
                stated, observed, FinalLabel.UNKNOWN, CONF_NOTHING, False,
                "no observed links and no stated policy",
            )  # fmt: skip
        return Classification(
            stated, observed, stated_label, CONF_STATED_ONLY, False,
            f"stated only ({stated.policy.value})",
        )  # fmt: skip

    label = label_from_ratio(observed.ratio, cfg)
    seen = f"{observed.dofollow}/{observed.total} body links dofollow"
    if stated_label is None:
        return Classification(
            stated, observed, label, CONF_OBSERVED_ONLY, False, f"observed only: {seen}"
        )
    if stated_label == label:
        conf = CONF_AGREE if observed.total >= AGREE_MIN_LINKS else CONF_AGREE_FEW_LINKS
        return Classification(
            stated, observed, label, conf, False, f"stated and observed agree: {seen}"
        )
    return Classification(
        stated, observed, label, CONF_DISAGREE, True,
        f"stated {stated.policy.value} but observed {label.value}: {seen}",
    )  # fmt: skip
