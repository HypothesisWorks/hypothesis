RELEASE_TYPE: patch

This patch improves shrinking of strings and bytestrings. The shrinker can now
treat each character or byte much like any other choice, so we can for example
delete from the middle of a string, move a value from one byte to its neighbour,
or lower a character together with an integer.
