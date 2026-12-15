RELEASE_TYPE: minor

This release expands the documentation for :meth:`DataObject.draw
<hypothesis.strategies.DataObject.draw>`, and deprecates the undocumented
``count`` and ``conjecture_data`` attributes of
:class:`~hypothesis.strategies.DataObject`, which were never intended to be
public (:issue:`4170`).
