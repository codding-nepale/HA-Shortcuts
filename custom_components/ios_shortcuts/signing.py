"""Signs a shortcut with this installation's identity.

iOS refuses an unsigned shortcut outright, so signing is not a nicety
here — nothing installs without it. The signing itself is done by a
small statically linked binary shipped alongside this file, one per
architecture, because the archive format Apple uses has no Python
implementation worth trusting.

The binary needs real files, not buffers, so the work happens in a
temporary directory that is removed whether or not it succeeds.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import platform
import shutil
import stat
import tempfile
from pathlib import Path

from .identity import Identity

_LOGGER = logging.getLogger(__name__)

BIN_DIR = Path(__file__).parent / "bin"

# Home Assistant's architecture names, and the machine names Python
# reports on each. The binaries are named after the former.
ARCHITECTURES = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "x86-64": "amd64",
    "aarch64": "aarch64",
    "aarch64_be": "aarch64",
    "arm64": "aarch64",
    "armv8l": "armv7",
    "armv8b": "armv7",
    "armv7l": "armv7",
    "armv7": "armv7",
    "armv6l": "armhf",
    "armv6": "armhf",
    "arm": "armhf",
    "i386": "i386",
    "i486": "i386",
    "i586": "i386",
    "i686": "i386",
    "x86": "i386",
}

# What else a machine can run when its own binary is missing. A 64-bit
# kernel usually still runs 32-bit userland, and the older ARM builds
# run on the newer chips. Tried in order, and only ever as a fallback:
# the native build comes first every time.
FALLBACKS = {
    "amd64": ["i386"],
    "aarch64": ["armv7", "armhf"],
    "armv7": ["armhf"],
    "i386": [],
    "armhf": [],
}

# Signing a shortcut is quick. If it has not finished by now, it is
# stuck, and waiting longer only holds up the request.
TIMEOUT = 30

# Asking a binary whether it runs should be instant.
PROBE_TIMEOUT = 10

# Each signature is a process. Signing is quick, but a handful of
# requests arriving together should queue rather than fork a crowd of
# them onto a Raspberry Pi.
CONCURRENT_SIGNATURES = 2

_resolved: Path | None = None
_lock = asyncio.Lock()
_slots = asyncio.Semaphore(CONCURRENT_SIGNATURES)


class SigningError(Exception):
    """Signing did not produce a usable file."""


def _candidates() -> list[Path]:
    """Every bundled binary this machine might run, best first.

    Nothing here is configured. The machine name picks the order, and
    anything else bundled still gets a turn at the end, because a name
    can mislead — a 32-bit container on a 64-bit kernel reports the
    kernel's architecture, not its own.
    """
    machine = platform.machine().lower()
    native = ARCHITECTURES.get(machine)

    order: list[str] = []
    if native:
        order.append(native)
        order.extend(FALLBACKS.get(native, []))

    # The leftovers, in a fixed order, so a failure is reproducible.
    # Only names this integration ships are considered: a file that
    # turned up in bin/ under some other name is not something to run.
    known = sorted(set(ARCHITECTURES.values()))
    order.extend(name for name in known if name not in order)

    return [BIN_DIR / f"shortcut-sign-{name}" for name in order
            if (BIN_DIR / f"shortcut-sign-{name}").is_file()]


async def _runs(binary: Path) -> bool:
    """Whether this binary actually starts on this machine."""
    try:
        process = await asyncio.create_subprocess_exec(
            str(binary), "version",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as error:
        # Wrong architecture, missing interpreter, not executable: the
        # kernel refuses before the program ever starts.
        _LOGGER.debug("%s will not start here: %s", binary.name, error)
        return False

    try:
        await asyncio.wait_for(process.wait(), PROBE_TIMEOUT)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return False

    return process.returncode == 0


async def signer_path() -> Path:
    """The binary that works here, found by trying them.

    Guessing from the machine name alone is wrong often enough to be a
    nuisance, so the guess only sets the order: each candidate is asked
    for its version, and the first that answers is kept for the life of
    the process.
    """
    global _resolved

    async with _lock:
        if _resolved is not None:
            return _resolved

        candidates = _candidates()
        if not candidates:
            raise SigningError(
                "No signer binaries are bundled with this integration.")

        for binary in candidates:
            # Permissions do not survive every way a repository is
            # copied; restore the bit rather than fail over it.
            mode = binary.stat().st_mode
            if not mode & stat.S_IXUSR:
                # Only the account Home Assistant runs as needs it.
                binary.chmod(mode | stat.S_IXUSR)

            if await _runs(binary):
                _LOGGER.debug("Signing with %s on %s",
                              binary.name, platform.machine())
                _resolved = binary
                return binary

        raise SigningError(
            f"None of the bundled signers run on this machine "
            f"({platform.machine()}, {os.name}). Tried: "
            + ", ".join(path.name for path in candidates)
        )


async def sign(unsigned: bytes, identity: Identity) -> bytes:
    """Return the signed shortcut, given the unsigned plist."""
    binary = await signer_path()
    if not identity.exists():
        raise SigningError("The signing identity has not been created yet.")

    async with _slots:
        return await _run(binary, unsigned, identity)


def _collect(target: Path, output: bytes) -> bytes:
    """Read back what the signer produced, or say what went wrong.

    The tool reports some failures on stdout while still exiting
    zero, so the file itself is the only reliable verdict.
    """
    if not target.exists() or target.stat().st_size == 0:
        detail = output.decode("utf-8", "replace").strip()
        raise SigningError(f"Signing produced nothing. {detail}".strip())
    return target.read_bytes()


async def _run(binary: Path, unsigned: bytes, identity: Identity) -> bytes:
    # Every touch of the disk goes to a worker thread. Home Assistant
    # watches for file calls made on the event loop and logs each one,
    # and it is right to: while this writes and reads, nothing else in
    # the house is being served.
    loop = asyncio.get_running_loop()
    workspace = Path(await loop.run_in_executor(
        None, functools.partial(tempfile.mkdtemp, prefix="ios_shortcuts_")))
    try:
        source = workspace / "unsigned.shortcut"
        target = workspace / "signed.shortcut"
        await loop.run_in_executor(None, source.write_bytes, unsigned)

        process = await asyncio.create_subprocess_exec(
            str(binary), "sign",
            "-i", str(source),
            "-o", str(target),
            "-k", str(identity.key),
            "-a", str(identity.auth),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            output, _ = await asyncio.wait_for(
                process.communicate(), TIMEOUT)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            raise SigningError("The signer did not finish in time.")

        return await loop.run_in_executor(None, _collect, target, output)
    finally:
        # Shielded: a browser that walks away mid-request cancels this
        # task, and an ordinary await in a finally would be cut off
        # before it ran, leaving the workspace on disk. Shielding lets
        # the removal finish even as the cancellation travels on.
        await asyncio.shield(loop.run_in_executor(
            None, functools.partial(shutil.rmtree, workspace,
                                    ignore_errors=True)))
