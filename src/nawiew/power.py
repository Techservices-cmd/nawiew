"""The performance power profile for game mode, held through power-profiles-daemon.

While game mode lasts, nawiewd runs `powerprofilesctl launch --profile performance
sleep infinity`: power-profiles-daemon switches to the performance profile and
keeps it while that command runs, then goes back by itself. Stopping the command
gives the profile back. So does any end of nawiewd: systemd stops the whole
service, the command included, and power-profiles-daemon forgets holds of a
program that left the system bus.

The hold is taken only when another profile is active. Releasing a hold takes
power-profiles-daemon back to the profile it remembers as chosen, and on version
0.30 that turned a performance profile chosen by hand into balanced. With
performance already active there is nothing to gain, so nothing is touched.
"""

import logging
import shutil
import subprocess

log = logging.getLogger(__name__)

COMMAND = "powerprofilesctl"
PROFILE = "performance"
REASON = "Nawiew: tryb gry"
APP_ID = "io.github.nawiew.Nawiew"
QUERY_TIMEOUT = 10
STOP_TIMEOUT = 5

# What the hold is doing, as reported in the status.
OFF = "off"                  # not wanted: no game, or the setting is off
HELD = "held"                # performance held for the game
ALREADY = "already"          # performance was active anyway, nothing touched
UNAVAILABLE = "unavailable"  # no power-profiles-daemon or no performance profile
FAILED = "failed"            # power-profiles-daemon refused or the command died


class PowerHold:
    """Holds the performance profile while `update(True)` keeps being called."""

    def __init__(self, command: str = COMMAND, run=subprocess.run, popen=subprocess.Popen):
        self.command = command
        self._run = run
        self._popen = popen
        self._child: subprocess.Popen | None = None
        self.state = OFF

    def _profiles(self, path: str) -> tuple[str | None, bool]:
        """(active profile, performance available), or (None, False) without the daemon."""
        try:
            active = self._run([path, "get"], capture_output=True, text=True,
                               timeout=QUERY_TIMEOUT)
            listed = self._run([path, "list"], capture_output=True, text=True,
                               timeout=QUERY_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("Cannot ask power-profiles-daemon: %s", exc)
            return None, False
        if active.returncode != 0 or listed.returncode != 0:
            return None, False
        available = any(line.strip().lstrip("* ").rstrip(":") == PROFILE
                        for line in listed.stdout.splitlines())
        return active.stdout.strip() or None, available

    def _start(self) -> str:
        path = shutil.which(self.command)
        if path is None:
            return UNAVAILABLE
        active, available = self._profiles(path)
        if active is None or not available:
            return UNAVAILABLE
        if active == PROFILE:
            return ALREADY
        try:
            self._child = self._popen(
                [path, "launch", "--profile", PROFILE, "--reason", REASON, "--appid", APP_ID,
                 "sleep", "infinity"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
        except OSError as exc:
            log.warning("Cannot hold the performance profile: %s", exc)
            return FAILED
        log.info("Power profile: performance held for game mode (was %s)", active)
        return HELD

    def update(self, wanted: bool) -> str:
        """Hold or give back the profile; returns the state. Asks once per session."""
        if not wanted:
            self.release()
            return self.state
        if self.state == OFF:
            self.state = self._start()
        elif self.state == HELD and self._child is not None and self._child.poll() is not None:
            log.warning("Power profile hold ended by itself (exit code %s)",
                        self._child.returncode)
            self._child = None
            self.state = FAILED
        return self.state

    def release(self) -> None:
        child, self._child = self._child, None
        if child is not None:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(STOP_TIMEOUT)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            log.info("Power profile: performance hold given back")
        self.state = OFF
