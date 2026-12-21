"""Link classifier: stated policy + observed links -> final label and confidence."""

from __future__ import annotations

from prospector.classifier.final import Classification, classify
from prospector.classifier.observed import ObservedResult, observed_policy
from prospector.classifier.stated import StatedResult, stated_policy
from prospector.config import ClassifierConfig


def classify_site(extraction, cfg: ClassifierConfig | None = None) -> Classification:
    """Classify a :class:`~prospector.extractors.site.SiteExtraction`."""
    text = extraction.guidelines.text if extraction.guidelines is not None else None
    return classify(stated_policy(text), observed_policy(extraction.articles), cfg)


__all__ = [
    "Classification",
    "ObservedResult",
    "StatedResult",
    "classify",
    "classify_site",
    "observed_policy",
    "stated_policy",
]
