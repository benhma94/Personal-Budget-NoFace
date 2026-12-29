"""Local, explainable category guesses with a confidence score.

Learns from transactions the owner has already reviewed (confirmed or
posted) and never sends anything off the machine: training is a pass over
the local SQLite rows each time guesses are refreshed, which takes
milliseconds for a personal ledger.

A guess comes from the first source that applies, in this order:

1. **History**: past reviewed rows from the same merchant. Each past row
   votes for its category, weighted by how close its amount is, whether it
   came from the same account, whether it was a refund or a purchase, how
   near its day of the month is, and how recent it is. This is what lets
   one merchant split by amount (a small online order is Shopping, a large
   one is something else).
2. **Rule**: a merchant rule (learned or typed in on the Rules tab) when
   the merchant has fewer than two reviewed rows.
3. **Model**: a naive Bayes model over description words, account, amount
   size, refund-or-purchase and day of month, for merchants never seen.

Confidence is a probability-like score from 0 to 1. It is shrunk toward
zero when the evidence is thin, so one past row never reads as certain.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable

from . import rules as rules_mod

# Confidence at or above this is "high": the review queue offers these for
# one-click acceptance. The UI can lower the bar to MEDIUM.
HIGH_CONFIDENCE = 0.85
MEDIUM_CONFIDENCE = 0.70

# A model guess for a never-seen merchant is capped below HIGH so it is
# never bulk-accepted without a look.
_MODEL_CAP = 0.80
# A rule with no reviewed history behind it (e.g. a seed rule).
_RULE_ONLY_CONFIDENCE = 0.75
# History needs this many reviewed rows of a merchant to outrank its rule.
_HISTORY_MIN_ROWS = 2
_RECENCY_HALF_LIFE_DAYS = 365.0

_WORD = re.compile(r"[a-z][a-z'&]+")
_DIGITS = re.compile(r"\d+")
_SPACES = re.compile(r"\s+")


@dataclass(frozen=True)
class Prediction:
    category: str
    note: str
    confidence: float
    source: str  # "history" | "rule" | "model"
    reason: str
    rule_id: int | None = None


def merchant_key(description: str) -> str:
    """Normalised merchant used to group history: the learned-rule pattern,
    case-folded, with any remaining digits and the text after a `*` (order
    references such as "ONLINE STORE*AB12") removed."""
    text = rules_mod.merchant_pattern(description).casefold()
    text = text.split("*", 1)[0]
    text = _DIGITS.sub(" ", text).replace("#", " ")
    return _SPACES.sub(" ", text).strip()


def _words(description: str) -> list[str]:
    text = description.casefold().split("*", 1)[0]
    return [w for w in _WORD.findall(text) if len(w) >= 3]


def _amount_bucket(amount: float) -> int:
    return int(math.floor(math.log10(abs(amount) + 1.0) * 2))  # half-decade buckets


def _day(txn_date: str) -> int | None:
    try:
        return date.fromisoformat(txn_date[:10]).day
    except (TypeError, ValueError):
        return None


def _features(description: str, amount: float, account: str, txn_date: str) -> list[str]:
    feats = [f"w:{w}" for w in _words(description)]
    feats.append(f"acct:{account}")
    feats.append("sign:in" if amount > 0 else "sign:out")
    feats.append(f"amt:{_amount_bucket(amount)}")
    day = _day(txn_date)
    if day is not None:
        feats.append(f"dom:{min((day - 1) // 7, 3)}")
    return feats


def _amount_similarity(a: float, b: float) -> float:
    """1.0 for equal magnitudes, falling off with the ratio between them
    (half weight at about a 1.6x difference, a tenth at about 4x)."""
    gap = abs(math.log(abs(a) + 1.0) - math.log(abs(b) + 1.0))
    return math.exp(-1.5 * gap * gap)


def _day_similarity(a: int | None, b: int | None) -> float:
    if a is None or b is None:
        return 1.0
    gap = min(abs(a - b), 31 - abs(a - b))
    return 1.0 if gap <= 3 else 0.85


def _recency(row_date: str, today: date) -> float:
    try:
        age = (today - date.fromisoformat(row_date[:10])).days
    except (TypeError, ValueError):
        return 1.0
    return 0.5 ** (max(age, 0) / _RECENCY_HALF_LIFE_DAYS)


@dataclass
class _Example:
    description: str
    amount: float
    account: str
    txn_date: str
    category: str
    note: str


@dataclass
class Categorizer:
    """Trained state. Build with `Categorizer.train(rows)`."""

    by_merchant: dict[str, list[_Example]] = field(default_factory=dict)
    class_counts: Counter = field(default_factory=Counter)
    feature_counts: dict[str, Counter] = field(default_factory=dict)
    feature_totals: Counter = field(default_factory=Counter)
    vocabulary: set[str] = field(default_factory=set)
    today: date = field(default_factory=date.today)

    @property
    def size(self) -> int:
        return sum(self.class_counts.values())

    @classmethod
    def train(cls, rows: Iterable[dict[str, Any]], today: date | None = None) -> "Categorizer":
        """Learn from reviewed rows: each needs description, amount, account,
        txn_date and a category. Rows without a category are skipped."""
        model = cls(today=today or date.today())
        by_merchant: dict[str, list[_Example]] = defaultdict(list)
        feature_counts: dict[str, Counter] = defaultdict(Counter)
        for row in rows:
            category = row.get("category")
            if not category:
                continue
            example = _Example(
                description=row["description"], amount=float(row["amount"]),
                account=row["account"], txn_date=row["txn_date"],
                category=category, note=row.get("note") or "",
            )
            by_merchant[merchant_key(example.description)].append(example)
            model.class_counts[category] += 1
            for feat in _features(example.description, example.amount, example.account, example.txn_date):
                feature_counts[category][feat] += 1
                model.feature_totals[category] += 1
                model.vocabulary.add(feat)
        model.by_merchant = dict(by_merchant)
        model.feature_counts = dict(feature_counts)
        return model

    # ------------------------------------------------------------------

    def predict(
        self,
        description: str,
        amount: float,
        account: str,
        txn_date: str,
        rules: list[dict[str, Any]] | None = None,
    ) -> Prediction | None:
        rule = rules_mod.suggest(description, rules) if rules else None
        history = self._from_history(description, amount, account, txn_date)
        if history is not None:
            prediction, rows = history
            if rows >= _HISTORY_MIN_ROWS or rule is None:
                if rule is not None and rule.category == prediction.category:
                    boosted = round(min(0.99, prediction.confidence + 0.05), 3)
                    return Prediction(prediction.category, prediction.note, boosted,
                                      prediction.source, prediction.reason + "; rule agrees", rule.rule_id)
                return prediction
        if rule is not None:
            confidence = _RULE_ONLY_CONFIDENCE
            reason = f'Rule "{_rule_pattern(rules, rule.rule_id)}"'
            if history is not None and history[0].category == rule.category:
                confidence = max(confidence, history[0].confidence + 0.05)
                reason += "; 1 past match agrees"
            elif history is not None:
                confidence = 0.55
                reason += f"; 1 past match was {history[0].category}"
            return Prediction(rule.category, rule.note, round(min(confidence, 0.99), 3),
                              "rule", reason, rule.rule_id)
        return self._from_model(description, amount, account, txn_date)

    def ranked(
        self,
        description: str,
        amount: float,
        account: str,
        txn_date: str,
        rules: list[dict[str, Any]] | None = None,
        limit: int = 9,
    ) -> list[dict[str, Any]]:
        """Up to `limit` categories for one row, best first, for picking by
        number in keyboard review. The first is the row's guess (the same
        answer `predict` gives), then the merchant's other past categories by
        vote, the matching rule, the word model's next best, and last the
        categories used most often. Each entry is {category, source,
        confidence}; only the guess carries a confidence."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add(category: str | None, source: str, confidence: float | None = None) -> None:
            if category and category not in seen and len(out) < limit:
                seen.add(category)
                out.append({"category": category, "source": source, "confidence": confidence})

        guess = self.predict(description, amount, account, txn_date, rules)
        if guess is not None:
            add(guess.category, guess.source, guess.confidence)
        weights, _notes = self._history_weights(description, amount, account, txn_date)
        for category, _w in weights.most_common():
            add(category, "history")
        rule = rules_mod.suggest(description, rules) if rules else None
        if rule is not None:
            add(rule.category, "rule")
        for category in self._model_order(description, amount, account, txn_date):
            add(category, "model")
        for category, _n in self.class_counts.most_common():
            add(category, "common")
        return out

    def _history_weights(
        self, description: str, amount: float, account: str, txn_date: str
    ) -> tuple[Counter, dict[str, Counter]]:
        """Each past category's vote for this row, and the notes behind it."""
        weights: Counter = Counter()
        notes: dict[str, Counter] = defaultdict(Counter)
        day = _day(txn_date)
        for ex in self.by_merchant.get(merchant_key(description), []):
            w = _amount_similarity(amount, ex.amount)
            w *= 1.0 if ex.account == account else 0.6
            w *= 1.0 if (ex.amount > 0) == (amount > 0) else 0.25
            w *= _day_similarity(day, _day(ex.txn_date))
            w *= _recency(ex.txn_date, self.today)
            weights[ex.category] += w
            notes[ex.category][ex.note] += w
        return weights, notes

    def _model_order(self, description: str, amount: float, account: str, txn_date: str) -> list[str]:
        """Categories by the word model's score, best first; empty when the
        model has nothing to go on (fewer than two categories, or no word of
        the description seen before)."""
        if len(self.class_counts) < 2:
            return []
        feats = _features(description, amount, account, txn_date)
        if not any(f in self.vocabulary for f in feats if f.startswith("w:")):
            return []
        scores = self._log_scores(feats)
        return sorted(scores, key=lambda c: (-scores[c], c))

    def _log_scores(self, feats: list[str]) -> dict[str, float]:
        total = self.size
        vocab = len(self.vocabulary) + 1
        log_scores: dict[str, float] = {}
        for category, count in self.class_counts.items():
            score = math.log(count / total)
            denom = self.feature_totals[category] + vocab
            counts = self.feature_counts[category]
            for feat in feats:
                # Words carry the merchant; weigh them above the context features.
                weight = 1.0 if feat.startswith("w:") else 0.5
                score += weight * math.log((counts[feat] + 1) / denom)
            log_scores[category] = score
        return log_scores

    def _from_history(
        self, description: str, amount: float, account: str, txn_date: str
    ) -> tuple[Prediction, int] | None:
        examples = self.by_merchant.get(merchant_key(description))
        if not examples:
            return None
        weights, notes = self._history_weights(description, amount, account, txn_date)
        total = sum(weights.values())
        if total <= 0:
            return None
        category, top = weights.most_common(1)[0]
        share = top / total
        n = len(examples)
        # Shrink by sample size: 1 row -> x0.67, 3 -> x0.8, 10 -> x0.92.
        confidence = share * (n + 1) / (n + 2)
        agree = sum(1 for ex in examples if ex.category == category)
        reason = f"{agree} of {n} past {'match' if n == 1 else 'matches'} → {category}"
        if agree < n:
            reason += "; closest amounts weigh most"
        note = notes[category].most_common(1)[0][0]
        return Prediction(category, note, round(confidence, 3), "history", reason), n

    def _from_model(self, description: str, amount: float, account: str, txn_date: str) -> Prediction | None:
        if len(self.class_counts) < 2:
            return None
        feats = _features(description, amount, account, txn_date)
        words = [f for f in feats if f.startswith("w:")]
        if not words or not any(w in self.vocabulary for w in words):
            return None  # nothing it recognises beyond account/amount: no guess
        log_scores = self._log_scores(feats)
        peak = max(log_scores.values())
        exp = {c: math.exp(s - peak) for c, s in log_scores.items()}
        norm = sum(exp.values())
        category = max(exp, key=exp.get)
        probability = exp[category] / norm
        known = [w[2:] for w in words if w in self.feature_counts.get(category, {})]
        support = sum(self.feature_counts[category][f"w:{w}"] for w in known)
        confidence = min(_MODEL_CAP, probability * support / (support + 2))
        if not known:
            return None
        reason = "Similar to past " + category + " rows (" + ", ".join(f'"{w}"' for w in known[:3]) + ")"
        return Prediction(category, "", round(confidence, 3), "model", reason)


def _rule_pattern(rules: list[dict[str, Any]] | None, rule_id: int) -> str:
    for rule in rules or []:
        if rule["id"] == rule_id:
            return rule["pattern"]
    return ""


def training_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reviewed bank rows worth learning from: confirmed or posted, with a
    category, and imported (month-close adjustments are generated, not
    reviewed)."""
    return [
        row for row in rows
        if row.get("status") in ("categorized", "posted")
        and row.get("category")
        and row.get("origin", "csv") != "month_close"
    ]
