"""Run the CLI and workspace adapters against isolated desktop/session doubles."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]


class LiveWorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.config = self.root / "config"
        self.events = self.root / "events"
        self.desktop = self.root / "desktop.json"
        self.desktop.write_text(json.dumps({
            "current": "home", "desktops": [[0, "home", "Home"]],
        }))
        self.env = dict(os.environ, XDG_CONFIG_HOME=str(self.config),
                        PATH=f"{self.bin}:{os.environ['PATH']}", TEST_ROOT=str(self.root))
        for name in ("TMUX", "TMUX_PANE", "CTX_SKIP_KDE"):
            self.env.pop(name, None)
        self.fake("ctxdctl", """#!/usr/bin/env bash
[[ "$1" == ping ]] && exit 0
printf '%s %s\n' "$1" "${2:-}" >> "$TEST_ROOT/events"
""")
        self.fake("busctl", """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

root = Path(os.environ["TEST_ROOT"])
args = sys.argv[1:]
assert args[:3] == ["--user", "--timeout=3s", "--json=short"]
action, service, path, interface, prop, *params = args[3:]
assert (service, path, interface) == (
    "org.kde.KWin", "/VirtualDesktopManager", "org.kde.KWin.VirtualDesktopManager")
if (root / "fail-kwin").exists():
    sys.exit(1)
file = root / "desktop.json"
data = json.loads(file.read_text())
if action == "get-property":
    print(json.dumps({"type": {"current": "s", "desktops": "a(iss)"}[prop],
                      "data": data[prop]}))
elif action == "call":
    sig, idx, name = params
    assert prop == "createDesktop" and sig == "us" and int(idx) == len(data["desktops"])
    data["desktops"].append([int(idx), "id-" + name.removeprefix("CTX: "), name])
elif action == "set-property":
    sig, value = params
    assert prop == "current" and sig == "s"
    if (root / ("reject-" + value)).exists():
        sys.exit(1)
    data["current"] = value
    with (root / "events").open("a") as log:
        print("desktop " + value, file=log)
else:
    sys.exit(2)
file.write_text(json.dumps(data))
""")
        self.fake("tmux", """#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == -L && "$2" == ctx-workspaces ]]
shift 2
action="$1"
case "$action" in
  has-session)
    [[ "$2" == -t && "$3" == =ctx-* && -f "$TEST_ROOT/${3#=}" ]]
    ;;
  new-session)
    [[ "$2" == -d && "$3" == -s && "$4" == ctx-* && ! -e "$TEST_ROOT/$4" ]]
    : > "$TEST_ROOT/$4"
    printf 'created %s\n' "$4" >> "$TEST_ROOT/events"
    ;;
  list-sessions)
    for path in "$TEST_ROOT"/ctx-*; do
      [[ "$path" == *.attached ]] && continue
      count=0
      [[ ! -f "$path.attached" ]] || count=1
      printf '%s %s\n' "${path##*/}" "$count"
    done
    ;;
  attach-session|switch-client)
    [[ "$2" == -t && "$3" == =ctx-* && -f "$TEST_ROOT/${3#=}" ]]
    : > "$TEST_ROOT/${3#=}.attached"
    printf '%s %s\n' "$action" "${3#=}" >> "$TEST_ROOT/events"
    ;;
  *) exit 42 ;;
esac
""")
        self.fake("konsole", """#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == --separate && "$2" == -e && -z "${TMUX:-}" && -z "${TMUX_PANE:-}" ]]
shift 2
printf 'konsole %s\n' "$3" >> "$TEST_ROOT/events"
exec "$@"
""")
        for name in ("kde", "tmux"):
            dst = self.bin / f"ctx-workspace-{name}"
            shutil.copyfile(REPO / "adapters" / f"workspace-{name}", dst)
            dst.chmod(0o700)

    def fake(self, name, body):
        path = self.bin / name
        path.write_text(body)
        path.chmod(0o700)

    def ctx(self, *args, ok=True, **env):
        result = subprocess.run(["bash", str(REPO / "src" / "ctx"), *args],
                                env=self.env | env, cwd=self.root, text=True,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result

    def test_switch_away_and_back_reuses_live_desktop_and_terminal(self):
        self.ctx("new", "A")
        self.ctx("new", "B", TMUX="from-another-client", TMUX_PANE="%1")
        self.ctx("switch", "a")
        # It remains possible to refocus the active context after manually
        # selecting a different desktop, without re-running CTX lifecycle.
        data = json.loads(self.desktop.read_text())
        self.assertEqual(data["current"], "id-a")
        self.assertEqual([d[2] for d in data["desktops"]], ["Home", "CTX: a", "CTX: b"])
        data["current"] = "home"
        self.desktop.write_text(json.dumps(data))
        self.ctx("switch", "a")
        events = self.events.read_text().splitlines()
        for slug in ("a", "b"):
            self.assertEqual(events.count("konsole " + slug), 1)
            self.assertEqual(events.count("created ctx-" + slug), 1)
        self.assertLess(events.index("checkpoint a"), events.index("desktop id-b"))
        self.assertEqual(events.count("start a"), 2)
        self.assertEqual(events[-1], "desktop id-a")
        self.ctx("exit")
        self.assertTrue((self.root / "ctx-a").exists())

    def test_headless_and_explicit_attach(self):
        self.ctx("new", "A", CTX_SKIP_KDE="1")
        self.ctx("terminal")
        self.ctx("terminal", "a", TMUX="/fake/ctx-workspaces,123,0")
        self.ctx("terminal", "a", TMUX="/fake/personal,123,0", ok=False)
        self.ctx("terminal", "../a", ok=False)
        self.assertEqual(self.events.read_text().splitlines(),
                         ["created ctx-a", "start a", "attach-session ctx-a", "switch-client ctx-a"])

    def test_failed_kde_preflight_does_not_checkpoint_outgoing_context(self):
        self.ctx("new", "A")
        self.ctx("new", "B")
        before = self.events.read_text()
        (self.root / "fail-kwin").touch()
        self.ctx("switch", "a", ok=False)
        self.assertEqual(self.events.read_text(), before)
        self.assertEqual(self.ctx("current").stdout.strip(), "b")

    def test_failed_activation_stops_monitoring_without_opening_terminal(self):
        self.ctx("new", "A")
        self.ctx("new", "B", CTX_SKIP_KDE="1")
        self.ctx("switch", "a")
        self.ctx("exit")
        (self.root / "reject-id-b").touch()
        self.ctx("switch", "b", ok=False)
        self.assertEqual(self.ctx("current").stdout.strip(), "No active context.")
        self.assertEqual(json.loads(self.desktop.read_text())["current"], "id-a")
        self.assertNotIn("konsole b", self.events.read_text())


@unittest.skipUnless(shutil.which("tmux"), "real tmux not installed")
class RealTmuxTests(unittest.TestCase):
    def test_pane_and_job_survive_switching_sessions(self):
        with tempfile.TemporaryDirectory(prefix="ctx-tmux-") as root:
            env = dict(os.environ, TMUX_TMPDIR=root)
            for name in ("TMUX", "TMUX_PANE"):
                env.pop(name, None)

            def command(*args, check=True):
                return subprocess.run(args, env=env, cwd=root, check=check,
                                      capture_output=True, text=True, timeout=10).stdout.strip()

            real = ("tmux", "-L", "ctx-workspaces")
            adapter = ("bash", str(REPO / "adapters" / "workspace-tmux"))
            try:
                command(*adapter, "prepare", "a")
                command(*real, "new-window", "-d", "-t", "ctx-a", "-n", "job", "sleep 60")
                pane = command(*real, "list-panes", "-t", "ctx-a:job", "-F", "#{pane_pid}")
                self.assertTrue(pane.isdecimal())
                command(*adapter, "prepare", "b")
                command(*adapter, "prepare", "a")
                self.assertEqual(pane, command(*real, "list-panes", "-t", "ctx-a:job",
                                               "-F", "#{pane_pid}"))
                self.assertEqual(command(*real, "list-sessions", "-F", "#{session_name}").splitlines(),
                                 ["ctx-a", "ctx-b"])
                os.kill(int(pane), 0)  # The original process still exists.
            finally:
                command(*real, "kill-server", check=False)


if __name__ == "__main__":
    unittest.main()
