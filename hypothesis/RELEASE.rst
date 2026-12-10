RELEASE_TYPE: patch

This patch fixes a race condition where listeners on a
|DirectoryBasedExampleDatabase| could receive an incomplete key or value, if the
database was on a different filesystem from the temporary directory.
