"""Builds and signs one shortcut, without Home Assistant.

Useful after replacing a signer binary, or before opening an issue:
it exercises the same four steps the integration does — mint an
identity, build the plist, sign it, wrap the certificate in a profile
— and says where each one stands.

    python3 tools/try-signing.py [output-directory]

The identity it creates is a throwaway, written beside the output and
not the one your Home Assistant uses.
"""

import asyncio
import pathlib
import plistlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "custom_components" / "ios_shortcuts"


def _load():
    """Import the modules as a package, so relative imports resolve.

    The real package's __init__ imports Home Assistant, which is the
    one thing this script is trying to do without.
    """
    workspace = pathlib.Path(tempfile.mkdtemp(prefix="try_signing_"))
    package = workspace / "signer"
    package.mkdir()
    (package / "__init__.py").write_text("")
    for name in ("builder.py", "identity.py", "profile.py", "signing.py"):
        shutil.copy(COMPONENT / name, package / name)
    shutil.copytree(COMPONENT / "bin", package / "bin")
    sys.path.insert(0, str(workspace))
    from signer import builder, identity, profile, signing
    return workspace, builder, identity, profile, signing


def main() -> int:
    destination = pathlib.Path(
        sys.argv[1] if len(sys.argv) > 1 else ROOT / "output")
    destination.mkdir(parents=True, exist_ok=True)

    workspace, builder, identity, profile, signing = _load()
    try:
        who = identity.create(destination / "identity")
        print(f"identity   {who.key.stat().st_size} byte key, "
              f"root certificate {who.root.stat().st_size} bytes")

        shortcut = builder.Shortcut(
            name="Lower the blind",
            action="cover.set_cover_position",
            payload='{"entity_id": "cover.living_room", '
                    '"position": {amount}}',
            questions=[builder.Question(
                name="amount", prompt="By how much?")],
        )
        unsigned = shortcut.to_bytes()
        actions = plistlib.loads(unsigned)["WFWorkflowActions"]
        print(f"built      {len(unsigned)} bytes, {len(actions)} actions")
        for action in actions:
            print("            -", action["WFWorkflowActionIdentifier"])

        try:
            chosen = asyncio.run(signing.signer_path())
        except signing.SigningError as error:
            print(f"signer     none usable: {error}")
            return 1
        print(f"signer     {chosen.name}")

        signed = asyncio.run(signing.sign(unsigned, who))
        target = destination / "lower-the-blind.shortcut"
        target.write_bytes(signed)
        print(f"signed     {len(signed)} bytes -> {target}")

        config = destination / "certificate.mobileconfig"
        config.write_bytes(profile.build(who.root, "Test"))
        print(f"profile    {config.stat().st_size} bytes -> {config}")
        return 0
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
