RELEASE_TYPE: patch

This patch fixes an ``IndexError`` in the shrinker's alternative-reduction pass
when a re-randomised attempt has fewer or differently aligned spans than the
initial shrink target (:issue:`4977`), which could occur during target
optimisation with ``ParetoOptimiser``.

Thanks to Asım Mirza Çiftler for this bug fix!
