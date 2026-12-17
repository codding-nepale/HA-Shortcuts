# Builds the shortcut signer as a self-contained binary.
#
# The goal is a binary that runs anywhere Home Assistant runs, with
# nothing to install: no add-on, no system library. Alpine and musl
# suit that, because static linking is the norm there rather than an
# edge case.
#
# Build:
#   docker build -t shortcut-signer tools/build-signer
#   docker run --rm shortcut-signer > shortcut-sign
FROM alpine:3.21 AS build

RUN apk add --no-cache \
    build-base \
    git \
    cmake \
    autoconf \
    automake \
    libtool \
    pkgconf \
    python3 \
    openssl-dev \
    openssl-libs-static \
    zlib-dev \
    zlib-static \
    xz-dev \
    xz-static

WORKDIR /src

# Alpine ships no static libplist, so we build one. -fPIC is not
# optional: the signer also links a shared library, and a static
# archive built without it fails the final link.
#
# The revision is pinned rather than floating. Two binaries built a
# month apart from "whatever the branch holds today" are not the same
# binary, and a build nobody can repeat is a build nobody can check.
ARG LIBPLIST_COMMIT=5f87f0618b7f05508f990c366d6b4bb4ef3349c5
RUN set -e; \
    mkdir libplist; \
    cd libplist; \
    git init -q; \
    git remote add origin https://github.com/libimobiledevice/libplist.git; \
    git fetch -q --depth 1 origin "$LIBPLIST_COMMIT"; \
    git checkout -q FETCH_HEAD; \
    ./autogen.sh --prefix=/usr/local --enable-static --disable-shared \
       --without-cython CFLAGS="-fPIC -Os"; \
    make -j"$(nproc)"; \
    make install

# The signer's own source is in this repository, under src/. It is not
# fetched at build time: what ships here is exactly what was compiled,
# and anyone can read it before trusting the binary beside it. See
# SOURCES.md for where it came from and under which licence.
COPY src/ /src/shortcut-sign/

WORKDIR /src/shortcut-sign

# A 32-bit fix the upstream tree applies only on Windows.
#
# zlib's uncompress() wants a uLongf*, which is an unsigned long*. On
# 64-bit Linux size_t is unsigned long, so passing a size_t* compiles.
# On 32-bit Linux size_t is unsigned int: the same width, a different
# type, and gcc 14 refuses it outright. Upstream already carries the
# bounce through a uLongf for mingw; this widens that condition to
# every platform that is not LP64, which is exactly where the two
# types part company. No conversion is lost: the sizes match.
RUN set -e; \
    f=lib/libshortcutsign/libs/libNeoAppleArchive/libNeoAppleArchive/neo_aea_archive.c; \
    old='#if defined(_WIN32) || defined(WIN32)'; \
    test "$(grep -c -F "$old" "$f")" -eq 1; \
    sed -i "s/$(echo "$old" | sed 's/[]\/$*.^[]/\\&/g')/#if defined(_WIN32) || defined(WIN32) || !defined(__LP64__)/" "$f"; \
    grep -q '!defined(__LP64__)' "$f"
# Build normally first, for the libraries. Passing -static through CC
# breaks here: the tree also produces a shared library along the way,
# and static objects cannot go into one.
#
# The makefile's own final link is allowed to fail. On 32-bit ARM it
# does, because it expects to find libNeoAppleArchive the way the
# platform's default search finds it, and musl does not oblige. That
# link is the one step we redo ourselves immediately below, so its
# failure costs nothing — but the libraries it was linking do matter,
# and the next line refuses to continue without them.
#
# No pipe on these lines: piping make into tail would hand the step
# tail's exit code, and a failed build would pass for a good one.
RUN make CC=gcc || echo "upstream link failed; the static relink follows"
RUN set -e; \
    L=lib/libshortcutsign; \
    test -f "$L/build/usr/lib/libshortcutsign.a"; \
    test -f "$L/libs/libNeoAppleArchive/build/usr/lib/libNeoAppleArchive.a" \
      || test -f "$L/libs/libNeoAppleArchive/build/usr/lib/libNeoAppleArchive.so"

# Then redo only the final link, statically. -no-pie matters as much
# as -static: Alpine's gcc defaults to a position-independent
# executable, and -static alone yields a static-pie that still names
# an interpreter it will not find on another distribution.
RUN set -e; \
    L=lib/libshortcutsign; \
    gcc -static -no-pie -Os -std=c89 \
        -I"$L/build/lzfse/include" \
        -I"$L/libs/libNeoAppleArchive/build/libzbitmap/include" \
        -I"$L" \
        src/*.c "$L/build/usr/lib/libshortcutsign.a" \
        -L"$L/build/lzfse/lib" \
        -L"$L/libs/libNeoAppleArchive/build/libzbitmap/lib" \
        -L"$L/libs/libNeoAppleArchive/build/usr/lib" \
        -o /shortcut-sign \
        -lNeoAppleArchive -llzfse -lzbitmap -lz -llzma \
        -lssl -lcrypto -lplist-2.0

# Prove it is genuinely static, and that it runs, before shipping it.
RUN set -e; \
    /shortcut-sign version; \
    if readelf -l /shortcut-sign | grep -q INTERP; then \
        echo "still asks for an interpreter, not portable"; \
        exit 1; \
    fi; \
    strip /shortcut-sign

CMD ["cat", "/shortcut-sign"]
