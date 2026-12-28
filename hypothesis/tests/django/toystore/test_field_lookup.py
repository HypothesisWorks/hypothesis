# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from datetime import date, datetime, timezone
from unittest import mock

from django import forms as df
from django.core.validators import (
    MaxLengthValidator,
    MaxValueValidator,
    MinLengthValidator,
    MinValueValidator,
)
from django.db import models as dm
from django.test.utils import override_settings

from hypothesis import given, strategies as st
from hypothesis.errors import InvalidArgument, ResolutionFailed
from hypothesis.extra.django import (
    TestCase,
    _fields as _fields_module,
    from_field,
    register_field_strategy,
)

from tests.common.debug import (
    assert_all_examples,
    check_can_generate_examples,
    find_any,
)
from tests.django.toystore.models import Company


class TestFieldLookupEdgeCases(TestCase):
    def test_datetime_fields_without_tz(self):
        with override_settings(USE_TZ=False):
            check_can_generate_examples(from_field(dm.DateTimeField()))
            check_can_generate_examples(from_field(df.DateTimeField()))
            check_can_generate_examples(from_field(df.TimeField()))

    def test_time_and_duration_fields_when_not_using_sqlite(self):
        # Covers the branches of _for_model_time and _for_duration that are
        # only taken on non-SQLite backends.
        with mock.patch.object(_fields_module, "using_sqlite", return_value=False):
            check_can_generate_examples(from_field(dm.TimeField()))
            check_can_generate_examples(from_field(dm.DurationField()))

    @given(st.just(None))
    def test_optional_slug_fields_allow_the_empty_string(self, _):
        # find_any() is called nested inside this @given test (rather than as
        # a bare top-level call) because manage.py's test runner never
        # imports tests.conftest, and find_any()'s top-level code path
        # lazily imports it, which re-runs tests.common.setup.run() and
        # conflicts with the profile manage.py already configured.
        find_any(from_field(dm.SlugField(blank=True)), lambda s: s == "")
        find_any(from_field(df.SlugField(required=False)), lambda s: s == "")

    def test_form_ip_address_field_without_a_version_validator(self):
        field = df.GenericIPAddressField()
        field.default_validators = []
        with self.assertRaises(ResolutionFailed):
            from_field(field)

    @given(st.just(None))
    def test_binary_field(self, _):
        check_can_generate_examples(from_field(dm.BinaryField()))
        find_any(from_field(dm.BinaryField(blank=True)), lambda b: b == b"")

    def test_register_field_strategy_rejects_invalid_fields(self):
        # not a Field subclass, already registered, and AutoField respectively
        for field, strategy in [
            (str, st.just("x")),
            (dm.BooleanField, st.just(True)),
            (dm.AutoField, st.just(1)),
        ]:
            with self.assertRaises(InvalidArgument):
                register_field_strategy(field, strategy)

    @given(st.just(None))
    def test_model_charfield_with_choices_and_blank_includes_empty_string(self, _):
        field = dm.CharField(choices=(("a", "A"), ("b", "B")), blank=True)
        find_any(from_field(field), lambda v: v == "")

    @given(st.just(None))
    def test_form_choicefield_with_blank_choice_and_not_required(self, _):
        field = df.ChoiceField(
            choices=(("", "---"), ("a", "A"), ("b", "B")), required=False
        )
        find_any(from_field(field), lambda v: v == "")

    def test_model_choice_field_with_no_choices_raises(self):
        field = df.ModelChoiceField(queryset=Company.objects.none())
        field.choices = None
        with self.assertRaises(InvalidArgument):
            check_can_generate_examples(from_field(field))

    def test_model_choice_field_with_manually_set_choices(self):
        Company.objects.create(name="Manual Co")
        field = df.ModelChoiceField(queryset=Company.objects.none())
        # Bypass the `choices` setter (which eagerly normalizes the value) by
        # setting the underlying attribute directly, as e.g. some third-party
        # libraries do to provide a pre-computed, ordered set of choices.
        field._choices = Company.objects.order_by("name").values_list("pk", "name")
        check_can_generate_examples(from_field(field))

    def test_model_choice_field_with_unordered_queryset_raises(self):
        field = df.ModelChoiceField(queryset=Company.objects.all())
        with self.assertRaises(InvalidArgument):
            check_can_generate_examples(from_field(field))

    @given(st.data())
    def test_optional_multiple_choice_fields_are_valid(self, data):
        for cls in (df.MultipleChoiceField, df.TypedMultipleChoiceField):
            field = cls(choices=(("a", "A"), ("b", "B")), required=False)
            field.clean(data.draw(from_field(field)))
            find_any(from_field(field), lambda v: v == [])

    @given(st.data())
    def test_decimal_fields_without_digits_or_places(self, data):
        for kwargs in (
            {},
            {"max_digits": 5},
            {"decimal_places": 2},
            {"min_value": 0},
            {"min_value": 0, "max_value": 1, "decimal_places": 2},
        ):
            field = df.DecimalField(**kwargs)
            field.clean(data.draw(from_field(field)))

    def test_ignores_limit_of_validator_with_custom_comparison(self):
        class MinYear(MinValueValidator):
            def compare(self, a, b):
                return a.year < b

        for field in (dm.DateField, df.DateField):
            strategy = from_field(field(validators=[MinYear(1000)]))
            assert_all_examples(strategy, lambda x: x.year >= 1000)

    @given(st.data())
    def test_callable_validator_limits(self, data):
        validators = [MinValueValidator(lambda: 5), MaxValueValidator(lambda: 6)]
        for field in (
            dm.IntegerField(validators=validators),
            df.IntegerField(validators=validators),
        ):
            self.assertIn(data.draw(from_field(field)), (5, 6))

        validators = [MinLengthValidator(lambda: 5), MaxLengthValidator(lambda: 6)]
        field = dm.CharField(validators=validators)
        self.assertIn(len(data.draw(from_field(field))), (5, 6))

    @given(st.data())
    def test_date_fields_with_bounds(self, data):
        lo, hi = date(2020, 1, 1), date(2020, 2, 1)
        validators = [MinValueValidator(lo), MaxValueValidator(hi)]
        for cls in (dm.DateField, df.DateField):
            value = data.draw(from_field(cls(validators=validators)))
            self.assertTrue(lo <= value <= hi)

    def check_datetime_fields_with_bounds(self, tz):
        lo, hi = datetime(2020, 1, 1, tzinfo=tz), datetime(2020, 2, 1, tzinfo=tz)
        validators = [MinValueValidator(lo), MaxValueValidator(hi)]

        @given(st.data())
        def inner(data):
            for cls in (dm.DateTimeField, df.DateTimeField):
                value = data.draw(from_field(cls(validators=validators)))
                self.assertTrue(lo <= value <= hi)

        inner()

    @override_settings(USE_TZ=True)
    def test_aware_datetime_fields_with_bounds(self):
        self.check_datetime_fields_with_bounds(timezone.utc)

    @override_settings(USE_TZ=False)
    def test_naive_datetime_fields_with_bounds(self):
        self.check_datetime_fields_with_bounds(None)
