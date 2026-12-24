"""How accurate are the labels? Measured against answers that a person gave.

``prospector label --prepare`` picks sites and saves a copy of their pages, ``prospector label``
shows them to a person one by one, without the workflow's own answer, and
``prospector evaluate`` compares. Everything lives in ``data/accuracy`` and never in git: the
saved pages belong to other people.
"""
