"""Which plug-in files may be loaded without asking.

A VST3 plug-in is native code: loading one runs it. A session or preset file names the
plug-ins it uses by path, so a file from someone else could point at any DLL, on this PC or
on a network share. Plug-ins are trusted when they sit in the standard VST3 folders or when
the user picked them (Browse…) or agreed to load them; anything else needs the user's yes.
Network paths are never touched before that yes: even looking one up makes Windows connect
to the remote computer and offer it your sign-in."""
import os


def is_network(path):
    """True for UNC and device paths (\\\\server\\share, //server, \\\\?\\…, \\\\.\\…)."""
    p = path.replace("/", "\\")
    return p.startswith("\\\\")


def _key(path):
    """A comparable form of a path. Network paths are only normalised as text."""
    if is_network(path):
        return os.path.normcase(path.replace("/", "\\"))
    return os.path.normcase(os.path.realpath(path))


class PluginTrust:
    def __init__(self, roots, approved=()):
        self.roots = [_key(r) for r in roots if isinstance(r, str) and r and not is_network(r)]
        self.approved = {_key(p) for p in approved if isinstance(p, str) and p}

    def trusted(self, path):
        if not isinstance(path, str) or not path or "\0" in path:
            return False
        k = _key(path)
        if k in self.approved:
            return True
        if is_network(k):  # a local path that resolves onto a network share (a junction)
            return False
        return any(k == r or k.startswith(r.rstrip("\\/") + os.sep) for r in self.roots)

    def untrusted(self, paths):
        """The paths that need the user's yes, without repeats, in order."""
        out = []
        for p in paths:
            if not self.trusted(p) and p not in out:
                out.append(p)
        return out

    def approve(self, paths):
        for p in paths:
            if isinstance(p, str) and p:
                self.approved.add(_key(p))

    def to_config(self):
        return sorted(self.approved)


def guarded(loader, trust):
    """loader(path, state), refusing plug-ins the user hasn't trusted."""
    def load(path, state=None):
        if not trust.trusted(path):
            raise PermissionError(f"not loaded: {path} is outside the plug-in folders")
        return loader(path, state)
    return load
