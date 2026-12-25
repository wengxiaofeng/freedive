"""Source builds keep macOS permissions across rebuilds (public #831).

`make app` and direct builds sign with a stable identity: the local one when this Mac already
has it, else the only Apple Development identity, else a new self-signed one
in its own keychain. The DMG for other Macs never uses a local identity. The
choice runs on canned `security find-identity` output; nothing here touches a
real keychain or builds the app."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / "app" / "scripts" / "bundle.sh"
if not BUNDLE.exists():
    pytest.skip("app/ not present", allow_module_level=True)
if not shutil.which("sh"):
    pytest.skip("needs sh", allow_module_level=True)

DEV = '  1) 0123456789ABCDEF0123456789ABCDEF01234567 "Apple Development: Ada Lovelace (TEAM123456)"'
DEV2 = '  2) 89ABCDEF0123456789ABCDEF0123456789ABCDEF "Apple Development: Grace Hopper (TEAM654321)"'
DEVID = '  1) FEDCBA9876543210FEDCBA9876543210FEDCBA98 "Developer ID Application: Ada Lovelace (TEAM123456)"'
LOCAL = '  1) 1111111111111111111111111111111111111111 "Freefall Local Signing"'
FOOTER = "     {n} valid identities found"


def sign_choice(listing: str, local_exists: bool, tmp_path: Path) -> str:
    text = BUNDLE.read_text(encoding="utf-8")
    fn = re.search(r"^sign_choice\(\) \{\n.*?^\}\n", text, re.M | re.S).group(0)
    script = fn + 'sign_choice "$1"\n'
    out = subprocess.run(
        ["sh", "-c", script, "sh", "1" if local_exists else "0"],
        input=listing,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        check=True,
    )
    return out.stdout.strip()


def listing(*lines: str) -> str:
    return "\n".join([*lines, FOOTER.format(n=len(lines))]) + "\n"


@pytest.mark.parametrize(
    "lines, local_exists, expected",
    [
        ((), False, "local"),
        ((DEV,), False, "dev 0123456789ABCDEF0123456789ABCDEF01234567 Apple Development: Ada Lovelace (TEAM123456)"),
        ((DEV, DEV2), False, "local"),  # two: no guessing which one is the user's
        ((DEVID,), False, "local"),  # a Developer ID is for releases (FREEFALL_SIGN_ID), never picked by itself
        (
            (DEVID, DEV),
            False,
            "dev 0123456789ABCDEF0123456789ABCDEF01234567 Apple Development: Ada Lovelace (TEAM123456)",
        ),
        ((DEV,), True, "local"),  # this Mac's grants are tied to the local identity already: keep it
        ((LOCAL,), True, "local"),
    ],
)
def test_the_stable_identity_choice(tmp_path, lines, local_exists, expected):
    assert sign_choice(listing(*lines), local_exists, tmp_path) == expected


def test_an_identity_name_is_never_run_as_shell(tmp_path):
    odd = '  1) 0123456789ABCDEF0123456789ABCDEF01234567 "Apple Development: x $(touch pwned) `touch pwned2` (T)"'
    out = sign_choice(listing(odd), False, tmp_path)
    assert out == "dev 0123456789ABCDEF0123456789ABCDEF01234567 Apple Development: x $(touch pwned) `touch pwned2` (T)"
    assert not (tmp_path / "pwned").exists() and not (tmp_path / "pwned2").exists()


def test_a_bad_signing_mode_is_refused_before_anything_runs(tmp_path):
    fake = tmp_path / "security"
    fake.write_text('#!/bin/sh\ntouch "$0.ran"\n', encoding="utf-8")
    fake.chmod(0o755)
    done = subprocess.run(
        ["sh", str(BUNDLE)],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "HOME": str(tmp_path), "FREEFALL_SIGNING": "bogus"},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 2 and "FREEFALL_SIGNING must be adhoc or stable" in done.stderr
    assert not (tmp_path / "security.ran").exists()


def make_dry(target: str) -> str:
    if not shutil.which("make"):
        pytest.skip("needs make")
    return subprocess.run(["make", "-n", target], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def test_make_app_is_stable_and_make_app_adhoc_undoes_it():
    assert "FREEFALL_SIGNING=stable scripts/install.sh" in make_dry("app")
    assert "FREEFALL_SIGNING=stable scripts/install.sh --debug" in make_dry("app-debug")
    assert "FREEFALL_SIGNING=stable scripts/install.sh" in make_dry("app-stable")  # the old name still works
    assert "FREEFALL_SIGNING=adhoc scripts/install.sh" in make_dry("app-adhoc")
    forget = make_dry("forget-signing")
    assert "security delete-keychain" in forget and "freefall-signing.keychain-db" in forget
    assert "signing-keychain.pass" in forget


def test_a_source_install_defaults_to_stable_and_the_dmg_never_does():
    install = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert 'FREEFALL_SIGNING="${FREEFALL_SIGNING:-stable}" "$ROOT/app/scripts/bundle.sh"' in install
    dmg = (ROOT / "scripts" / "build_dmg.sh").read_text(encoding="utf-8")
    assert 'FREEFALL_SIGNING=adhoc FREEFALL_LOCAL_SIGN=0 "$ROOT/app/scripts/bundle.sh"' in dmg
    assert 'FREEFALL_BUNDLE_OUT="$STAGE"' in dmg
    assert 'APP="$STAGE/Freefall.app"' in dmg
    assert "app/build/Freefall.app" not in dmg


@pytest.fixture
def local_build(tmp_path):
    """Run the real bundler in a disposable checkout with fake build/signing tools."""
    app = tmp_path / "app"
    tools = tmp_path / "tools"
    for folder in (
        tools,
        app / "scripts",
        app / "Resources",
        tmp_path / "src/freefall",
        tmp_path / "Library/Keychains",
    ):
        folder.mkdir(parents=True)
    shutil.copyfile(BUNDLE, app / "scripts/bundle.sh")
    (tmp_path / "src/freefall/model_picks.json").write_text("{}")
    (tmp_path / "Library/Keychains/freefall-signing.keychain-db").touch()
    for name in ("Freefall", "FixtureApp"):
        for suffix in ("-Info.plist", ".entitlements"):
            (app / "Resources" / (name + suffix)).touch()
    (app / "Resources/AppIcon.icns").touch()
    for product in ("FreefallApp", "FixtureApp", "freefall-client"):
        (tools / product).write_text("new")

    def fake(path, body):
        path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
        path.chmod(0o755)

    fake(app / "scripts/local-identity.sh", 'echo "$IDENTITY"')
    fake(tools / "swift", 'echo "$HOME/tools"')
    fake(
        tools / "security",
        """echo "$*" >> "$HOME/security.log"
case "$1" in
  find-identity) echo "${DEV_LIST:-}" ;;
  list-keychains)
    if [ "$#" = 3 ]; then
      echo '    "/my keys/login.keychain-db"'
    else
      test "$#" = 5 && test "$5" = "/my keys/login.keychain-db"
    fi ;;
  *) exit 1 ;;
esac""",
    )
    fake(tools / "plutil", "exit 0")
    fake(
        tools / "codesign",
        """echo "$*" >> "$HOME/commands"
case "$*" in
  *--verify*freefall-client) exit "${FAIL_VERIFY:-0}" ;;
  *-dv*) echo 'Identifier=example' ;;
esac""",
    )

    def run(**overrides):
        env = {"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "IDENTITY": "A" * 40}
        return subprocess.run(
            ["sh", str(app / "scripts/bundle.sh")], env={**env, **overrides}, capture_output=True, text=True
        )

    return run


def test_default_and_isolated_rebuilds_keep_the_same_signer(local_build, tmp_path):
    for options in ({}, {}, {"FREEFALL_BUNDLE_OUT": str(tmp_path / "test build")}):
        done = local_build(**options)
        assert done.returncode == 0, done.stderr
    calls = (tmp_path / "commands").read_text().splitlines()
    signatures = [call for call in calls if "--sign " in call]
    assert len(signatures) == 9
    assert all("--keychain " in call and "--sign " + "A" * 40 in call for call in signatures)
    assert sum("certificate leaf" in call for call in calls) == 6
    assert not (tmp_path / "security.log").exists()
    assert (tmp_path / "app/build/Freefall.app/Contents/MacOS/Freefall").read_text() == "new"
    assert (tmp_path / "test build/Freefall.app/Contents/MacOS/Freefall").read_text() == "new"
    assert local_build(FREEFALL_BUNDLE_OUT=str(tmp_path / "test build")).returncode != 0


@pytest.mark.parametrize("developer", [False, True])
def test_first_build_restores_the_search_list_only_when_creating_an_identity(local_build, tmp_path, developer):
    (tmp_path / "Library/Keychains/freefall-signing.keychain-db").unlink()
    done = local_build(DEV_LIST=DEV if developer else "")
    assert done.returncode == 0, done.stderr
    log = (tmp_path / "security.log").read_text().splitlines()
    calls = (tmp_path / "commands").read_text()
    if developer:
        assert len(log) == 1
        assert "--sign 0123456789ABCDEF0123456789ABCDEF01234567" in calls
        assert "--keychain" not in calls
    else:
        assert log[1:] == ["list-keychains -d user", "list-keychains -d user -s /my keys/login.keychain-db"]
        assert "--keychain" in calls


@pytest.mark.parametrize("options", [{"IDENTITY": ""}, {"IDENTITY": "-"}, {"FAIL_VERIFY": "1"}])
def test_failed_stable_build_keeps_working_app(local_build, tmp_path, options):
    current = tmp_path / "app/build/Freefall.app/Contents/MacOS/Freefall"
    current.parent.mkdir(parents=True)
    current.write_text("original")
    assert local_build(**options).returncode != 0
    assert current.read_text() == "original"
    assert not list((tmp_path / "app/build").glob(".signing.*"))
    if "IDENTITY" in options:
        assert not (tmp_path / "commands").exists()


@pytest.mark.parametrize("sign_id", ["", "Developer ID Application: Example (TEAMID)"])
def test_distribution_signing_never_uses_the_local_keychain(local_build, tmp_path, sign_id):
    done = local_build(FREEFALL_SIGNING="adhoc", FREEFALL_SIGN_ID=sign_id, FREEFALL_BUNDLE_OUT=str(tmp_path / "stage"))
    assert done.returncode == 0, done.stderr
    calls = (tmp_path / "commands").read_text()
    assert calls.count("--sign " + (sign_id or "-") + " ") == 3
    assert "--keychain" not in calls
    assert not (tmp_path / "app/build").exists()


def test_the_build_output_says_what_it_did_and_how_to_undo_it():
    text = BUNDLE.read_text(encoding="utf-8")
    assert 'echo "    signing: $SIGNED_WITH."' in text
    assert "Undo: make app-adhoc" in text
    assert "Remove the local identity: make forget-signing" in text
    assert "signing: ad hoc. Each rebuild drops macOS permissions" in text
