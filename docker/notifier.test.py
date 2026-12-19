#!/usr/bin/env python3
"""Tests for docker/notifier.py's build check.

    python3 docker/notifier.test.py

The notifier runs for real, once per case, with FGC_BUILD_FILE pointing at a
temporary file and NOTIFY_WEBHOOK_URL at a collector on 127.0.0.1: what is
checked is the line the container's log gets and the notice that leaves it, not
a rewritten copy of the logic. Standard library only, like the notifier itself.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
NOTIFIER = os.path.join(HERE, "notifier.py")

# Long enough for a process to start, short enough to fail a broken case.
TIMEOUT = 20


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Collector:
    """The webhook at the other end (NOTIFY_WEBHOOK_URL): what the notifier
    relays lands here, as JSON."""

    def __init__(self):
        self.posts = []
        posts = self.posts

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b"{}"
                try:
                    posts.append(json.loads(body))
                except ValueError:
                    posts.append({})
                self.send_response(204)
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d/hook" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def of_type(self, kind):
        return [post for post in list(self.posts) if post.get("type") == kind]

    def wait_for(self, kind):
        """The first relayed event of that type, or None."""
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            found = self.of_type(kind)
            if found:
                return found[0]
            time.sleep(0.05)
        return None


class Notifier:
    """The notifier itself, as the entrypoint starts it."""

    def __init__(self, build_file, webhook_url, mismatch_delay="1", restart_delay="1", restart_interval="600"):
        self.port = free_port()
        self.url = "http://127.0.0.1:%d/event" % self.port
        # mkstemp's own descriptor, closed here: on Windows the file cannot be
        # removed while it is open.
        handle, self.log_path = tempfile.mkstemp(prefix="fgc-notifier-", suffix=".log")
        os.close(handle)
        # The real wait is 5 minutes (docker/notifier.py); a test says how long
        # it is willing to wait for the notice instead.
        env = dict(os.environ,
                   NOTIFY_PORT=str(self.port),
                   NOTIFY_EVENTS="claimed,needs_user",
                   FGC_BUILD_FILE=build_file,
                   FGC_BUILD_MISMATCH_DELAY=mismatch_delay,
                   FGC_RELOAD_RESTART_DELAY=restart_delay,
                   FGC_RELOAD_RESTART_INTERVAL=restart_interval,
                   NOTIFY_WEBHOOK_URL=webhook_url)
        # A test never talks to Telegram, and never signals anything: the
        # entrypoint's pid is what SIGUSR1 goes to (docker/entrypoint.sh).
        for secret in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "FGC_ENTRYPOINT_PID"):
            env.pop(secret, None)
        self.log = open(self.log_path, "w", encoding="utf-8")
        self.process = subprocess.Popen([sys.executable, NOTIFIER], env=env,
                                        stdout=self.log, stderr=subprocess.STDOUT)

    def start(self):
        """Waits for the socket, not for the log line: the notifier prints it
        just before it binds (see main)."""
        self.wait_for("notifier listening on")
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen("http://127.0.0.1:%d/" % self.port, timeout=1) as response:
                    response.read()
                return self
            except OSError:
                if self.process.poll() is not None:
                    raise AssertionError("the notifier exited (%s):\n%s"
                                         % (self.process.returncode, self.output()))
                time.sleep(0.05)
        raise AssertionError("the notifier never answered on port %d:\n%s"
                             % (self.port, self.output()))

    def output(self):
        self.log.flush()
        with open(self.log_path, encoding="utf-8") as handle:
            return handle.read()

    def wait_for(self, text):
        """Waits for that text in the log; fails with the log if the notifier
        died instead."""
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            if text in self.output():
                return True
            if self.process.poll() is not None:
                raise AssertionError("the notifier exited (%s):\n%s"
                                     % (self.process.returncode, self.output()))
            time.sleep(0.05)
        raise AssertionError("%r never appeared in the notifier's log:\n%s"
                             % (text, self.output()))

    def send(self, event):
        """One event, as the extension's background posts it."""
        request = urllib.request.Request(self.url, data=json.dumps(event).encode("utf-8"),
                                         method="POST",
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            assert response.status == 200, response.status

    def started(self, build):
        """The background's start-up notice (see dockerNotify.ts)."""
        message = "Free Game Claimer 4.2.0" + ("." + build if build else "")
        event = {"type": "started", "message": message}
        if build:
            event["build"] = build
        self.send(event)

    def reloading(self, build):
        """The popup's notice, sent just before it reloads the extension (see
        dockerBackgroundCheck.ts)."""
        self.send({"type": "reloading", "build": build,
                   "message": "docker: the background runs code build 100, the popup is build "
                              + build + ": reloading the extension (attempt 1 of 2)"})

    def stop(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=TIMEOUT)
        self.log.close()
        os.unlink(self.log_path)


class BuildCheckTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="fgc-build-")
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.collector = Collector().start()
        self.addCleanup(self.collector.stop)

    # The file the Dockerfile copies to /opt/fgc/build, or a path that is not
    # there at all.
    def build_file(self, build=None):
        path = os.path.join(self.directory, "build")
        if build is not None:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("%s\n" % build)
        return path

    def notifier(self, build_file, mismatch_delay="1", restart_delay="1", restart_interval="600"):
        notifier = Notifier(build_file, self.collector.url, mismatch_delay,
                            restart_delay, restart_interval).start()
        self.addCleanup(notifier.stop)
        return notifier

    # The notifier relays in a thread; a "nothing happened" assertion needs it
    # to have had the chance to.
    def settle(self):
        time.sleep(0.5)

    def test_a_matching_build_is_quiet(self):
        notifier = self.notifier(self.build_file(200))
        notifier.wait_for("build check: image build 200")

        notifier.started("200")
        notifier.wait_for("(code build 200)")
        self.settle()

        self.assertNotIn("BUILD MISMATCH", notifier.output())
        self.assertEqual(self.collector.of_type("needs_user"), [])

    def test_another_build_alerts_and_asks_for_its_owner(self):
        notifier = self.notifier(self.build_file(200))

        notifier.started("100")
        notifier.wait_for("BUILD MISMATCH")

        output = notifier.output()
        # The start-up line still says which code the browser is running.
        self.assertIn("(code build 100)", output)
        self.assertIn("the browser runs the background of code build 100", output)
        self.assertIn("but this image is build 200", output)

        alert = self.collector.wait_for("needs_user")
        self.assertIsNotNone(alert, "the mismatch was not relayed")
        self.assertEqual(alert["store"], "Free Game Claimer")
        self.assertIn("code build 100", alert["text"])
        self.assertIn("build 200", alert["text"])

    def test_a_started_without_a_build_alerts_too(self):
        notifier = self.notifier(self.build_file(200))

        notifier.started("")
        notifier.wait_for("BUILD MISMATCH")

        self.assertIn("did not say which build its background is", notifier.output())
        self.assertIsNotNone(self.collector.wait_for("needs_user"))

    def test_the_same_mismatch_is_said_once(self):
        notifier = self.notifier(self.build_file(200))

        notifier.started("100")
        notifier.wait_for("BUILD MISMATCH after")
        alert = self.collector.wait_for("needs_user")
        self.assertIsNotNone(alert)
        notifier.started("100")
        notifier.wait_for("(skipped, said within the last 6 h) needs you: Free Game Claimer")
        self.settle()

        # Said to its owner once, whatever the log counts (each `started` from
        # the old background is a line of its own).
        self.assertEqual(notifier.output().count("BUILD MISMATCH after"), 1)
        self.assertEqual(len(self.collector.of_type("needs_user")), 1)

    # The popup reloads the extension when the background is an older build
    # (dockerBackgroundCheck.ts): the mismatch is over a second later, so the
    # notice would be about a problem that never existed.
    def test_a_mismatch_a_reload_fixes_is_not_relayed(self):
        notifier = self.notifier(self.build_file(200), mismatch_delay="2")

        notifier.started("100")
        notifier.wait_for("BUILD MISMATCH")
        notifier.started("200")
        notifier.wait_for("BUILD MISMATCH cleared")
        time.sleep(2.5)

        self.assertEqual(self.collector.of_type("needs_user"), [])
        self.assertNotIn("BUILD MISMATCH after", notifier.output())
        self.assertIn("nothing relayed", notifier.output())

    # What the wait is for: a browser that keeps the old background after the
    # reload, which is the case its owner has to act on.
    def test_a_mismatch_that_stays_is_relayed_once(self):
        notifier = self.notifier(self.build_file(200), mismatch_delay="2")

        notifier.started("100")
        notifier.wait_for("BUILD MISMATCH")
        alert = self.collector.wait_for("needs_user")

        self.assertIsNotNone(alert, "a mismatch that stayed was never relayed")
        self.assertEqual(alert["store"], "Free Game Claimer")
        self.assertIn("code build 100", alert["text"])
        self.assertIn("build 200", alert["text"])
        self.assertEqual(len(self.collector.of_type("needs_user")), 1)
        self.assertIn("BUILD MISMATCH after 2 s", notifier.output())

    # The popup reloads the extension before it knows whether the reload works
    # on its own (dockerBackgroundCheck.ts). In this Chromium it does not, so the
    # browser has to start again: that request is what the entrypoint gets, and
    # it is the whole point of the event.
    def test_a_reload_asks_for_a_browser_restart(self):
        notifier = self.notifier(self.build_file(200), restart_delay="1")

        notifier.reloading("200")
        notifier.wait_for("restarting Chromium")
        self.settle()

        output = notifier.output()
        self.assertIn("the extension was reloaded for build 200", output)
        self.assertEqual(output.count("restarting Chromium"), 1)
        # Nothing leaves the container for it: `reloading` is not one of the
        # relayed types by default (NOTIFY_EVENTS=claimed,needs_user).
        self.assertEqual(self.collector.posts, [])

    # A browser that manages the reload by itself would announce the image's
    # background well inside the wait, and then there is nothing to restart.
    def test_a_reload_the_new_background_catches_up_to_needs_no_restart(self):
        notifier = self.notifier(self.build_file(200), restart_delay="2")

        notifier.reloading("200")
        notifier.wait_for("reloading: waiting")
        notifier.started("200")
        notifier.wait_for("came back by itself")
        time.sleep(2.5)

        self.assertNotIn("restarting Chromium", notifier.output())
        self.assertEqual(self.collector.posts, [])

    # A browser that cannot be got into a restart loop: the second reload of the
    # same ten minutes gets a line in the log instead.
    def test_a_second_reload_within_the_interval_is_refused(self):
        notifier = self.notifier(self.build_file(200), restart_delay="1", restart_interval="600")

        notifier.reloading("200")
        notifier.wait_for("restarting Chromium")
        notifier.reloading("200")
        notifier.wait_for("restart: refused")
        self.settle()

        output = notifier.output()
        self.assertEqual(output.count("restarting Chromium"), 1)
        self.assertIn("the browser was restarted less than 10 min ago", output)

    def test_without_a_build_file_nothing_is_compared(self):
        missing = self.build_file()
        notifier = self.notifier(missing)
        notifier.wait_for("nothing to compare")

        notifier.started("100")
        notifier.wait_for("(code build 100)")
        self.settle()

        self.assertNotIn("BUILD MISMATCH", notifier.output())
        self.assertEqual(self.collector.of_type("needs_user"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
