RELEASE_TYPE: patch

This patch fixes a bug where, on Windows, Hypothesis did not identify
installed packages from their path. It resolved the paths of installed
modules on disk while collecting constants from local modules, which after
a large import could make a later test fail the |HealthCheck.too_slow|
health check, and it collected constants from packages in the user site
directory (:issue:`5042`).

Thanks to Aleksandr Filippov for this fix!
