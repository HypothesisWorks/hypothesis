# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Adaptive fuzzing for property-based tests using Hypothesis."""

import math
from collections import Counter, defaultdict
from collections.abc import Iterator, Set
from dataclasses import dataclass
from random import Random
from typing import TYPE_CHECKING

from hypothesis.extra.hypofuzz.database import (
    ChoicesT,
    FailureState,
    HypofuzzDatabase,
    Observation,
)
from hypothesis.internal.conjecture.choice import (
    ChoiceNode,
    ChoicesHolesT,
    ChoiceT,
    choices_key,
)
from hypothesis.internal.conjecture.data import (
    Spans,
    Status,
)
from hypothesis.internal.conjecture.mutators import (
    duplicate_span,
    edit_sequence,
    edit_string,
    nudge_choices,
    randomize_span,
    replace_span,
)
from hypothesis.internal.conjecture.shrinker import sort_key
from hypothesis.internal.escalation import InterestingOrigin
from hypothesis.internal.observability import TestCaseObservation

if TYPE_CHECKING:
    from typing import TypeAlias

NodesT: "TypeAlias" = tuple[ChoiceNode, ...]
# (start, end) where start = end = (filename, line, column)
Branch: "TypeAlias" = tuple[tuple[str, int, int], tuple[str, int, int]]
# Branch | event | target (use NewType for the latter two? they're both strings)
Behavior: "TypeAlias" = Branch | str
Fingerprint: "TypeAlias" = Set[Behavior]


class Choices:
    """
    A wrapper around e.g. data.choices, suitable for hash-based comparisons as
    in sets or dict keys.
    """

    def __init__(self, choices: ChoicesT) -> None:
        self.choices = choices

    def __hash__(self) -> int:
        return hash(choices_key(self.choices))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Choices):
            return NotImplemented
        # comparing the types first avoids a BytesWarning under `python -bb`,
        # from comparing e.g. a bytes choice in one sequence to an int in the other.
        return [type(choice) for choice in self.choices] == [
            type(choice) for choice in other.choices
        ] and choices_key(self.choices) == choices_key(other.choices)

    def __str__(self) -> str:
        return f"Choices({self.choices!r})"

    __repr__ = __str__

    def __len__(self) -> int:
        return len(self.choices)

    def __iter__(self) -> Iterator[ChoiceT]:
        return iter(self.choices)

    def __getitem__(self, i: int) -> ChoiceT:
        return self.choices[i]


# After this many attempts at improving a target without success, we spend half as
# much of our time on it.
TARGET_PATIENCE = 500


def target_scores(observation: TestCaseObservation) -> dict[str, float]:
    """The scores which this test case passed to target(), by label."""
    return {
        k: v
        for k, v in observation.features.items()
        if (k == "target" or k.startswith("target:"))
        and isinstance(v, (int, float))
        and math.isfinite(v)
    }


def is_target_behavior(behavior: Behavior) -> bool:
    return isinstance(behavior, str) and behavior.startswith("event:target")


@dataclass(slots=True, frozen=False)
class TargetBest:
    """The input with the best score for some target() label and behavior."""

    score: float
    nodes: NodesT
    spans: Spans
    # how many times we've mutated an input with this score, to no avail
    attempts: int = 0


class Corpus:
    """Manage the corpus for a fuzz target.

    The corpus is responsible for managing all seed state, including saving
    novel seeds to the database.  This includes tracking how often each branch
    has been hit, minimal covering examples for each branch, and so on.
    """

    def __init__(self, database: HypofuzzDatabase, database_key: bytes) -> None:
        # The database and our database key is the stable identifiers for a corpus.
        # Everything else is reconstructed each run, and tracked only in memory.
        self.database_key = database_key
        self._db = database

        self.corpus: set[Choices] = set()
        # For each fingerprint, what's the minimal covering choice sequence?
        self.fingerprints: dict[Fingerprint, NodesT] = {}
        # the spans of each entry in fingerprints, which mutant() edits along
        self.spans: dict[Fingerprint, Spans] = {}
        # and which of them have each behavior, which is how mutant() chooses one
        self.fingerprints_with: dict[Behavior, list[Fingerprint]] = defaultdict(list)
        # For each target() label, the input with the best score overall (None), and
        # among those with each behavior, so that we aren't stuck if the best so far
        # is a dead end. Fingerprints don't do this, because they only include the
        # magnitude of a score, and prefer smaller inputs to better ones.
        self.targets: dict[tuple[str, Behavior | None], TargetBest] = {}
        # How many times have we seen each behavior?
        self.behavior_counts: Counter[Behavior] = Counter()
        # One choice sequence might be the best for several targets, as well as for
        # a fingerprint - or for multiple fingerprints, if we have < 100% stability.
        # _count_uses maps choice sequences to the number of distinct fingerprints
        # and targets for that choice sequence.
        #
        # We only evict a choice sequence once it has zero remaining uses. The
        # correctness of this refcounting is validated in _check_invariants.
        self._count_uses: dict[Choices, int] = defaultdict(int)
        self.interesting_examples: dict[InterestingOrigin, TestCaseObservation] = {}

    def __repr__(self) -> str:
        return (
            f"<Corpus\n    behavior_counts={self.behavior_counts}\n    "
            f"fingerprints={self.fingerprints}\n>"
        )

    def _check_invariants(self) -> None:
        assert set().union(*self.fingerprints) == set(self.behavior_counts)
        assert self.spans.keys() == self.fingerprints.keys()
        assert self.fingerprints_with == {
            behavior: [f for f in self.fingerprints if behavior in f]
            for behavior in self.behavior_counts
        }

        # under 100% stability, we expect these lengths to be equal. However, we
        # might execute choices A once with fingerprint F1 and again with a
        # different fingerprint F2, in which case we have one corpus element and
        # two fingerprints.
        assert len(self.corpus) <= len(self.fingerprints) + len(self.targets), (
            len(self.corpus),
            len(self.fingerprints),
            len(self.targets),
            self.database_key,
        )

        for fingerprint, nodes in self.fingerprints.items():
            choices = Choices(tuple(n.value for n in nodes))
            assert choices in self.corpus, (fingerprint, choices)

        used_choices = [
            Choices(tuple(n.value for n in nodes))
            for nodes in [
                *self.fingerprints.values(),
                *(best.nodes for best in self.targets.values()),
            ]
        ]
        for choices, count in self._count_uses.items():
            assert count > 0  # we drop choices from _count_uses once evicted
            assert used_choices.count(choices) == count

        assert self.corpus.issubset(
            set(used_choices)
        ), self.corpus.symmetric_difference(used_choices)

    def _add_fingerprint(
        self,
        fingerprint: Fingerprint,
        observation: TestCaseObservation,
        *,
        save_observation: bool,
    ) -> None:
        assert observation.metadata.choice_nodes is not None
        assert observation.metadata.choice_spans is not None
        if fingerprint not in self.fingerprints:
            for behavior in fingerprint:
                self.fingerprints_with[behavior].append(fingerprint)
        self.fingerprints[fingerprint] = observation.metadata.choice_nodes
        self.spans[fingerprint] = observation.metadata.choice_spans
        self._add_choices(observation, save_observation=save_observation)

    def _add_choices(
        self, observation: TestCaseObservation, *, save_observation: bool
    ) -> None:
        assert observation.metadata.choice_nodes is not None
        choices = Choices(tuple(n.value for n in observation.metadata.choice_nodes))
        if choices not in self.corpus:
            self._db.corpus.save(self.database_key, choices)
            if save_observation:
                self._db.corpus_observations.save(
                    self.database_key, choices, Observation.from_hypothesis(observation)
                )
        self.corpus.add(choices)
        self._count_uses[choices] += 1

    def _discard_choices(self, nodes: NodesT) -> None:
        choices = Choices(tuple(n.value for n in nodes))
        self._count_uses[choices] -= 1
        if self._count_uses[choices] == 0:
            self._evict_choices(choices)

    def _evict_choices(self, choices: Choices) -> None:
        # remove an outdated choice sequence and its observation(s) from the
        # database
        assert self._count_uses[choices] == 0
        del self._count_uses[choices]
        self.corpus.remove(choices)
        self._db.corpus.delete(self.database_key, choices)
        for observation in list(
            self._db.corpus_observations.fetch_all(self.database_key, choices)
        ):
            self._db.corpus_observations.delete(self.database_key, choices, observation)

    def mutant(self, random: Random) -> ChoicesHolesT:
        """An input from the corpus, with one edit which follows its structure:
        the spans that Hypothesis recorded as each strategy drew its part.
        """
        if not self.fingerprints:
            return ()
        parent, donor = self._choose_inputs(random, k=2)
        return self._edit(
            self.fingerprints[parent],
            self.spans[parent],
            self.fingerprints[donor],
            self.spans[donor],
            random,
        )

    def climb(self, random: Random) -> ChoicesHolesT:
        """A variation on the input with the best score for some target, or empty
        if we should look for new behaviors instead."""
        if (best := self._choose_target(random)) is None:
            return ()
        best.attempts += 1
        # Climbing usually takes many small steps, but we also need to be able to
        # change the structure of the input.
        if random.random() < 0.5 and (
            (nudged := nudge_choices(best.nodes, random)) is not None
        ):
            return nudged
        donor_nodes, donor_spans = best.nodes, best.spans
        if self.fingerprints:  # which are missing if our coverage is unstable
            (donor,) = self._choose_inputs(random, k=1)
            donor_nodes, donor_spans = self.fingerprints[donor], self.spans[donor]
        return self._edit(best.nodes, best.spans, donor_nodes, donor_spans, random)

    def _choose_inputs(self, random: Random, *, k: int) -> list[Fingerprint]:
        # Choose a behavior, favoring those which we've rarely seen, and then any
        # input which has it. If we instead chose between the inputs, then most of
        # our choices would only differ in which common behaviors they combine.
        # But we don't insist on the smallest, because some bugs need several
        # behaviors at once, and an input with a few of them is a step on the way.
        if not self.behavior_counts:
            # there's only one way for this test to go, with no branches
            return list(self.fingerprints) * k
        rare_behaviors = random.choices(
            list(self.behavior_counts),
            weights=[1 / count for count in self.behavior_counts.values()],
            k=k,
        )
        return [random.choice(self.fingerprints_with[b]) for b in rare_behaviors]

    def _edit(
        self,
        nodes: NodesT,
        spans: Spans,
        donor_nodes: NodesT,
        donor_spans: Spans,
        random: Random,
    ) -> ChoicesHolesT:
        choices = tuple(n.value for n in nodes)
        donor_choices = tuple(n.value for n in donor_nodes)
        edits = [
            lambda: duplicate_span(choices, spans, random),
            lambda: replace_span(choices, spans, donor_choices, donor_spans, random),
            lambda: edit_sequence(choices, spans, random),
            lambda: randomize_span(choices, spans, random),
            lambda: edit_string(choices, random),
            # keep the start, and draw the rest afresh
            lambda: choices[: random.randrange(len(choices) + 1)],
        ]
        for edit in random.sample(edits, len(edits)):
            mutant = edit()
            if mutant is not None and mutant != choices:
                return mutant
        return ()

    def _choose_target(self, random: Random) -> TargetBest | None:
        """A target to improve on, or None to look for new behaviors instead."""
        if not self.targets:
            return None
        # We can't tell whether a score is at its maximum, so we lose interest
        # gradually, and never entirely. The attempts are shared between behaviors,
        # so that covering more of them doesn't mean spending longer on this.
        bests = list(self.targets.values())
        labels = len({label for label, _ in self.targets})
        attempts = sum(best.attempts for best in bests) / labels
        if random.random() > 0.5 / (1 + attempts / TARGET_PATIENCE):
            return None
        bests = random.sample(bests, min(len(bests), 32))
        return random.choices(bests, [1 / (1 + b.attempts) for b in bests])[0]

    def _improved_targets(
        self,
        scores: dict[str, float],
        behaviors: Set[Behavior],
        observation: TestCaseObservation,
    ) -> list[tuple[str, Behavior | None]]:
        if observation.metadata.data_status is not Status.VALID:
            return []
        assert observation.metadata.choice_nodes is not None
        size = sort_key(observation.metadata.choice_nodes)
        cells = [None, *(b for b in behaviors if not is_target_behavior(b))]
        return [
            (label, cell)
            for label, score in scores.items()
            for cell in cells
            if (best := self.targets.get((label, cell))) is None
            or score > best.score
            or (score == best.score and size < sort_key(best.nodes))
        ]

    def would_improve_target(
        self, behaviors: Set[Behavior], *, observation: TestCaseObservation
    ) -> bool:
        return bool(
            self._improved_targets(target_scores(observation), behaviors, observation)
        )

    def consider_targets(
        self,
        scores: dict[str, float],
        behaviors: Set[Behavior],
        *,
        observation: TestCaseObservation,
        save_observation: bool,
    ) -> None:
        for key in self._improved_targets(scores, behaviors, observation):
            assert observation.metadata.choice_nodes is not None
            assert observation.metadata.choice_spans is not None
            previous = self.targets.get(key)
            score = scores[key[0]]
            self.targets[key] = TargetBest(
                score=score,
                nodes=observation.metadata.choice_nodes,
                spans=observation.metadata.choice_spans,
                attempts=(
                    previous.attempts if previous and previous.score == score else 0
                ),
            )
            self._add_choices(observation, save_observation=save_observation)
            if previous is not None:
                self._discard_choices(previous.nodes)

    def would_change_coverage(
        self, fingerprint: Fingerprint, *, observation: TestCaseObservation
    ) -> bool:
        if observation.metadata.data_status < Status.VALID:
            return False

        assert observation.metadata.choice_nodes is not None

        # we don't need to check for new behaviors, since a new behavior implies
        # a new fingerprint.
        return fingerprint not in self.fingerprints or sort_key(
            observation.metadata.choice_nodes
        ) < sort_key(self.fingerprints[fingerprint])

    def would_change_failure(self, observation: TestCaseObservation) -> bool:
        if observation.metadata.data_status is not Status.INTERESTING:
            return False

        origin = observation.metadata.interesting_origin
        assert origin is not None
        assert observation.metadata.choice_nodes is not None

        new_failure = origin not in self.interesting_examples
        smaller_choices = origin in self.interesting_examples and sort_key(
            observation.metadata.choice_nodes
        ) < sort_key(
            self.interesting_examples[origin].metadata.choice_nodes  # type: ignore
        )
        return new_failure or smaller_choices

    def consider_coverage(
        self,
        behaviors: Set[Behavior],
        *,
        observation: TestCaseObservation,
        save_observation: bool,
    ) -> None:
        if observation.metadata.data_status < Status.VALID:
            return

        assert observation.metadata.choice_nodes is not None

        self.behavior_counts.update(behaviors)
        if behaviors not in self.fingerprints:
            self._add_fingerprint(
                behaviors, observation, save_observation=save_observation
            )

        if sort_key(observation.metadata.choice_nodes) < sort_key(
            self.fingerprints[behaviors]
        ):
            existing = self.fingerprints[behaviors]
            self._add_fingerprint(
                behaviors, observation, save_observation=save_observation
            )
            self._discard_choices(existing)

    def consider_failure(
        self,
        observation: TestCaseObservation,
        *,
        save: bool = True,
    ) -> None:
        if not self.would_change_failure(observation):
            return

        origin = observation.metadata.interesting_origin
        assert observation.metadata.choice_nodes is not None
        assert origin is not None

        previous = self.interesting_examples.get(origin)
        choices = tuple(n.value for n in observation.metadata.choice_nodes)
        self.interesting_examples[origin] = observation
        if not save:
            return
        # We save interesting examples to the unshrunk database
        # so they can appear immediately without waiting for shrinking to
        # finish. (also in case of a fatal hypofuzz error etc).
        self._db.failures(state=FailureState.UNSHRUNK).save(
            self.database_key,
            choices,
            Observation.from_hypothesis(observation),
        )

        if previous is not None:
            assert previous.metadata.choice_nodes is not None
            previous_choices = tuple(n.value for n in previous.metadata.choice_nodes)
            # remove the now-redundant failure we had previously saved.
            self._db.failures(state=FailureState.UNSHRUNK).delete(
                self.database_key,
                previous_choices,
            )
