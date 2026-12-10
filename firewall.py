"""Make sure the host's inbound port is reachable, so nobody has to open a
firewall by hand.

Only the HOST needs this (clients connect outward, which firewalls allow).

  Windows   Windows Defender Firewall. We look for a rule named RULE_NAME; if
            it's missing we create an inbound TCP allow rule for the game's
            port with `netsh`. Creating a rule needs administrator rights, so
            when we aren't elevated we ask Windows to run just that one
            command elevated (you'll see a single UAC prompt, once -- the rule
            persists after that).
  Linux     Best effort. If firewalld or ufw is running we try to open the
            port through `pkexec`; if that isn't possible we say exactly
            which command to run. No active firewall: nothing to do.
  macOS     The system asks the first time the game accepts a connection.

Every external command goes through `run` (default: subprocess), so the whole
module can be tested without touching a real firewall.
"""
from __future__ import annotations
import shutil
import subprocess
import sys
import threading

RULE_NAME = "Time Tactics LAN"

OK, OPENED, NEEDS_MANUAL, NOT_NEEDED, FAILED = "ok", "opened", "needs_manual", "not_needed", "failed"


class Result:
    def __init__(self, status, message):
        self.status, self.message = status, message

    @property
    def fine(self):
        """True when hosting should work (open already, just opened, or no firewall in the way)."""
        return self.status in (OK, OPENED, NOT_NEEDED)

    def __repr__(self):
        return f"Result({self.status!r}, {self.message!r})"


def _run(cmd, timeout=90):
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return done.returncode, (done.stdout or "") + (done.stderr or "")
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)


# ---------------------------------------------------------------- Windows

def windows_rule_args(port):
    """The netsh arguments that create the rule (a list, for display and for tests)."""
    return ["advfirewall", "firewall", "add", "rule", f"name={RULE_NAME}", "dir=in", "action=allow",
            "protocol=TCP", f"localport={port}", "profile=any"]


def _windows_is_admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _windows_rule_exists(port, run):
    code, out = run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={RULE_NAME}"])
    return code == 0 and str(port) in out


def _windows(port, run, is_admin):
    if _windows_rule_exists(port, run):
        return Result(OK, "Firewall already allows LAN connections.")
    args = windows_rule_args(port)
    if is_admin():
        code, out = run(["netsh"] + args)
    else:
        # Run only this one command elevated. Windows shows its normal UAC prompt.
        arg_string = " ".join(f'name="{RULE_NAME}"' if a.startswith("name=") else a for a in args)
        script = (f"Start-Process -FilePath netsh -Verb RunAs -Wait -WindowStyle Hidden "
                  f"-ArgumentList '{arg_string}'")
        code, out = run(["powershell", "-NoProfile", "-Command", script])
    if _windows_rule_exists(port, run):
        return Result(OPENED, "Opened the firewall for LAN play.")
    return Result(NEEDS_MANUAL, "Couldn't open the firewall automatically"
                  + (" (the administrator prompt was declined?)" if code != 0 else "") + ". " + manual_steps(port, "win32"))


# ---------------------------------------------------------------- Linux

def _linux(port, run, which):
    if which("firewall-cmd"):
        code, out = run(["firewall-cmd", "--state"])
        if code == 0 and "running" in out:
            cmd = ["pkexec", "firewall-cmd", f"--add-port={port}/tcp"]
            if which("pkexec") and run(cmd)[0] == 0:
                return Result(OPENED, "Opened the port in firewalld (until it restarts).")
            return Result(NEEDS_MANUAL, "firewalld is running. Open the port with: "
                          f"sudo firewall-cmd --add-port={port}/tcp")
    if which("ufw"):
        code, out = run(["ufw", "status"])
        active = "inactive" not in out.lower() and "status: active" in out.lower()
        if code != 0 or "need to be root" in out.lower():
            # can't query without root: just try to allow it (harmless if already allowed)
            cmd = ["pkexec", "ufw", "allow", f"{port}/tcp"]
            if which("pkexec") and run(cmd)[0] == 0:
                return Result(OPENED, "Allowed the port through ufw.")
            return Result(NEEDS_MANUAL, f"If ufw is on, allow the port with: sudo ufw allow {port}/tcp")
        if active:
            cmd = ["pkexec", "ufw", "allow", f"{port}/tcp"]
            if which("pkexec") and run(cmd)[0] == 0:
                return Result(OPENED, "Allowed the port through ufw.")
            return Result(NEEDS_MANUAL, f"ufw is active. Allow the port with: sudo ufw allow {port}/tcp")
    return Result(NOT_NEEDED, "No active firewall found that needs changing.")


# ---------------------------------------------------------------- public

def manual_steps(port, platform=None):
    if (platform or sys.platform).startswith("win"):
        return ("Run this in an Administrator command prompt:  netsh " + " ".join(
            f'name="{RULE_NAME}"' if a.startswith("name=") else a for a in windows_rule_args(port)))
    return f"Allow incoming TCP port {port} in your firewall."


def ensure_firewall_open(port, run=_run, platform=None, is_admin=_windows_is_admin, which=shutil.which):
    """Check the host's inbound rule and create it if needed. Never raises."""
    platform = platform or sys.platform
    try:
        if platform.startswith("win"):
            return _windows(port, run, is_admin)
        if platform.startswith("linux"):
            return _linux(port, run, which)
        return Result(NOT_NEEDED, "Your system will ask permission when the first player connects.")
    except Exception as exc:                          # a firewall helper must never take the game down
        return Result(FAILED, f"Firewall check failed ({exc.__class__.__name__}). " + manual_steps(port, platform))


class FirewallTask:
    """Runs the check on a background thread (a UAC prompt can take as long as the
    user takes to answer it) so the lobby stays responsive."""

    def __init__(self, port, **kwargs):
        self.result = None
        self.done = False
        self._thread = threading.Thread(target=self._work, args=(port, kwargs), daemon=True)
        self._thread.start()

    def _work(self, port, kwargs):
        self.result = ensure_firewall_open(port, **kwargs)
        self.done = True
