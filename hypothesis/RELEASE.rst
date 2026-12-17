RELEASE_TYPE: patch

This patch fixes a regression where passing ``label=`` to the draw function in
a :func:`~hypothesis.strategies.composite` strategy raised ``TypeError``
(:issue:`5060`). The draw function accepts labels both by keyword and by
position for backwards compatibility.

Thanks to agustin18 for this bug fix!
