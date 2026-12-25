"""`chatgpt:` provider: the user's own Codex CLI in app-server mode.

Never runs the real Codex CLI or a model. Unit tests use an in-memory
transport; integration tests start tests/codex_stub.py as the "Codex CLI" (a
real child process speaking the app-server protocol over stdio).
"""

import asyncio
import json
import os
import stat
import sys
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest
from PIL import Image
from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve

from freefall.cli import _key_vendor, chatgpt_plan_check
from freefall.config import Config
from freefall.providers import chatgpt, get_provider
from freefall.providers.base import Message, ProviderError
from freefall.server import Hub
from freefall.server.session import HEADER
from freefall.types import Frame

STUB = Path(__file__).with_name("codex_stub.py")
MSGS = [Message("system", "SYSTEM PROMPT"), Message("user", "Task: open a new Safari tab")]
FRAME = Frame(b"\xff\xd8jpeg", 64, 40, 0.0)
# Trusting a Codex rests on POSIX owners and mode bits; on Windows none is
# trusted (test_doctor_without_posix_ownership_checks), and the stub runs by shebang.
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="no Codex is trusted on Windows yet")


@pytest.fixture(autouse=True)
def _ignore_real_codex_install(monkeypatch):
    """Tests pass a fake home. Keep the real system install folders (such as
    /opt/homebrew/bin) out of the search, or a machine that has Codex
    installed finds it and tests that expect "not found" fail."""
    real = chatgpt._candidate_dirs
    monkeypatch.setattr(chatgpt, "_candidate_dirs", lambda home: [d for d in real(home) if d.startswith(str(home))])


@pytest.fixture
def codex(tmp_path, monkeypatch):
    """A `codex` executable that is the stub, plus its JSONL log. Freefall gives
    Codex a trimmed environment, so the stub's settings travel in a file the
    wrapper loads, not in environment variables."""
    if sys.platform == "win32":
        pytest.skip("no Codex is trusted on Windows yet")
    exe = tmp_path / "bin" / "codex"
    exe.parent.mkdir()
    settings = tmp_path / "stub-settings.json"
    log = tmp_path / "codex.jsonl"
    exe.write_text(
        f"#!{sys.executable}\nimport json, os, runpy\n"
        f"os.environ.update(json.load(open({str(settings)!r}, encoding='utf-8')))\n"
        f"runpy.run_path({str(STUB)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)

    def mode(value):
        settings.write_text(json.dumps({"CODEX_STUB_LOG": str(log), "CODEX_STUB_MODE": value}), encoding="utf-8")

    mode("lines")

    def entries():
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    return SimpleNamespace(exe=str(exe), log=log, entries=entries, home=tmp_path, mode=mode)


def provider_for(codex, **kw):
    cfg = Config(provider="chatgpt:", codex_bin=codex.exe, data_dir=str(codex.home / "data"))
    p = get_provider("chatgpt:", cfg)
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def collect(provider, messages=MSGS, images=(FRAME,)):
    async def go():
        try:
            return "".join([c async for c in provider.stream(messages, images=images)])
        finally:
            await chatgpt.close_all()

    return asyncio.run(go())


# ------------------------------------------------------------------ finding and sign-in
def make_exe(path: Path, mode=0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(mode)
    return path


@posix_only
def test_find_codex_uses_trusted_folders_and_never_installs(tmp_path):
    home = tmp_path / "home"
    exe = make_exe(home / ".local/bin/codex")
    # The GUI app's bare PATH has no codex; ~/.local/bin is searched too.
    assert chatgpt.find_codex(None, env={"PATH": "/usr/bin:/bin"}, home=home) == str(exe)
    assert chatgpt.find_codex(None, env={"PATH": "/usr/bin"}, home=tmp_path / "nobody") is None
    # An explicit absolute path wins and must be a trusted executable file.
    assert chatgpt.find_codex(SimpleNamespace(codex_bin=str(exe)), env={}, home=home) == str(exe)
    assert chatgpt.find_codex(SimpleNamespace(codex_bin=str(tmp_path / "missing")), env={}, home=home) is None
    assert chatgpt.find_codex(None, env={"FREEFALL_CODEX_BIN": str(exe)}, home=tmp_path / "x") == str(exe)


def unexpected_status(_):
    pytest.fail("doctor must not probe Codex login status")


def test_doctor_without_posix_ownership_checks(tmp_path, monkeypatch):
    """Windows has no getuid. Neither discovery nor an explicit path can establish trust."""
    exe = make_exe(tmp_path / "bin/codex")
    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("PATH", str(exe.parent))
    monkeypatch.delenv("FREEFALL_CODEX_BIN", raising=False)

    assert chatgpt.find_codex() is None
    assert chatgpt.trusted_executable(exe) is None
    line, fix = chatgpt_plan_check(Config(provider="fake:demo"), status=unexpected_status)
    assert "lookup skipped" in line and "ownership" in line and "not found" not in line
    assert fix is None
    cfg = Config(provider="codex:", codex_bin=str(exe))
    assert chatgpt.find_codex(cfg) is None
    selected_line, fix = chatgpt_plan_check(cfg, status=unexpected_status)
    assert selected_line == line
    assert fix and "Choose another provider" in fix and "could not find" not in fix
    assert chatgpt_plan_check(Config(provider="chatgpt:"), status=unexpected_status) == (line, fix)
    with pytest.raises(ProviderError, match="ownership"):
        collect(get_provider("codex:", cfg))


@posix_only
def test_relative_empty_and_current_folder_path_entries_never_run(tmp_path, monkeypatch):
    """PATH=. or an empty PATH entry must not pick ./codex from wherever the brain runs."""
    work = tmp_path / "work"
    planted = make_exe(work / "codex")
    monkeypatch.chdir(work)
    nobody = tmp_path / "nobody"
    for path in [".", "", ":", "./", "work", f"{work}", f"::{work}:", "bin:."]:
        assert chatgpt.find_codex(None, env={"PATH": path}, home=nobody) is None, path
    # A relative explicit choice is refused too, even though ./codex exists.
    assert chatgpt.find_codex(SimpleNamespace(codex_bin="codex"), env={}, home=nobody) is None
    assert chatgpt.find_codex(SimpleNamespace(codex_bin="./codex"), env={}, home=nobody) is None
    assert chatgpt.find_codex(None, env={"FREEFALL_CODEX_BIN": "codex"}, home=nobody) is None
    # An absolute PATH folder that is not the current folder is fine.
    other = make_exe(tmp_path / "tools/codex")
    assert chatgpt.find_codex(None, env={"PATH": f".:{other.parent}"}, home=nobody) == str(other)
    assert planted.exists()


def test_a_cloned_repo_config_cannot_choose_the_codex_binary(tmp_path, monkeypatch, capsys):
    import freefall.config as config

    planted = make_exe(tmp_path / "repo/tools/codex")
    monkeypatch.setattr(config, "CONFIG_PATHS", [tmp_path / "none.toml", config.CWD_CONFIG])
    monkeypatch.chdir(tmp_path / "repo")
    (tmp_path / "repo/freefall.toml").write_text(
        f'codex_bin = {json.dumps(str(planted))}\ncodex_effort = "medium"\n', encoding="utf-8"
    )
    cfg = config.load_config()
    assert cfg.codex_bin == "" and cfg.codex_effort == "medium"  # harmless settings still apply
    assert "codex_bin" in capsys.readouterr().err
    assert config.load_config(tmp_path / "repo/freefall.toml").codex_bin == str(planted)  # explicit --config


@posix_only
def test_usual_install_folders_win_over_earlier_path_folders(tmp_path):
    home = tmp_path / "home"
    installed = make_exe(home / ".local/bin/codex")
    shadow = make_exe(tmp_path / "early/codex")
    assert chatgpt.find_codex(None, env={"PATH": str(shadow.parent)}, home=home) == str(installed)


@posix_only
@pytest.mark.parametrize("what", ["file", "folder", "link-target"])
def test_codex_others_can_replace_is_refused(tmp_path, what):
    nobody = tmp_path / "nobody"
    if what == "file":
        exe = make_exe(tmp_path / "a/codex", 0o757)  # world-writable file
    elif what == "folder":
        exe = make_exe(tmp_path / "b/codex")
        exe.parent.chmod(0o777)  # anyone can swap it
    else:
        target = make_exe(tmp_path / "shared/codex.js")
        target.parent.chmod(0o777)
        exe = tmp_path / "c/codex"
        exe.parent.mkdir()
        exe.symlink_to(target)
    try:
        assert chatgpt.trusted_executable(exe) is None
        assert chatgpt.find_codex(None, env={"PATH": str(exe.parent)}, home=nobody) is None
        assert chatgpt.find_codex(SimpleNamespace(codex_bin=str(exe)), env={}, home=nobody) is None
    finally:
        for d in tmp_path.iterdir():
            d.chmod(0o755)
    good = make_exe(tmp_path / "d/codex")
    link = tmp_path / "e/codex"
    link.parent.mkdir()
    link.symlink_to(good)
    assert chatgpt.trusted_executable(link) == str(link)  # the path found is kept, not its target


def test_doctor_with_a_hostile_path_runs_nothing(tmp_path, monkeypatch):
    work = tmp_path / "work"
    marker = tmp_path / "ran"
    exe = work / "codex"
    work.mkdir()
    exe.write_text(f"#!/bin/sh\ntouch {marker}\necho Logged in using ChatGPT\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.chdir(work)
    monkeypatch.setattr(chatgpt, "_candidate_dirs", lambda home: [])  # exercise only PATH
    expected = "lookup skipped" if chatgpt.ownership_issue() else "not found"
    for path in [".", ""]:
        monkeypatch.setenv("PATH", path)
        monkeypatch.delenv("FREEFALL_CODEX_BIN", raising=False)
        line, _ = chatgpt_plan_check(Config(provider="chatgpt:"), status=unexpected_status)
        assert expected in line
    assert not marker.exists()


@pytest.mark.parametrize(
    "rc,out,expected",
    [
        (0, "Logged in using ChatGPT", "chatgpt"),
        (0, "Logged in using an API key - sk-proj-***ABCDE", "api-key"),
        (1, "Not logged in", "signed-out"),
        (0, "something new", "unknown"),
    ],
)
def test_login_status_is_a_category_never_the_output(rc, out, expected):
    run = lambda argv: SimpleNamespace(returncode=rc, stdout=out, stderr="")  # noqa: E731
    assert chatgpt.login_status("/x/codex", run) == expected
    assert chatgpt.login_status("/x/codex", lambda argv: None) == "unknown"


def test_login_status_runs_only_the_cli(codex):
    assert chatgpt.login_status(codex.exe) == "chatgpt"
    assert [e["argv"] for e in codex.entries()] == [["login", "status"]]
    env = set(codex.entries()[0]["env"]) - {"CODEX_STUB_LOG", "CODEX_STUB_MODE"}
    assert env <= chatgpt._ENV_KEEP | {"PATH"} | {k for k in env if k.startswith("LC_")}


def test_doctor_reports_presence_and_sign_in_without_tokens(codex):
    cfg = Config(provider="chatgpt:", codex_bin=codex.exe)
    line, fix = chatgpt_plan_check(cfg)
    assert "signed in with ChatGPT" in line and codex.exe in line and fix is None
    codex.mode("api-key")
    line, fix = chatgpt_plan_check(cfg)
    assert "codex login" in fix
    assert "API key" in line and "sk-" not in line and "1234" not in line  # the CLI's masked key is never echoed
    codex.mode("signed-out")
    line, fix = chatgpt_plan_check(cfg)
    assert "not signed in" in line and "codex login" in fix


@pytest.mark.parametrize("provider", ["fake:demo", "chatgpt:", "codex:"])
def test_doctor_missing_cli_with_ownership_checks(monkeypatch, provider):
    monkeypatch.setattr(chatgpt, "ownership_issue", lambda: None)
    line, fix = chatgpt_plan_check(Config(provider=provider), find=lambda cfg: None, status=unexpected_status)
    assert "Codex CLI not found" in line and "ownership" not in line
    if provider == "fake:demo":
        assert fix is None
    else:
        assert fix == chatgpt.INSTALL_HINT and "Install it yourself" in fix and "never" not in fix


def test_chatgpt_needs_no_api_key_and_no_model():
    assert _key_vendor("chatgpt:") is None and _key_vendor("codex:gpt-5") is None
    p = get_provider("chatgpt:", Config(codex_bin="/nonexistent/codex"))
    assert p.name == "chatgpt:default" and p.codex_bin is None and p.coordinate_space == "pixels"
    assert get_provider("chatgpt:some-model", Config()).name == "chatgpt:some-model"


def test_missing_cli_fails_with_plain_words():
    p = get_provider("chatgpt:", Config(codex_bin="/nonexistent/codex"))
    with pytest.raises(ProviderError, match="could not find a trusted Codex CLI"):
        collect(p)


# ------------------------------------------------------------------------ lockdown
def test_launch_argv_turns_off_tools_and_mcp_servers(codex):
    argv = chatgpt.launch_argv(codex.exe)
    disabled = {argv[i + 1] for i, a in enumerate(argv) if a == "--disable"}
    assert argv[:2] == [codex.exe, "app-server"]
    assert {
        "shell_tool",
        "unified_exec",
        "apps",
        "plugins",
        "web_search_request",
        "view_image",
        "multi_agent",
        "image_generation",
    } == disabled  # only names this Codex knows: unknown ones make it refuse to start
    assert "fast_mode" not in disabled
    assert "omit_skill_descriptions" not in argv
    assert 'web_search="disabled"' in argv
    assert "mcp_servers.demo-server.enabled=false" in argv
    assert "mcp_servers.already-off.enabled=false" in argv  # off in the config is not proof: override it too
    assert chatgpt.disabled_mcp_servers(argv) == {"demo-server", "already-off"}
    # Discovery ran with the app-server's own --disable flags: with plugins off,
    # the plugin's server is gone, and an override for it would stop Codex starting.
    mcp_run = next(e["argv"] for e in codex.entries() if "mcp" in e.get("argv", []))
    assert mcp_run[-3:] == ["mcp", "list", "--json"] and "plugins" in mcp_run
    assert not any("plugin-server" in a for a in argv)


def test_brief_skill_catalog_is_scoped_to_supported_codex_processes():
    calls = []

    def run(argv):
        calls.append(argv)
        if argv[1:] == ["features", "list"]:
            return SimpleNamespace(
                returncode=0, stdout="shell_tool stable true\nomit_skill_descriptions under development false\n"
            )
        assert argv[-3:] == ["mcp", "list", "--json"]
        return SimpleNamespace(returncode=0, stdout='[{"name":"example"}]')

    argv = chatgpt.launch_argv("/x/codex", run)
    flags = calls[1][1:-3]
    assert flags == ["--disable", "shell_tool", "--enable", "omit_skill_descriptions"]
    assert argv[2 : 2 + len(flags)] == flags
    assert chatgpt.disabled_mcp_servers(argv) == {"example"}
    assert len(calls) == 2


def test_plugin_servers_seen_without_the_disable_flags_would_break_the_launch(codex):
    """The real bug this guards: listing MCP servers without --disable plugins
    names plugin servers the app-server never loads; Codex then refuses to start."""
    full = chatgpt.mcp_server_names(codex.exe)
    assert "plugin-server" in full
    argv = chatgpt.launch_argv(codex.exe)
    bad = argv + ["-c", "mcp_servers.plugin-server.enabled=false"]

    async def go(a):
        try:
            await chatgpt.shared_client(a, None)
        finally:
            await chatgpt.close_all()

    with pytest.raises(ProviderError, match="invalid transport"):
        asyncio.run(go(bad))
    asyncio.run(go(argv))  # the real command line starts and passes the MCP check


def test_a_codex_that_cannot_turn_off_the_shell_is_refused(codex, monkeypatch):
    codex.mode("no-shell-feature")
    with pytest.raises(ProviderError, match="cannot turn off shell_tool"):
        chatgpt.launch_argv(codex.exe)


def test_mcp_server_names_that_cannot_be_turned_off_are_refused():
    def run(argv):
        if argv[1:3] == ["features", "list"]:
            return SimpleNamespace(returncode=0, stdout="shell_tool stable true\n", stderr="")
        return SimpleNamespace(returncode=0, stdout=json.dumps([{"name": "my.server", "enabled": True}]), stderr="")

    with pytest.raises(ProviderError, match="my.server"):
        chatgpt.launch_argv("/x/codex", run)


@pytest.mark.parametrize("mode", ["mcp-list-fails", "mcp-list-garbage"])
def test_mcp_list_that_cannot_be_read_stops_the_launch(codex, monkeypatch, mode):
    codex.mode(mode)
    with pytest.raises(ProviderError, match="could not list Codex MCP servers"):
        chatgpt.launch_argv(codex.exe)
    with pytest.raises(ProviderError, match="could not list Codex MCP servers"):
        collect(provider_for(codex))
    assert not any(e.get("argv", [None])[0] == "app-server" for e in codex.entries())  # never started


@pytest.mark.parametrize(
    "stdout,rc",
    [
        ("", 0),
        ("{}", 0),
        ('{"name": "x"}', 0),
        ('[{"enabled": true}]', 0),
        ('[{"name": 3}]', 0),
        ('["x"]', 0),
        (None, 0),
        ("[]", 2),
    ],
)
def test_mcp_names_are_all_or_nothing(stdout, rc):
    run = lambda argv: SimpleNamespace(returncode=rc, stdout=stdout, stderr="")  # noqa: E731
    assert chatgpt.mcp_server_names("/x/codex", run) is None
    assert chatgpt.mcp_server_names("/x/codex", lambda argv: None) is None
    ok = lambda argv: SimpleNamespace(returncode=0, stdout="[]", stderr="")  # noqa: E731
    assert chatgpt.mcp_server_names("/x/codex", ok) == []


@pytest.mark.parametrize(
    "mode,match",
    [
        ("mcp-still-on", "'plugin-server' is still on"),
        ("mcp-status-unsupported", "could not confirm that Codex MCP servers are off"),
    ],
)
def test_app_server_must_prove_no_mcp_server_is_on(codex, monkeypatch, mode, match):
    codex.mode(mode)
    with pytest.raises(ProviderError, match=match):
        collect(provider_for(codex))
    sent = [e["in"].get("method") for e in codex.entries() if "in" in e]
    assert "mcpServerStatus/list" in sent and "thread/start" not in sent  # stopped before any model turn


def test_codex_gets_a_trimmed_environment_and_no_api_keys(codex, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-for-codex-0000")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-0000")
    monkeypatch.setenv("FREEFALL_APP_KEYS", "OPENAI_API_KEY")
    monkeypatch.setenv("PATH", f".:{codex.home}/bin:/usr/bin")
    collect(provider_for(codex))
    runs = [e for e in codex.entries() if "argv" in e]
    kinds = {
        "features"
        if e["argv"][:1] == ["features"]
        else "app-server"
        if e["argv"][:1] == ["app-server"]
        else "mcp"
        if "mcp" in e["argv"]
        else "other"
        for e in runs
    }
    assert kinds == {"features", "mcp", "app-server"}
    for e in runs:
        assert not {"OPENAI_API_KEY", "OPENROUTER_API_KEY", "FREEFALL_APP_KEYS"} & set(e["env"]), e["argv"]
        assert all(os.path.isabs(d) for d in e["path"].split(os.pathsep)), e["path"]
        assert e["cwd"] in (str(Path.home().resolve()), str((codex.home / "data" / "chatgpt-workdir").resolve()))


def test_tool_lines_are_cleaned_and_capped():
    assert chatgpt.split_lines({"lines": ["press cmd+t", " ", 3, "a\nb", "  wait 10  "]}) == [
        "press cmd+t",
        "a",
        "b",
        "wait 10",
    ]
    assert chatgpt.split_lines({"lines": 'done "x"'}) == ['done "x"']
    assert chatgpt.split_lines({"nope": 1}) == [] and chatgpt.split_lines(None) == []
    assert len(chatgpt.split_lines({"lines": ["wait 1"] * 100})) == chatgpt.MAX_LINES_PER_CALL
    assert len(chatgpt.split_lines({"lines": ["x" * 5000]})[0]) == chatgpt.MAX_LINE_CHARS


def test_input_keeps_images_in_memory_and_prompt_in_instructions():
    instructions, items = chatgpt.build_input(MSGS, [FRAME])
    assert instructions.startswith(chatgpt.TOOL_PREAMBLE) and instructions.endswith("SYSTEM PROMPT")
    assert items[0] == {"type": "image", "url": FRAME.data_url()}  # a data URL: no screenshot file on disk
    assert items[1]["type"] == "text" and items[1]["text"] == "Task: open a new Safari tab"


# ----------------------------------------------------------- in-memory transport
class MemoryTransport(chatgpt.Transport):
    """Codex on the other end of two queues, driven by a test coroutine."""

    def __init__(self):
        self.to_codex: asyncio.Queue = asyncio.Queue()
        self.from_codex: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []

    async def send(self, msg):
        self.sent.append(msg)
        await self.to_codex.put(msg)

    async def recv(self):
        return await self.from_codex.get()

    async def close(self):
        await self.from_codex.put(None)


async def fake_codex(t: MemoryTransport, on_turn, on_steer=None):
    thread_no = turn_no = 0
    while True:
        msg = await t.to_codex.get()
        m, rid = msg.get("method"), msg.get("id")
        if m == "initialize":
            await t.from_codex.put({"id": rid, "result": {}})
        elif m == "account/read":
            await t.from_codex.put({"id": rid, "result": {"account": {"type": "chatgpt", "planType": "plus"}}})
        elif m == "mcpServerStatus/list":
            await t.from_codex.put({"id": rid, "result": {"data": [], "nextCursor": None}})
        elif m == "thread/start":
            thread_no += 1
            thread = "T" if thread_no == 1 else f"T{thread_no}"
            await t.from_codex.put({"id": rid, "result": {"thread": {"id": thread}}})
        elif m == "turn/start":
            turn_no += 1
            turn = "U" if turn_no == 1 else f"U{turn_no}"
            await t.from_codex.put({"id": rid, "result": {"turn": {"id": turn, "status": "inProgress", "items": []}}})
            await on_turn(t)
        elif m == "turn/steer" and on_steer:
            await on_steer(t, msg)
        elif m in ("turn/interrupt", "thread/unsubscribe"):
            await t.from_codex.put({"id": rid, "result": {}})


def run_memory(on_turn, consume, on_steer=None):
    async def go():
        t = MemoryTransport()
        peer = asyncio.create_task(fake_codex(t, on_turn, on_steer))
        p = chatgpt.ChatGPTProvider("", argv=["codex", "app-server"], transport_factory=lambda argv, cwd: t)
        try:
            return await consume(p), t
        finally:
            peer.cancel()
            await chatgpt.close_all()

    return asyncio.run(go())


def note(method, **params):
    return {"method": method, "params": {"threadId": "T", "turnId": "U", **params}}


def requests(t, method):
    return [msg["params"] for msg in t.sent if msg.get("method") == method]


async def read_turn(p, messages=MSGS):
    return [line async for line in p.stream(messages)]


async def waiting_turn(t):
    pass


async def start_waiting(p):
    stream = asyncio.create_task(read_turn(p))
    async with asyncio.timeout(2):
        while not p.can_steer:
            if stream.done():
                pytest.fail(f"turn ended before the first update: {stream.result()}")
            await asyncio.sleep(0)
    return stream


def tool_request(line, **params):
    return {
        "id": 1000,
        **note("item/tool/call", callId="call", tool=chatgpt.TOOL_NAME, arguments={"lines": [line]}, **params),
    }


def test_prepared_thread_requires_matching_instructions_and_is_claimed_only_once():
    async def turn(t):
        turns = requests(t, "turn/start")
        thread = turns[-1]["threadId"]
        turn = "U" if len(turns) == 1 else "U2"
        await t.from_codex.put(tool_request('done "ok"', threadId=thread, turnId=turn))
        await t.from_codex.put(note("turn/completed", threadId=thread, turn={"id": turn, "status": "completed"}))

    async def consume(base):
        warm = base.prepare_task("Guide only")
        assert base.prepare_task("Guide only") is warm
        await warm
        first = base.for_task()
        assert await read_turn(first)  # prompt changed, never send input on the Guide thread
        await first.aclose()
        await base.prepare_task(MSGS[0].content)
        second = base.for_task()
        assert await read_turn(second)
        await second.aclose()
        await base.prepare_task(MSGS[0].content)
        await base.aclose()  # disconnect before claiming the standby

    _, t = run_memory(turn, consume)
    assert [p["threadId"] for p in requests(t, "turn/start")] == ["T2", "T3"]
    assert [p["threadId"] for p in requests(t, "thread/unsubscribe")] == ["T", "T2", "T3", "T4"]


@pytest.mark.parametrize("cancel", ["turn", "warmup", "close"])
def test_cold_start_cancellation_does_not_poison_the_next_turn(cancel):
    async def turn(t):
        await t.from_codex.put(tool_request('done "revised"'))
        await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))

    async def consume(base):
        started, release = asyncio.Event(), asyncio.Event()
        connect = base._client

        async def cold_start():
            started.set()
            await release.wait()
            return await connect()

        base._client = cold_start
        warm = base.prepare_task(MSGS[0].content)
        planner = base.for_task()
        await started.wait()
        first = asyncio.create_task(read_turn(planner))
        await asyncio.sleep(0)
        assert planner._busy
        if cancel == "turn":
            first.cancel()  # The brain interrupts the old stream on a correction.
            with pytest.raises(asyncio.CancelledError):
                await first
            assert not warm.cancelled()
            release.set()
            first = asyncio.create_task(read_turn(planner))
        elif cancel == "warmup":
            warm.cancel()
        else:
            await planner.aclose()
            assert warm.cancelled()
            assert await first == []
            return
        assert await first == ['done "revised"\n']
        assert planner._preparing is None
        await planner.aclose()

    _, t = run_memory(turn, consume)
    assert len(requests(t, "turn/start")) == int(cancel != "close")


def test_task_reuses_only_its_thread_and_discards_late_events():
    async def turn(t):
        turns = requests(t, "turn/start")
        thread = turns[-1]["threadId"]
        current = "U" if len(turns) == 1 else f"U{len(turns)}"
        if len(turns) == 2:
            await t.from_codex.put(tool_request("press return"))  # late: same thread, previous turn
            await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))
        await t.from_codex.put(note("item/agentMessage/delta", threadId=thread, turnId=current, delta="wait 10"))
        await t.from_codex.put(
            {"method": "turn/completed", "params": {"threadId": thread, "turn": {"id": current, "status": "completed"}}}
        )

    async def consume(base):
        first, second = base.for_task(), base.for_task()
        changed = [Message("system", "new boundaries"), MSGS[1]]
        for p, messages in ((first, MSGS), (first, MSGS), (second, MSGS), (first, changed), (base, MSGS), (base, MSGS)):
            assert await read_turn(p, messages) == ["wait 10\n"]
        await first.aclose()
        await second.aclose()
        with pytest.raises(ProviderError, match="closed"):
            await read_turn(first)

    _, t = run_memory(turn, consume)
    assert [p["threadId"] for p in requests(t, "turn/start")] == ["T", "T", "T2", "T3", "T4", "T5"]
    assert {p["threadId"] for p in requests(t, "thread/unsubscribe")} == {"T", "T2", "T3"}
    assert all(p["ephemeral"] and p["sandbox"] == "read-only" for p in requests(t, "thread/start"))
    assert not requests(t, "turn/interrupt")
    assert any(msg.get("id") == 1000 and "error" in msg for msg in t.sent)


@pytest.mark.parametrize("echo_first", [True, False])
def test_steer_accepts_only_the_corresponding_user_message_and_turn(echo_first):
    async def update(t, msg):
        echo = note("item/started", item={"type": "userMessage", "clientId": msg["params"]["clientUserMessageId"]})
        reply = {"id": msg["id"], "result": {"turnId": "U"}}
        for event in [echo, reply] if echo_first else [reply, echo]:
            await t.from_codex.put(event)
            await asyncio.sleep(0)
        await t.from_codex.put(tool_request("press tab"))
        await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))

    async def consume(base):
        p = base.for_task()
        assert not await p.steer("too soon")
        stream = await start_waiting(p)
        assert not base.can_steer
        assert await p.steer("new screen", images=[FRAME])
        assert await stream == ["press tab\n"]
        assert not await p.steer("too late")
        await p.aclose()

    _, t = run_memory(waiting_turn, consume, update)
    (params,) = requests(t, "turn/steer")
    assert params["expectedTurnId"] == "U" and params["threadId"] == "T"
    assert params["input"] == [
        {"type": "image", "url": FRAME.data_url()},
        {"type": "text", "text": "new screen", "text_elements": []},
    ]
    assert not requests(t, "turn/interrupt")


@pytest.mark.parametrize(
    "race", ["call", "text", "completion", "error", "no-echo", "old-turn", "unsupported", "timeout"]
)
def test_unconfirmed_update_never_releases_old_commands(race, monkeypatch):
    monkeypatch.setattr(chatgpt, "STEER_TIMEOUT_S", 0.1)

    async def update(t, msg):
        if race == "timeout":
            return
        if race == "unsupported":
            await t.from_codex.put({"id": msg["id"], "error": {"message": "unknown method"}})
        else:
            await t.from_codex.put({"id": msg["id"], "result": {"turnId": "old" if race == "old-turn" else "U"}})
        await t.from_codex.put(note("item/started", item={"type": "userMessage", "clientId": "different"}))
        if race == "no-echo":
            return
        if race == "completion":
            await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))
        if race == "text":
            await t.from_codex.put(note("item/agentMessage/delta", delta="press return"))
        if race == "error":
            await t.from_codex.put(note("error", willRetry=False, error={"message": "failed"}))
        await t.from_codex.put(tool_request("press return"))
        await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))

    async def consume(base):
        p = base.for_task()
        stream = await start_waiting(p)
        assert not await p.steer("change the task")
        assert not stream.done()  # the brain can set its interrupt before the stream ends
        assert await stream == []
        assert not p.can_steer
        await p.aclose()

    _, t = run_memory(waiting_turn, consume, update)
    assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]
    assert requests(t, "thread/unsubscribe") == [{"threadId": "T"}]


def test_closing_a_task_interrupts_and_abandons_its_pending_turn():
    async def consume(base):
        p = base.for_task()
        stream = await start_waiting(p)
        with pytest.raises(ProviderError, match="already planning"):
            await read_turn(p)
        await p.aclose()
        assert not p.can_steer
        assert await stream == []

    _, t = run_memory(waiting_turn, consume)
    assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]
    assert requests(t, "thread/unsubscribe") == [{"threadId": "T"}]


def test_after_first_output_no_steering_and_cancellation_replaces_the_thread():
    async def turn(t):
        if len(requests(t, "turn/start")) == 1:
            await t.from_codex.put(tool_request("press tab"))
        else:
            await t.from_codex.put(tool_request("wait 10", threadId="T2", turnId="U2"))
            await t.from_codex.put(note("turn/completed", threadId="T2", turn={"id": "U2", "status": "completed"}))

    async def consume(base):
        p = base.for_task()
        stream = p.stream(MSGS)
        assert await anext(stream) == "press tab\n"
        assert not p.can_steer and not await p.steer("too late")
        await stream.aclose()
        assert await read_turn(p) == ["wait 10\n"]
        await p.aclose()

    _, t = run_memory(turn, consume)
    assert not requests(t, "turn/steer")
    assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]
    assert [p["threadId"] for p in requests(t, "turn/start")] == ["T", "T2"]


def test_cancelling_steer_cannot_allow_an_old_call():
    arrived = asyncio.Event()

    async def update(t, msg):
        await t.from_codex.put(tool_request("press return"))
        arrived.set()  # no RPC acknowledgement

    async def consume(base):
        p = base.for_task()
        stream = await start_waiting(p)
        correction = asyncio.create_task(p.steer("change the task"))
        await arrived.wait()
        assert not p.can_steer
        correction.cancel()
        with pytest.raises(asyncio.CancelledError):
            await correction
        assert await stream == []
        await p.aclose()

    _, t = run_memory(waiting_turn, consume, update)
    assert requests(t, "turn/interrupt") == [{"threadId": "T", "turnId": "U"}]


def test_tool_call_lines_stream_out_and_codex_gets_an_answer():
    async def turn(t):
        await t.from_codex.put(note("item/started", item={"type": "reasoning", "id": "r"}))
        await t.from_codex.put(
            {
                "id": 7,
                **note(
                    "item/tool/call",
                    callId="c",
                    tool="freefall_commands",
                    arguments={"lines": ["press cmd+t", 'done "ok"']},
                ),
            }
        )
        await t.from_codex.put(note("item/agentMessage/delta", itemId="a", delta="All queued."))
        await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))

    async def consume(p):
        return [c async for c in p.stream(MSGS, images=[FRAME])]

    chunks, t = run_memory(turn, consume)
    assert chunks == ["press cmd+t\n", 'done "ok"\n']  # the chat text after the tool call is not a command
    answer = next(m for m in t.sent if m.get("id") == 7)
    assert answer["result"]["success"] is True and answer["result"]["contentItems"][0]["type"] == "inputText"
    start = next(m for m in t.sent if m.get("method") == "thread/start")["params"]
    assert start["sandbox"] == "read-only" and start["approvalPolicy"] == "never" and start["ephemeral"] is True
    assert [tool["name"] for tool in start["dynamicTools"]] == ["freefall_commands"]
    init = next(m for m in t.sent if m.get("method") == "initialize")["params"]
    assert init["capabilities"] == {"experimentalApi": True}
    assert not any(m.get("method") == "turn/interrupt" for m in t.sent)  # completed turns are not interrupted


def test_a_cancelled_request_is_cancelled_at_every_loop_step():
    """CodexClient.request (thread/start, turn/start) cancelled at each loop
    step around Codex's immediate reply: a cancel the task accepted always
    ends in CancelledError, never in a returned reply."""

    class Echo(MemoryTransport):
        async def send(self, msg):
            await super().send(msg)
            if "id" in msg and "method" in msg:
                self.from_codex.put_nowait({"id": msg["id"], "result": {"ok": True}})

    async def go():
        t = Echo()
        client = chatgpt.CodexClient(t)
        client._reader = asyncio.create_task(client._read_loop())
        lost = []
        try:
            for step in range(12):
                task = asyncio.create_task(client.request("ping", {}, timeout=5))
                for _ in range(step):
                    await asyncio.sleep(0)
                if not task.cancel():
                    continue  # it had already finished: nothing to drop
                try:
                    await task
                    lost.append(step)
                except asyncio.CancelledError:
                    pass
        finally:
            await client.close()
        return lost

    assert asyncio.run(go()) == []


@pytest.mark.parametrize("phase", ["thread/start", "turn/start", "active"])
def test_stop_observation_retires_even_late_start_ids(phase):
    async def go():
        t = MemoryTransport()
        client = chatgpt.CodexClient(t)
        client.account = {"type": "chatgpt"}
        client._reader = asyncio.create_task(client._read_loop())
        p = chatgpt.ChatGPTProvider()
        p._connection = client
        try:
            async with asyncio.timeout(2):
                read = asyncio.create_task(p.read_screen(MSGS, [FRAME], {}))
                for method, result in (
                    ("thread/start", {"thread": {"id": "T"}}),
                    ("turn/start", {"turn": {"id": "U"}}),
                ):
                    start = await t.to_codex.get()
                    assert start["method"] == method
                    if phase == method:
                        break
                    await t.from_codex.put({"id": start["id"], "result": result})
                if phase == "active":
                    queue = client._threads["T"]
                    queue.put_nowait(note("item/started", item={"type": "reasoning"}))
                    while not queue.empty():
                        await asyncio.sleep(0)
                read.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await read  # immediate, before we let the RPC complete
                assert not client._threads
                if phase != "active":
                    await t.from_codex.put({"id": start["id"], "result": result})
                for _ in range(1 if phase == "thread/start" else 2):
                    cleanup = await t.to_codex.get()
                    await t.from_codex.put({"id": cleanup["id"], "result": {}})
                assert requests(t, "thread/unsubscribe") == [{"threadId": "T"}]
                turns = requests(t, "turn/interrupt")
                assert turns == ([] if phase == "thread/start" else [{"threadId": "T", "turnId": "U"}])
                if phase == "active":
                    assert t.sent[-2]["method"] == "turn/interrupt"
        finally:
            await client.close()

    asyncio.run(go())


@pytest.mark.parametrize("disconnect", [False, True])
def test_abandoned_start_without_a_reply_is_reaped(monkeypatch, disconnect):
    if not disconnect:
        monkeypatch.setattr(chatgpt, "LATE_START_S", 0.01)

    async def go():
        t = MemoryTransport()
        client = chatgpt.CodexClient(t)
        client._reader = asyncio.create_task(client._read_loop())
        with pytest.raises(ProviderError, match="did not answer"):
            await client.request("thread/start", {}, timeout=0)
        assert client._pending
        if disconnect:
            await client.close()
        async with asyncio.timeout(1):
            while client._pending:
                await asyncio.sleep(0)
        assert not client._cleanup
        if not disconnect:
            await client.close()

    asyncio.run(go())


def test_a_cancel_that_lands_as_a_message_arrives_still_cancels_the_turn():
    """The brain cancels a speculative planner turn when step_done says the
    task is done. On Python 3.11, asyncio.wait_for dropped that cancel when
    Codex's next message (here turn/completed) arrived in the same loop step:
    the stream then ended normally and the brain waited forever for a turn
    it had cancelled. The cancel must win."""
    got: list[str] = []
    outcome: dict = {}

    async def turn(t):
        await t.from_codex.put(
            {
                "id": 7,
                **note("item/tool/call", callId="c", tool="freefall_commands", arguments={"lines": ['done "ok"']}),
            }
        )

    async def consume(p):
        async def read():
            async for chunk in p.stream(MSGS, images=[FRAME]):
                got.append(chunk)

        task = asyncio.create_task(read())
        while not got:
            await asyncio.sleep(0)
        for _ in range(5):
            await asyncio.sleep(0)  # the stream is back waiting for Codex's next message
        client = next(iter(chatgpt._CLIENTS.values()))
        # The message and the cancel in the same loop step: the turn is still
        # running when it is cancelled.
        client._threads["T"].put_nowait(note("turn/completed", turn={"id": "U", "status": "completed"}))
        assert task.cancel()
        try:
            await asyncio.wait_for(task, 5)
            outcome["result"] = "finished"
        except asyncio.CancelledError:
            outcome["result"] = "cancelled"

    run_memory(turn, consume)
    assert got == ['done "ok"\n']
    assert outcome["result"] == "cancelled"


@pytest.mark.parametrize(
    "item",
    [
        {"type": "commandExecution", "id": "c", "command": "ls"},
        {"type": "webSearch", "id": "w", "query": "x"},
        {"type": "mcpToolCall", "id": "m", "server": "s", "tool": "t"},
        {"type": "dynamicToolCall", "id": "d", "tool": "something_else"},
    ],
)
def test_any_other_tool_stops_the_step_and_interrupts_codex(item):
    async def turn(t):
        await t.from_codex.put(note("item/started", item=item))

    async def consume(p):
        with pytest.raises(ProviderError, match="does not allow"):
            async for _ in p.stream(MSGS):
                pass
        await asyncio.sleep(0.05)  # let the fire-and-forget interrupt go out

    _, t = run_memory(turn, consume)
    assert {"method": "turn/interrupt", "id": t.sent[-1]["id"], "params": {"threadId": "T", "turnId": "U"}} in t.sent


def test_approval_requests_are_cancelled():
    async def turn(t):
        await t.from_codex.put({"id": 9, **note("item/commandExecution/requestApproval", itemId="c", command="rm")})

    async def consume(p):
        with pytest.raises(ProviderError, match="does not allow"):
            async for _ in p.stream(MSGS):
                pass

    _, t = run_memory(turn, consume)
    assert {"id": 9, "result": {"decision": "cancel"}} in t.sent


# What Codex sent in public issue #1492: the API's JSON body as its message.
PLAN_MODEL_ERROR = json.dumps(
    {
        "type": "error",
        "status": 400,
        "error": {
            "type": "invalid_request_error",
            "message": "The 'gpt-6.1-terra' model is not supported when using Codex with a ChatGPT account.",
            "code": "model_not_found",
            "subreason": "chatgpt_account_model_not_supported",
        },
    },
    separators=(",", ":"),
)


@pytest.mark.parametrize(
    "model, hint",
    [
        ("", "Codex used the model in its own settings"),
        ("gpt-6.1-terra", 'Freefall asked Codex for "gpt-6.1-terra". Set the model to "default"'),
    ],
)
def test_a_model_the_plan_does_not_offer_reads_plainly_and_says_what_to_do(model, hint):
    async def turn(t):
        await t.from_codex.put(note("error", error={"message": PLAN_MODEL_ERROR}, willRetry=False))

    async def consume(p):
        p.model = model
        with pytest.raises(ProviderError) as caught:
            async for _ in p.stream(MSGS):
                pass
        return str(caught.value)

    text, _ = run_memory(turn, consume)
    assert text.startswith(
        "Codex error: The 'gpt-6.1-terra' model is not supported when using Codex with a ChatGPT account."
    )
    assert '{"type"' not in text and hint in text


def test_codex_error_keeps_plain_messages_and_cut_json():
    assert chatgpt.codex_error("Codex error", {"message": "rate limited"}, "") == "Codex error: rate limited"
    assert chatgpt.codex_error("Codex error", {}, "") == "Codex error: unknown"
    assert chatgpt.codex_error("Codex turn failed", "not a dict", None) == "Codex turn failed: unknown"
    # A prefix before the JSON stays; a body with no inner message stays raw.
    assert chatgpt.codex_error("Codex error", {"message": 'upstream 400: {"error":{"message":"bad"}}'}, "") == (
        "Codex error: upstream 400: bad"
    )
    assert chatgpt.codex_error("Codex error", {"message": '{"detail":1}'}, "") == 'Codex error: {"detail":1}'
    # A body cut short is not JSON: the raw text stays, and the hint still comes.
    cut = chatgpt.codex_error("Codex error", {"message": PLAN_MODEL_ERROR[:200]}, None)
    assert cut.startswith('Codex error: {"type":"error"') and 'Set the model to "default"' in cut


def test_stopping_mid_turn_interrupts_codex():
    """Esc twice cancels the brain's task while Codex is still thinking."""

    async def turn(t):
        await t.from_codex.put(
            {
                "id": 7,
                **note("item/tool/call", callId="c", tool="freefall_commands", arguments={"lines": ["press cmd+t"]}),
            }
        )

    async def consume(p):
        gen = p.stream(MSGS)
        first = await gen.__anext__()
        task = asyncio.ensure_future(gen.__anext__())
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.05)
        return first

    first, t = run_memory(turn, consume)
    assert first == "press cmd+t\n"
    assert any(m.get("method") == "turn/interrupt" for m in t.sent)


# ---------------------------------------------------------------- the stub process
def test_stub_process_round_trip_is_locked_down_on_the_wire(codex):
    p = provider_for(codex)
    out = collect(p)
    assert out == 'press cmd+t\ndone "opened a new Safari tab"\n'
    assert (p.timing.input_tokens, p.timing.output_tokens) == (1200, 30)
    entries = codex.entries()
    argvs = [e["argv"] for e in entries if "argv" in e]
    assert ["features", "list"] in argvs and any(a[-3:] == ["mcp", "list", "--json"] for a in argvs)
    assert not any(a[:2] == ["login", "status"] for a in argvs)  # sign-in comes from account/read
    sent = [e["in"] for e in entries if "in" in e]
    methods = [m.get("method") for m in sent]
    assert methods[:5] == ["initialize", "initialized", "account/read", "mcpServerStatus/list", "mcpServerStatus/list"]
    assert methods[5] == "thread/start"  # the MCP check (two pages) passes before any thread starts
    start = sent[methods.index("thread/start")]["params"]
    assert Path(start["cwd"]) == codex.home / "data" / "chatgpt-workdir"  # an empty folder, not the user's project
    assert oct(Path(start["cwd"]).stat().st_mode & 0o777) == "0o700"
    assert not list(Path(start["cwd"]).iterdir())


def test_signed_out_codex_fails_with_the_sign_in_hint(codex, monkeypatch):
    codex.mode("signed-out")
    with pytest.raises(ProviderError, match="not signed in.*codex login"):
        collect(provider_for(codex))


def test_shell_attempt_from_stub_fails_closed(codex, monkeypatch):
    codex.mode("shell")
    with pytest.raises(ProviderError, match="commandExecution"):
        collect(provider_for(codex))


def test_lines_written_as_text_still_go_to_the_parser(codex, monkeypatch):
    codex.mode("text")
    assert collect(provider_for(codex)) == 'press cmd+t\ndone "typed as text"\n'


def test_a_hung_turn_times_out_and_is_interrupted(codex, monkeypatch):
    codex.mode("hang")
    p = provider_for(codex, turn_timeout_s=0.5)

    async def go():
        try:
            with pytest.raises(ProviderError, match="longer than"):
                async for _ in p.stream(MSGS):
                    pass
            await asyncio.sleep(0.3)
        finally:
            await chatgpt.close_all()

    asyncio.run(go())
    assert any(e.get("in", {}).get("method") == "turn/interrupt" for e in codex.entries())


def test_codex_login_works_without_restarting_the_brain(codex):
    """Public #1533: a brain started while Codex was signed out kept that
    app-server, so `codex login` was ignored until Freefall restarted."""
    codex.mode("signed-out")
    p = provider_for(codex)

    async def go():
        try:
            for _ in range(2):
                with pytest.raises(ProviderError, match="not signed in"):
                    "".join([c async for c in p.stream(MSGS)])
            codex.mode("lines")  # the user runs `codex login`
            return "".join([c async for c in p.stream(MSGS)])
        finally:
            await chatgpt.close_all()

    assert asyncio.run(go()) == 'press cmd+t\ndone "opened a new Safari tab"\n'
    starts = [e for e in codex.entries() if e.get("argv", [None])[0] == "app-server"]
    assert len(starts) == 3  # each signed-out app-server was closed, not reused
    assert not chatgpt._CLIENTS or all(c.account for c in chatgpt._CLIENTS.values())


def test_one_codex_process_serves_many_turns(codex):
    p = provider_for(codex)

    async def go():
        try:
            return [("".join([c async for c in p.stream(MSGS)])) for _ in range(3)]
        finally:
            await chatgpt.close_all()

    assert len(asyncio.run(go())) == 3
    assert sum(1 for e in codex.entries() if e.get("argv", [None])[0] == "app-server") == 1


def test_task_recreates_its_thread_after_process_restart(codex):
    async def go():
        p = provider_for(codex).for_task()
        try:
            assert await read_turn(p)
            assert await read_turn(p)
            await chatgpt.close_all()
            assert await read_turn(p)
        finally:
            await p.aclose()
            await chatgpt.close_all()

    asyncio.run(go())
    methods = [e["in"].get("method") for e in codex.entries() if "in" in e]
    assert methods.count("thread/start") == 2
    assert methods.count("turn/start") == 3


# ------------------------------------------------- end to end: brain -> dry-run action
def jpeg_frame(seq=1):
    buf = BytesIO()
    Image.new("RGB", (1280, 800), "white").save(buf, "JPEG")
    return HEADER.pack(1, 0.5, seq) + buf.getvalue()


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


def test_open_a_new_safari_tab_reaches_a_dry_run_action_on_fixture_app(codex):
    """The done check: speech-free text task -> Freefall brain -> chatgpt: provider ->
    stub Codex app-server -> freefall_commands tool -> safety gate -> dry-run
    command for the FixtureApp client, acknowledged, task done."""
    cfg = Config(provider="chatgpt:", decider="local", codex_bin=codex.exe, data_dir=str(codex.home / "data"))

    async def run():
        hub = Hub(cfg)
        events = []
        try:
            with TemporaryDirectory(dir="/tmp") as tmp:
                async with (
                    unix_serve(hub.websocket, tmp + "/ws"),
                    unix_connect(tmp + "/ws", uri="ws://localhost/v1/session") as ws,
                ):
                    await send(
                        ws,
                        "session.create",
                        mode="dry-run",
                        modes=["dry-run", "background", "drive"],
                        target_app="FixtureApp",
                    )
                    await ws.send(jpeg_frame())
                    await send(ws, "input.text.append", text="open a new Safari tab")
                    async with asyncio.timeout(15):
                        while True:
                            ev = json.loads(await ws.recv())
                            events.append(ev)
                            d = ev["data"]
                            if ev["type"] == "computer.commands":
                                for c in d["cmds"]:
                                    await send(
                                        ws,
                                        "computer.command.results",
                                        results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)],
                                    )
                            elif ev["type"] == "error":
                                raise AssertionError(d)
                            elif ev["type"] == "task.updated" and d.get("state") in ("done", "stopped", "failed"):
                                break
        finally:
            await chatgpt.close_all()
        return events

    events = asyncio.run(run())
    final = [e["data"] for e in events if e["type"] == "task.updated"][-1]
    assert final["state"] == "done", final
    cmds = [c for e in events if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
    assert [c["line"] for c in cmds] == ["press cmd+t", 'done "opened a new Safari tab"']
    safety = [e["data"] for e in events if e["type"] == "computer.safety.finished"]
    assert safety and all(s["outcome"] == "allow" for s in safety)  # the same gate as every provider
    created = next(e["data"] for e in events if e["type"] == "session.created")
    assert created.get("mode", "dry-run") == "dry-run"
    sent = [e["in"] for e in codex.entries() if "in" in e]
    tool_answers = [m for m in sent if "result" in m and "contentItems" in m["result"]]
    assert len(tool_answers) == 1
    print(
        f"\nDONE CHECK: {len(cmds)} dry-run command(s) {[c['line'] for c in cmds]}, "
        f"{len(safety)} safety check(s) allow, final state {final['state']}"
    )


def test_chatgpt_provider_rejects_an_api_key_before_any_task_or_image(codex):
    codex.mode("api-key")
    with pytest.raises(ProviderError, match="API key billing is disabled"):
        collect(provider_for(codex))
    assert not any(e.get("in", {}).get("method") in ("thread/start", "turn/start") for e in codex.entries())


def test_account_update_drops_pending_tool_calls_and_the_old_session():
    async def turn(t):
        t.from_codex.put_nowait({"method": "account/updated", "params": {"authMode": None}})
        t.from_codex.put_nowait(tool_request("click 41 29"))

    async def consume(p):
        planner = p.for_task()
        with pytest.raises(ProviderError, match="account changed|not running|stopped"):
            await read_turn(planner)
        assert not planner.can_steer
        with pytest.raises(ProviderError, match="account changed"):
            await read_turn(planner)
        await planner.aclose()

    _, t = run_memory(turn, consume)
    assert len(requests(t, "turn/start")) == 1


def test_hold_generation_retires_old_thread_and_auto_effort_only_escalates_for_recovery():
    from test_codex_feedback import reply, screen

    async def turn(t):
        n = len(requests(t, "turn/start"))
        reply(t, 'done "ok"', "U" if n == 1 else f"U{n}")

    async def consume(p):
        p.effort = "auto"
        planner = p.for_task()
        for i in range(3):
            planner.set_recovery(i == 1)
            frame = screen(hold_generation=i // 2)
            assert [line async for line in planner.stream(MSGS, images=[frame])]
        await planner.aclose()

    _, t = run_memory(turn, consume)
    turns = requests(t, "turn/start")
    assert [turn["threadId"] for turn in turns] == ["T", "T", "T2"]
    assert [turn["effort"] for turn in turns] == ["low", "medium", "low"]
