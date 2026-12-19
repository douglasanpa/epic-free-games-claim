#!/usr/bin/env python3
"""Tests for docker/notifier.py's build check.

    python3 docker/notifier.test.py

The notifier runs for real, once per case, with FGC_BUILD_FILE pointing at a
temporary file and NOTIFY_WEBHOOK_URL at a collector on 127.0.0.1: what is
checked is the line the container's log gets and the notice that leaves it, not
a rewritten copy of the logic. Standard library only, like the notifier itself.
"""

import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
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

    def __init__(self, build_file, webhook_url, mismatch_delay="1", restart_delay="1", restart_interval="600",
                 entrypoint_pid=None):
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
        # Only a test that watches the signal says whose pid it is.
        if entrypoint_pid is not None:
            env["FGC_ENTRYPOINT_PID"] = str(entrypoint_pid)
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

    def raw(self, method, headers, body=b"", path="/event"):
        """One request with exactly the headers given (Host included), as a
        page or another process could make it: the status and the headers of the
        answer."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=TIMEOUT)
        try:
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in headers.items():
                connection.putheader(name, value)
            connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body)
            response = connection.getresponse()
            response.read()
            return response.status, dict(response.getheaders())
        finally:
            connection.close()

    def status_of(self, event):
        """The status the notifier answers one event with, 4xx included: what the
        popup's fetch sees (dockerNotifyAndWait takes only a 2xx)."""
        return self.answer(event)[0]

    def answer(self, event):
        """The status and the body the notifier answers one event with, 4xx
        included: a refusal is answered with its reason in the body."""
        request = urllib.request.Request(self.url, data=json.dumps(event).encode("utf-8"),
                                         method="POST",
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")
            error.close()
            return error.code, body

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


def start_entrypoint(directory):
    """A process that traps SIGUSR1 as the entrypoint does, and says so in a file
    instead of restarting anything: (process, path of that file). The caller
    registers its own cleanup."""
    got = os.path.join(directory, "got")
    ready = os.path.join(directory, "ready")
    code = ("import signal, sys, time\n"
            "signal.signal(signal.SIGUSR1, lambda *a: open(sys.argv[1], 'w').write('usr1'))\n"
            "open(sys.argv[2], 'w').write('up')\n"
            "time.sleep(60)\n")
    process = subprocess.Popen([sys.executable, "-c", code, got, ready])
    deadline = time.monotonic() + TIMEOUT
    while not os.path.exists(ready) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert os.path.exists(ready), "the stand-in entrypoint never came up"
    return process, got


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

    def test_without_a_build_file_nothing_is_compared(self):
        missing = self.build_file()
        notifier = self.notifier(missing)
        notifier.wait_for("nothing to compare")

        notifier.started("100")
        notifier.wait_for("(code build 100)")
        self.settle()

        self.assertNotIn("BUILD MISMATCH", notifier.output())
        self.assertEqual(self.collector.of_type("needs_user"), [])


class ReloadRefusalTest(unittest.TestCase):
    """A `reloading` is answered with a 2xx only when the browser restart it
    needs can follow: the popup reloads the extension on a 2xx only, and a
    reload with no restart after it leaves the extension switched off
    (dockerBackgroundCheck.ts). The rest is a 409 whose reason is in the log and
    in the body the popup gets."""

    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="fgc-refusal-")
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.collector = Collector().start()
        self.addCleanup(self.collector.stop)
        self.build_file = os.path.join(self.directory, "build")
        with open(self.build_file, "w", encoding="utf-8") as handle:
            handle.write("200\n")

    def notifier(self, **options):
        notifier = Notifier(self.build_file, self.collector.url, **options).start()
        self.addCleanup(notifier.stop)
        return notifier

    # No FGC_ENTRYPOINT_PID: a notifier running on its own, which is what the
    # entrypoint never does (docker/entrypoint.sh exports its own pid).
    def test_without_the_entrypoint_pid_nothing_can_be_restarted(self):
        notifier = self.notifier()

        status, body = notifier.answer({"type": "reloading", "build": "200"})
        notifier.wait_for("reloading: refused (409)")

        self.assertEqual(status, 409)
        self.assertIn("FGC_ENTRYPOINT_PID", body)
        output = notifier.output()
        self.assertIn("the entrypoint cannot be asked for the browser restart", output)
        # Nothing waits to restart anything: the reload alone would leave the
        # extension switched off, so it is refused before the wait starts.
        self.assertNotIn("reloading: waiting", output)

    # A popup from another image than this one's: the restart this notifier can
    # ask for would not put that code in place.
    def test_a_popup_of_another_build_is_refused(self):
        notifier = self.notifier()

        status, body = notifier.answer({"type": "reloading", "build": "999"})
        notifier.wait_for("reloading: refused (409)")

        self.assertEqual(status, 409)
        self.assertIn("the popup says code build 999", body)
        self.assertIn("this image is build 200", body)
        self.assertNotIn("reloading: waiting", notifier.output())


@unittest.skipUnless(hasattr(signal, "SIGUSR1") and os.name == "posix", "the container is Linux: SIGUSR1")
class ReloadTest(unittest.TestCase):
    """The popup's reload and the restart it needs (dockerBackgroundCheck.ts).
    The notifier says yes to a `reloading` only when it can ask an entrypoint for
    that restart, so every case here gives it one: a stand-in process of this
    test's own that traps SIGUSR1 (see start_entrypoint)."""

    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="fgc-reload-")
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.collector = Collector().start()
        self.addCleanup(self.collector.stop)
        self.build_file = os.path.join(self.directory, "build")
        with open(self.build_file, "w", encoding="utf-8") as handle:
            handle.write("200\n")
        process, self.signalled = start_entrypoint(self.directory)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.entrypoint_pid = process.pid

    def notifier(self, restart_delay="1", restart_interval="600"):
        notifier = Notifier(self.build_file, self.collector.url, restart_delay=restart_delay,
                            restart_interval=restart_interval, entrypoint_pid=self.entrypoint_pid).start()
        self.addCleanup(notifier.stop)
        return notifier

    # The popup reloads the extension before it knows whether the reload works
    # on its own. In this Chromium it does not, so the browser has to start
    # again: that request is what the entrypoint gets, and it is the whole point
    # of the event.
    def test_a_reload_asks_for_a_browser_restart(self):
        notifier = self.notifier(restart_delay="1")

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
        notifier = self.notifier(restart_delay="2")

        notifier.reloading("200")
        notifier.wait_for("reloading: waiting")
        notifier.started("200")
        notifier.wait_for("came back by itself")
        time.sleep(2.5)

        self.assertNotIn("restarting Chromium", notifier.output())
        self.assertEqual(self.collector.posts, [])

    # A browser that cannot be got into a restart loop: the second reload of the
    # same ten minutes gets no restart. The popup reloads the extension on a 2xx
    # only, and a reload without a restart after it leaves the extension
    # switched off, so the answer is a 429 and the popup leaves the extension on.
    def test_a_second_reload_within_the_interval_is_refused(self):
        notifier = self.notifier(restart_delay="1", restart_interval="600")

        notifier.reloading("200")
        notifier.wait_for("restarting Chromium")
        status = notifier.status_of({"type": "reloading", "build": "200"})
        notifier.wait_for("reloading: refused (429)")
        self.settle()

        output = notifier.output()
        self.assertEqual(status, 429)
        self.assertEqual(output.count("restarting Chromium"), 1)
        self.assertIn("the browser was restarted less than 10 min ago", output)
        self.assertIn("the popup is told not to reload", output)

    # Two popups open at once both announce their reload; the second one has
    # the first one's restart to follow it, and is not refused.
    def test_a_second_popup_in_the_same_wait_is_taken(self):
        notifier = self.notifier(restart_delay="2")

        self.assertEqual(notifier.status_of({"type": "reloading", "build": "200"}), 200)
        self.assertEqual(notifier.status_of({"type": "reloading", "build": "200"}), 200)
        notifier.wait_for("restarting Chromium")
        self.settle()

        self.assertEqual(notifier.output().count("restarting Chromium"), 1)

    # A cleared reload's sleeping timer must not fire a later reload of the same
    # build ahead of its own wait: each wait is matched by object identity, not
    # by the build string alone.
    def test_a_cleared_reload_timer_does_not_fire_a_later_reload_early(self):
        notifier = self.notifier(restart_delay="2")

        notifier.reloading("200")
        notifier.wait_for("reloading: waiting")
        notifier.started("200")
        notifier.wait_for("came back by itself")

        # Start a fresh 2 s wait just before the first timer wakes up (~1.2 s in).
        time.sleep(1.2)
        notifier.reloading("200")
        # 1.1 s later the first timer has already woken (at ~2.0 s) while the
        # second still has ~0.9 s left: clearing the second with `started` must
        # prevent any restart.
        time.sleep(1.1)
        notifier.started("200")
        time.sleep(1.2)

        self.assertNotIn("restarting Chromium", notifier.output())

    def settle(self):
        time.sleep(0.5)


class RequestGuardTest(unittest.TestCase):
    """Who can reach `reloading` -- which restarts the browser -- and who cannot.
    The page of a store in the container's own browser is the one to keep out."""

    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="fgc-guard-")
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.collector = Collector().start()
        self.addCleanup(self.collector.stop)
        build_file = os.path.join(self.directory, "build")
        with open(build_file, "w", encoding="utf-8") as handle:
            handle.write("200\n")
        self.notifier = Notifier(build_file, self.collector.url).start()
        self.addCleanup(self.notifier.stop)
        self.event = json.dumps({"type": "reloading", "build": "200"}).encode("utf-8")

    def local(self):
        return "127.0.0.1:%d" % self.notifier.port

    def test_a_preflight_is_refused(self):
        # What a page's fetch with a JSON body sends first: nothing in the
        # answer allows it, so the browser never sends the POST.
        status, headers = self.notifier.raw("OPTIONS", {
            "Host": self.local(),
            "Origin": "https://store.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
            "Access-Control-Request-Private-Network": "true",
        })

        self.assertGreaterEqual(status, 400)
        self.assertFalse([name for name in headers if name.lower().startswith("access-control-")])

    def test_only_json_is_taken(self):
        # The types a page can send to another origin without a preflight.
        for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", ""):
            headers = {"Host": self.local()}
            if kind:
                headers["Content-Type"] = kind
            status, _ = self.notifier.raw("POST", headers, self.event)
            self.assertEqual(status, 415, kind)
        self.settle()

        self.assertNotIn("reloading", self.notifier.output())

    def test_a_rebound_host_is_refused(self):
        # DNS rebinding: the page's own name answers with 127.0.0.1, so the
        # request is same-origin for the browser, JSON and all. Its Host is
        # still the page's name.
        for host in ("evil.example:%d" % self.notifier.port, "evil.example", "127.0.0.1.evil.example:%d" % self.notifier.port):
            status, _ = self.notifier.raw("POST", {"Host": host, "Content-Type": "application/json"}, self.event)
            self.assertEqual(status, 403, host)
        self.settle()

        self.assertNotIn("reloading", self.notifier.output())

    def test_the_extension_and_a_local_client_are_taken(self):
        # What the extension posts, with the Host every allowed name gives it.
        # The type is one that needs no browser restart: this notifier has no
        # entrypoint to ask (ReloadRefusalTest is where a `reloading` is).
        event = json.dumps({"type": "claimed", "store": "Epic", "title": "Some Game"}).encode("utf-8")
        for host in (self.local(), "localhost:%d" % self.notifier.port, "[::1]:%d" % self.notifier.port):
            status, _ = self.notifier.raw("POST", {"Host": host, "Content-Type": "application/json; charset=utf-8"},
                                          event)
            self.assertEqual(status, 200, host)
        self.notifier.wait_for("claimed: Epic: Some Game")

    def settle(self):
        time.sleep(0.5)


@unittest.skipUnless(hasattr(signal, "SIGUSR1") and os.name == "posix", "the container is Linux: SIGUSR1")
class RestartSignalTest(unittest.TestCase):
    """The other half of the request for a browser restart: the signal itself,
    which ReloadTest cannot see (it watches the log and the answer only)."""

    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="fgc-signal-")
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.collector = Collector().start()
        self.addCleanup(self.collector.stop)
        self.build_file = os.path.join(self.directory, "build")
        with open(self.build_file, "w", encoding="utf-8") as handle:
            handle.write("200\n")

    def entrypoint(self):
        """The stand-in entrypoint of start_entrypoint, cleaned up with the
        test."""
        process, got = start_entrypoint(self.directory)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process, got

    def wait_for_file(self, path):
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            if os.path.exists(path):
                return True
            time.sleep(0.05)
        return False

    def test_a_reload_signals_the_entrypoint_once(self):
        process, got = self.entrypoint()
        notifier = Notifier(self.build_file, self.collector.url, restart_delay="1", entrypoint_pid=process.pid).start()
        self.addCleanup(notifier.stop)

        notifier.reloading("200")
        self.assertTrue(self.wait_for_file(got), "SIGUSR1 never reached the entrypoint")
        self.assertEqual(notifier.status_of({"type": "reloading", "build": "200"}), 429)
        notifier.wait_for("reloading: refused (429)")

        self.assertIsNone(process.poll(), "the signal killed the entrypoint")
        self.assertNotIn("could not be sent", notifier.output())

    def test_no_signal_without_the_image_build(self):
        # A popup from another build than the image's is not the reload this
        # asks a restart for, and a signal to the entrypoint would cost the
        # owner a browser: it is refused instead, and nothing is signalled.
        process, got = self.entrypoint()
        notifier = Notifier(self.build_file, self.collector.url, restart_delay="1", entrypoint_pid=process.pid).start()
        self.addCleanup(notifier.stop)

        self.assertEqual(notifier.status_of({"type": "reloading", "build": "999"}), 409)
        notifier.wait_for("reloading: refused (409)")
        time.sleep(1.5)

        self.assertFalse(os.path.exists(got))


if __name__ == "__main__":
    unittest.main(verbosity=2)
