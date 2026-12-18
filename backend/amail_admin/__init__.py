"""AMail admin backend.

Two HTTPS servers in one process:
  • the device API (port 8443): AMail PCs enroll and check in. Can be reachable
    from the internet; only enrolled, admin-approved PCs get anything.
  • the admin panel (port 8444): office network, or from anywhere through
    the Cloudflare Tunnel behind Cloudflare Access (cf_access.py); admin login.

Mailbox passwords are stored encrypted under a master key, and each one is sent
to a PC encrypted so that only that PC's private key can open it.
"""
__version__ = "1.4.0"


def build_info() -> dict:
    """{version, commit, date} of the running code. The server updates itself
    from git, so the commit says exactly which code is live; commit and date
    are empty when it wasn't installed from a git clone. Read once at start
    (the backend restarts after every update)."""
    import subprocess
    from pathlib import Path
    info = {"version": __version__, "commit": "", "date": ""}
    repo = Path(__file__).resolve().parent.parent.parent
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "log", "-1", "--format=%h %cs"],
            capture_output=True, text=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        parts = out.stdout.split() if out.returncode == 0 else []
        if len(parts) == 2:
            info["commit"], info["date"] = parts
            return info
    except (OSError, subprocess.SubprocessError):
        pass
    # No git on PATH for this account: read the commit straight from .git.
    try:
        git = repo / ".git"
        head = (git / "HEAD").read_text().strip()
        if head.startswith("ref: "):
            ref = head[5:]
            f = git / ref
            if f.exists():
                head = f.read_text().strip()
            else:
                for line in (git / "packed-refs").read_text().splitlines():
                    if line.endswith(" " + ref):
                        head = line.split()[0]
        if len(head) >= 7 and all(c in "0123456789abcdef" for c in head):
            info["commit"] = head[:7]
    except OSError:
        pass
    return info
