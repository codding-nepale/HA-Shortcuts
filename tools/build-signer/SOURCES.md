# Where the signer comes from

The integration ships a small compiled program, one per architecture,
under `custom_components/ios_shortcuts/bin/`. Shipping a binary means
owing an account of it, so here is the whole chain.

## The source in this repository

`src/` holds the signer's source, exactly as compiled. It is not
fetched during the build: the Dockerfile copies this directory. What
you read here is what produced the binaries beside it.

It came from:

| Project | Repository | Commit |
| --- | --- | --- |
| shortcut-sign | https://github.com/0xilis/shortcut-sign | `f46fb31cbf7a631ed2148144a7372a75d40c2d5b` |
| libshortcutsign | submodule of the above | as pinned by that commit |
| libNeoAppleArchive | submodule of libshortcutsign | as pinned by that commit |
| lzfse, libzbitmap | submodules of libNeoAppleArchive | as pinned by that commit |

All of them are MIT licensed — Snoolie K / 0xilis — and each keeps its
own `LICENSE` file where it sits.

Three kinds of file were left out of `src/`, none of them source:

- `ios-support/*.a`, prebuilt OpenSSL and libplist archives for iOS,
  which this build never touches and which weigh some 70 MB;
- `**/test/files/*`, compression fixtures of some 30 MB;
- `lib/libshortcutsign/tests/`, upstream's own test fixtures. Two of
  them are private keys. They are test keys and signing nothing of
  value, but a repository that ships files named "private key" is one
  nobody can usefully scan for the real thing.

Nothing else was removed. `git ls-files --recurse-submodules` in a
fresh clone of the commit above, minus those three patterns, gives
this tree. None of them is reachable from the Makefile target the
build runs.

## Fetched at build time

One dependency is still fetched: **libplist**, pinned in the
Dockerfile to commit `5f87f0618b7f05508f990c366d6b4bb4ef3349c5`
(https://github.com/libimobiledevice/libplist, LGPL-2.1). Alpine ships
no static build of it, so it is compiled from source with `-fPIC`,
which the final static link needs.

## The one change made to the source

The Dockerfile applies a single edit, and does it in the open rather
than by committing a modified copy:

`neo_aea_archive.c` passes a `size_t *` to zlib's `uncompress()`,
which wants a `uLongf *`. On 64-bit Linux those are the same type, so
it compiles. On 32-bit Linux `size_t` is `unsigned int` while
`unsigned long` is a different type of the same width, and gcc 14
refuses it. Upstream already routes around this for mingw; the build
widens that condition from "Windows" to "not LP64", which is exactly
where the two types stop being interchangeable. No value is converted
or truncated — the widths match.

Without it, the `armv7`, `armhf` and `i386` binaries cannot be built
at all.

## Building it yourself

See the README. Nothing here needs to be run to use the integration;
it is here so that the binaries can be checked rather than trusted.
