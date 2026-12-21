RELEASE_TYPE: patch

Our pytest plugin now uses ``pluginmanager.get_plugin()`` instead of its
``getplugin()`` alias, which pytest 10 will deprecate.
