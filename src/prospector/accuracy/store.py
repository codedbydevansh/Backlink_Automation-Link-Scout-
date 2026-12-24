"""Files of the answer key: the chosen sites, their split, the saved pages, the answers."""

from __future__ import annotations

import json
import os
import random
from dataclasses import asdict, dataclass, field
from pathlib import Path

from prospector.config import data_dir

LABELS = ("dofollow", "nofollow", "mixed", "unknown")
PRICES = ("free", "paid", "not_stated")
IMPROVE, LOCKED = "improve", "locked"
NO_PAGE = "none"


@dataclass
class Answer:
    """What a person found on a site."""

    label: str  # one of LABELS
    guest_page: str  # address of the real "write for us" page, or NO_PAGE
    pricing: str  # one of PRICES
    email: str = ""  # correct contact address; empty: there is none
    note: str = ""

    def problem(self) -> str | None:
        if self.label not in LABELS:
            return "Please choose what happens to the links."
        if self.guest_page != NO_PAGE and not self.guest_page.startswith(("http://", "https://")):
            return "Please choose the guest-post page, or give its full address (https://...)."
        if self.pricing not in PRICES:
            return "Please choose the price."
        if self.email and ("@" not in self.email or " " in self.email.strip()):
            return "This does not look like an e-mail address."
        return None


@dataclass
class Key:
    """The answer key in one folder."""

    folder: Path
    seed: int = 0
    split: dict[str, str] = field(default_factory=dict)  # domain -> IMPROVE or LOCKED, in order
    answers: dict[str, Answer] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)  # a person could not tell

    @classmethod
    def load(cls, folder: Path | None = None) -> Key:
        folder = folder or data_dir() / "accuracy"
        key = cls(folder)
        if (path := folder / "sites.json").exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            key.seed, key.split = saved["seed"], saved["split"]
        if (path := folder / "answers.json").exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            key.answers = {d: Answer(**a) for d, a in saved["answers"].items()}
            key.skipped = saved["skipped"]
        return key

    @property
    def domains(self) -> list[str]:
        return list(self.split)

    def choose(self, domains: list[str], seed: int) -> None:
        """Fix the sites and split them once, by chance. Never call it again for these sites."""
        if self.split:
            raise ValueError("The sites are chosen already; a second split would mix them up.")
        order = sorted(domains)
        random.Random(seed).shuffle(order)
        half = len(order) // 2
        parts = {d: IMPROVE if i < half else LOCKED for i, d in enumerate(order)}
        random.Random(seed + 1).shuffle(order)  # so that the order says nothing about the part
        self.seed, self.split = seed, {d: parts[d] for d in order}
        _write(self.folder / "sites.json", {"seed": seed, "split": self.split})

    def save_answer(self, domain: str, answer: Answer | None) -> None:
        """``None``: skipped by the person."""
        if domain not in self.split:
            raise KeyError(domain)
        self.answers.pop(domain, None)
        self.skipped = [d for d in self.skipped if d != domain]
        if answer is None:
            self.skipped.append(domain)
        else:
            self.answers[domain] = answer
        answers = {d: asdict(a) for d, a in self.answers.items()}
        _write(self.folder / "answers.json", {"answers": answers, "skipped": self.skipped})

    def answered(self, part: str) -> dict[str, Answer]:
        return {
            d: self.answers[d] for d in self.split if self.split[d] == part and d in self.answers
        }

    def pages(self, domain: str) -> Path:
        if domain not in self.split:
            raise KeyError(domain)
        return self.folder / "pages" / domain


def _write(path: Path, data: dict) -> None:
    """All or nothing: a crash must not cost an evening of answers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)
