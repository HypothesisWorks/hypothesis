RELEASE_TYPE: patch

This patch fixes a slowdown from :v:`6.175.0`. Strategies with a very large minimum
size, such as ``st.binary(min_size=100_000)``, could take seconds or minutes to fail
their health check.

Thanks to Bortlesboat for this fix!
