RELEASE_TYPE: patch

The :ref:`Ghostwriter <ghostwriter>` now imports the types of non-scalar
:ref:`annotated-types <annotated-types>` bounds (such as ``Fraction`` and
``Decimal``) used in ``functools.partial`` filters in generated tests
(:issue:`4881`).

Thanks to Arihant Deva for this bug fix!
