"""Link classifier: stated policy + observed links -> final label and confidence."""

from __future__ import annotations

from dataclasses import replace

from prospector.classifier.final import Classification, classify
from prospector.classifier.observed import ObservedResult, observed_policy
from prospector.classifier.stated import StatedResult, stated_policy
from prospector.config import ClassifierConfig


def classify_site(extraction, cfg: ClassifierConfig | None = None) -> Classification:
    """Classify a :class:`~prospector.extractors.site.SiteExtraction`."""
    page = extraction.guidelines
    stated = stated_policy(page.text if page is not None else None)
    result = classify(stated, observed_policy(extraction.articles), cfg)
    return replace(result, stated_source_url=page.url if page is not None else None)


__all__ = [
    "Classification",
    "ObservedResult",
    "StatedResult",
    "classify",
    "classify_site",
    "observed_policy",
    "stated_policy",
]
