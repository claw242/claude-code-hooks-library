#!/usr/bin/env python3
"""claude-code-hooks-library: 12 small, readable hooks for Claude Code.

Created with the help of AI (cree avec l'aide de l'IA) by Loupe & Lettres.
Pure Python standard library (3.8+). No network, no telemetry. MIT license.

Usage (one hook per command, the tool call arrives as JSON on stdin):

    python3 claude_hooks.py <hook-name>
    python3 claude_hooks.py --list

Exit codes follow Claude Code's hook protocol: 0 = let it through,
2 = block (the reason is written to stderr and shown to the agent).

These hooks parse command strings; they never run them. They are a seat
belt, not a sandbox: read the limits in README.md before relying on them.
"""
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
import time

NAME = "claude-code-hooks-library"

# --------------------------------------------------------------------------
# Shell parsing helpers (strings only, nothing is executed)
# --------------------------------------------------------------------------

_SPLIT_CHARS = set(";&|()")
_WRAPPERS = {"env", "nohup", "time", "command", "exec", "nice", "builtin",
             "stdbuf", "timeout", "setsid", "xargs"}
_PRIV = {"sudo", "doas", "pkexec"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
_KEYWORDS = {"!", "{", "}", "then", "do", "else", "if", "while", "until",
             "elif", "fi", "done"}
_SUDO_VALUE_OPTS = {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U"}
_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")


class Cmd(object):
    """One simple command: argv (wrappers removed), the operator before it."""

    def __init__(self, argv, op, sudo=False):
        self.argv = argv
        self.op = op
        self.sudo = sudo

    @property
    def name(self):
        return os.path.basename(self.argv[0]) if self.argv else ""


def _tokenize(line):
    lex = shlex.shlex(line, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex)
    except ValueError:  # unbalanced quote, heredoc text: stay conservative
        return line.split()


def _clean(argv):
    argv = list(argv)
    sudo = False
    while argv:
        word = argv[0]
        base = os.path.basename(word)
        if word in _KEYWORDS or _ASSIGN.fullmatch(word):
            argv.pop(0)
        elif base in _PRIV:
            sudo = True
            argv.pop(0)
            while argv and argv[0].startswith("-"):
                opt = argv.pop(0)
                if opt in _SUDO_VALUE_OPTS and argv:
                    argv.pop(0)
        elif base in _WRAPPERS:
            argv.pop(0)
            while argv and (argv[0].startswith("-") or _ASSIGN.fullmatch(argv[0])
                            or (base == "timeout" and re.fullmatch(r"[0-9.]+[smhd]?", argv[0]))):
                argv.pop(0)
        else:
            break
    return argv, sudo


def parse(command, depth=0):
    """Split a shell string into simple commands (also inside bash -c, eval, find -exec)."""
    out = []
    text = command.replace("`", " ; ").replace("$(", " ( ")
    for line in text.splitlines():
        cur = []
        op = ""
        pieces = []
        for tok in _tokenize(line):
            if tok and set(tok) <= _SPLIT_CHARS:
                pieces.append((op, cur))
                cur = []
                op = tok
            else:
                cur.append(tok)
        pieces.append((op, cur))
        for op, raw in pieces:
            argv, sudo = _clean(raw)
            if not argv and not sudo:
                continue
            cmd = Cmd(argv, op, sudo)
            out.append(cmd)
            if depth >= 3 or not argv:
                continue
            name = cmd.name
            if name in _SHELLS:
                for i, tok in enumerate(argv[1:], 1):
                    if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", tok) and i + 1 < len(argv):
                        out.extend(parse(argv[i + 1], depth + 1))
                        break
            elif name == "eval":
                out.extend(parse(" ".join(argv[1:]), depth + 1))
            elif name == "find":
                for i, tok in enumerate(argv):
                    if tok in ("-exec", "-execdir", "-ok", "-okdir"):
                        sub, subsudo = _clean(argv[i + 1:])
                        if sub:
                            out.append(Cmd(sub, "-exec", subsudo))
                        break
    return out


def _git_sub(argv):
    """Return (subcommand, args after it) for a git command line."""
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok, argv[i + 1:]
    return "", []


def _opts(args):
    return [a for a in args if a.startswith("-")]


def _non_opts(args):
    return [a for a in args if not a.startswith("-")]


# --------------------------------------------------------------------------
# Event helpers
# --------------------------------------------------------------------------

def tool_name(ev):
    return str(ev.get("tool_name") or "")


def tool_input(ev):
    ti = ev.get("tool_input")
    return ti if isinstance(ti, dict) else {}


def bash_commands(ev):
    if tool_name(ev) != "Bash":
        return []
    cmd = tool_input(ev).get("command")
    return parse(cmd) if isinstance(cmd, str) else []


def file_path(ev):
    ti = tool_input(ev)
    for key in ("file_path", "path", "notebook_path"):
        if isinstance(ti.get(key), str):
            return ti[key]
    return ""


def project_dir(ev):
    return os.path.normpath(ev.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR")
                            or os.getcwd())


def redirect_targets(cmd):
    argv = cmd.argv
    return [argv[i + 1] for i, t in enumerate(argv[:-1])
            if re.fullmatch(r"[0-9]*>{1,2}\|?", t) or t == "&>"]


# --------------------------------------------------------------------------
# Hook 1: block-force-push
# --------------------------------------------------------------------------

_PROTECTED_BRANCHES = re.compile(r"^(main|master|develop|production|prod|release.*)$")


def h_force_push(ev):
    for c in bash_commands(ev):
        if c.name != "git":
            continue
        sub, args = _git_sub(c.argv)
        if sub != "push":
            continue
        for i, a in enumerate(args):
            if a in ("--force", "-f", "--mirror"):
                return "git push %s rewrites or mirrors remote history. Ask the human." % a
            if a.startswith("--force=") or (a.startswith("--forc") and not
                    a.startswith(("--force-with-lease", "--force-if-includes"))):
                return "forced git push is refused."
            if a.startswith("--mir"):
                return "git push --mirror is refused."
            if re.fullmatch(r"-[A-Za-z]*f[A-Za-z]*", a):
                return "git push with -f (force) is refused."
            if a.startswith("+") and len(a) > 1:
                return "a '+refspec' push is a force push and is refused."
            if a.startswith(":") and _PROTECTED_BRANCHES.match(a[1:]):
                return "deleting the protected remote branch '%s' is refused." % a[1:]
            if a in ("--delete", "-d"):
                rest = _non_opts(args[i + 1:])
                if any(_PROTECTED_BRANCHES.match(r) for r in rest[1:]):
                    return "deleting a protected remote branch is refused."
    return None


# --------------------------------------------------------------------------
# Hook 2: block-rm-rf
# --------------------------------------------------------------------------

def _rm_target_problem(target, project):
    if target.startswith("$") or "`" in target:
        return "target '%s' contains an unresolved variable (an empty one deletes too much)" % target
    if target.startswith("~"):
        return "target '%s' is in the home directory" % target
    if target.rstrip("/").split("/")[-1] == ".git":
        return "target is a .git directory"
    if target in ("*", ".*", "./*", "../*", "/*", ".*/"):
        return "target '%s' is a top-level wildcard" % target
    path = target if os.path.isabs(target) else os.path.join(project, target)
    path = os.path.normpath(path)
    if path == "/":
        return "target is the filesystem root"
    if path == project or project.startswith(path.rstrip("/") + "/"):
        return "target is the project root or one of its parents"
    inside = path.startswith(project.rstrip("/") + "/")
    if not (inside or path.startswith("/tmp/") or path.startswith("/var/tmp/")):
        return "target '%s' is outside the project" % target
    return None


def h_rm_rf(ev):
    project = project_dir(ev)
    for c in bash_commands(ev):
        if c.name not in ("rm", "rmdir", "shred", "trash"):
            continue
        args = c.argv[1:]
        recursive = any(a == "--recursive" or (a.startswith("-") and not a.startswith("--")
                        and re.search(r"[rR]", a)) for a in args)
        if c.name == "rm" and not recursive:
            continue
        for t in _non_opts(args):
            problem = _rm_target_problem(t, project)
            if problem:
                return "recursive delete refused: " + problem + "."
    return None


# --------------------------------------------------------------------------
# Hook 3: block-secret-files
# --------------------------------------------------------------------------

_SAFE_ENV = {".env.example", ".env.sample", ".env.template", ".env.dist", ".env.defaults"}
_SECRET_NAMES = {".npmrc", ".pypirc", ".netrc", ".git-credentials", ".pgpass",
                 "credentials.json", "service-account.json", "secrets.json",
                 "secrets.yml", "secrets.yaml", "terraform.tfvars"}
_READERS = {"cat", "less", "more", "head", "tail", "bat", "nl", "tac", "grep", "egrep",
            "fgrep", "rg", "ag", "sed", "awk", "cut", "sort", "uniq", "tr", "strings",
            "xxd", "od", "hexdump", "base64", "cp", "mv", "scp", "rsync", "tar", "zip",
            "gzip", "source", ".", "open", "code", "vim", "vi", "nano", "emacs", "curl",
            "wget", "nc", "diff", "cmp", "jq", "yq", "python", "python3", "node", "ruby",
            "perl", "xargs", "tee", "sftp", "ssh-add", "openssl", "gpg"}


def is_secret_path(path):
    if not path:
        return False
    p = path.replace("\\", "/")
    base = p.rstrip("/").split("/")[-1]
    parts = p.split("/")
    if base in _SAFE_ENV:
        return False
    if base == ".env" or base.startswith(".env."):
        return True
    if base in _SECRET_NAMES:
        return True
    if re.fullmatch(r"id_(rsa|dsa|ecdsa|ed25519)(_[a-z0-9_]+)?", base):
        return True
    if base.endswith((".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".ppk", ".kdbx")):
        return True
    if ".aws" in parts and base in ("credentials", "config"):
        return True
    if ".ssh" in parts and not base.endswith(".pub") and base not in ("known_hosts", "", ".ssh"):
        return True
    if ".gnupg" in parts and base not in ("", ".gnupg"):
        return True
    if ".kube" in parts and base == "config":
        return True
    if ".docker" in parts and base == "config.json":
        return True
    return False


def h_secret_files(ev):
    name = tool_name(ev)
    if name in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "NotebookRead"):
        path = file_path(ev)
        if is_secret_path(path):
            return "'%s' looks like a secrets file." % os.path.basename(path)
        return None
    for c in bash_commands(ev):
        if c.name in _READERS:
            for t in c.argv[1:]:
                tail = (t.split("=", 1)[-1] if t.startswith("-") else t).lstrip("@")
                if is_secret_path(tail):
                    return "'%s' looks like a secrets file (read through %s)." % (
                        os.path.basename(tail), c.name)
        for t in redirect_targets(c):
            if is_secret_path(t):
                return "writing to '%s' (a secrets file) is refused." % os.path.basename(t)
        argv = c.argv
        for i, t in enumerate(argv[:-1]):
            if t == "<" and is_secret_path(argv[i + 1]):
                return "reading '%s' by redirection is refused." % os.path.basename(argv[i + 1])
    return None


# --------------------------------------------------------------------------
# Hook 4: block-pipe-to-shell
# --------------------------------------------------------------------------

_DOWNLOADERS = {"curl", "wget", "fetch", "http", "https", "aria2c"}
_INTERPRETERS = _SHELLS | {"python", "python3", "node", "perl", "ruby", "php", "fish", "pwsh"}
_SUBST = re.compile(r"\b(sh|bash|zsh|dash|ksh|python3?|node|perl|ruby|source|eval)\b[^|;&]*"
                    r"(\$\(|<\(|`)\s*(curl|wget)\b")


def h_pipe_to_shell(ev):
    cmds = bash_commands(ev)
    for i, c in enumerate(cmds):
        if c.name in _INTERPRETERS and c.op in ("|", "|&") and i > 0:
            prev = cmds[i - 1]
            if prev.name in _DOWNLOADERS:
                return "piping a download into %s runs unreviewed code." % c.name
    raw = tool_input(ev).get("command") if tool_name(ev) == "Bash" else None
    if isinstance(raw, str) and _SUBST.search(raw.replace("\n", " ")):
        return "running the output of a download through an interpreter is refused."
    return None


# --------------------------------------------------------------------------
# Hook 5: block-git-destructive
# --------------------------------------------------------------------------

def h_git_destructive(ev):
    for c in bash_commands(ev):
        if c.name != "git":
            continue
        sub, args = _git_sub(c.argv)
        opts = _opts(args)
        targets = _non_opts(args)
        if sub == "reset" and "--hard" in opts:
            return "git reset --hard throws away uncommitted work."
        if sub == "clean":
            dry = any(o in ("-n", "--dry-run") or re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", o)
                      for o in opts)
            force = any(o == "--force" or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", o) for o in opts)
            if force and not dry:
                return "git clean -f deletes untracked files for good."
        if sub in ("checkout", "restore") and any(t in (".", "./", "*", ":/") for t in targets):
            return "git %s on the whole tree discards local changes." % sub
        if sub == "branch" and any(o == "-D" or re.fullmatch(r"-[a-zA-Z]*D[a-zA-Z]*", o)
                                   for o in opts):
            return "git branch -D deletes a branch even if it is not merged."
        if sub == "stash" and targets[:1] in (["drop"], ["clear"]):
            return "dropping stashes loses work that no branch has."
        if sub in ("filter-branch", "filter-repo"):
            return "git %s rewrites the whole history." % sub
        if sub == "reflog" and "expire" in targets:
            return "expiring the reflog removes the safety net."
        if sub == "gc" and any(o.startswith("--prune=now") for o in opts):
            return "git gc --prune=now removes recoverable objects."
        if sub == "update-ref" and "-d" in opts:
            return "deleting a ref by hand is refused."
    return None


# --------------------------------------------------------------------------
# Hook 6: block-sql-destructive
# --------------------------------------------------------------------------

_DB_CLIENTS = {"psql", "mysql", "mariadb", "sqlite3", "sqlcmd", "mongosh", "mongo", "cockroach",
               "clickhouse-client", "duckdb", "usql"}
_DB_ADMIN = {("dropdb",), ("redis-cli",), ("mysqladmin",), ("rails",), ("rake",), ("prisma",),
             ("django-admin",), ("manage.py",), ("alembic",), ("knex",), ("sequelize",)}
_SQL_BAD = [
    (re.compile(r"\bdrop\s+(table|database|schema|view|index|user|role)\b", re.I), "DROP"),
    (re.compile(r"\btruncate\b", re.I), "TRUNCATE"),
    (re.compile(r"\balter\s+table\b.*\bdrop\s+(column|constraint)\b", re.I | re.S), "ALTER TABLE ... DROP"),
]
_ADMIN_BAD = re.compile(r"(flushall|flushdb|db:drop|db:reset|db:schema:load|db:migrate:reset|"
                        r"migrate\s+reset|migrate:fresh|reset_db|\bflush\b|downgrade\s+base|"
                        r"\bdrop\b|migrate:rollback)", re.I)


def sql_problem(text):
    for stmt in re.split(r";", text):
        for rx, label in _SQL_BAD:
            if rx.search(stmt):
                return "%s statement" % label
        if re.search(r"\bdelete\s+from\b", stmt, re.I) and not re.search(r"\bwhere\b", stmt, re.I):
            return "DELETE without WHERE"
        if re.search(r"\bupdate\b.*\bset\b", stmt, re.I | re.S) and not re.search(r"\bwhere\b", stmt, re.I):
            return "UPDATE without WHERE"
    return None


def _strings(value, depth=0):
    if depth > 4:
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            for s in _strings(v, depth + 1):
                yield s
    elif isinstance(value, (list, tuple)):
        for v in value:
            for s in _strings(v, depth + 1):
                yield s


def h_sql_destructive(ev):
    name = tool_name(ev)
    if name != "Bash":
        if re.search(r"sql|postgres|mysql|database|supabase|query|db_", name, re.I):
            for s in _strings(tool_input(ev)):
                problem = sql_problem(s)
                if problem:
                    return "%s in a database tool call." % problem
        return None
    for c in bash_commands(ev):
        joined = " ".join(c.argv[1:])
        if c.name in _DB_CLIENTS:
            problem = sql_problem(joined)
            if problem:
                return "%s sent to %s." % (problem, c.name)
        if c.name == "dropdb":
            return "dropdb deletes a whole database."
        if c.name in ("redis-cli", "mysqladmin", "rails", "rake", "prisma", "django-admin",
                      "manage.py", "alembic", "knex", "sequelize") or (
                      c.name.startswith("python") and any(a.endswith("manage.py") for a in c.argv)):
            if _ADMIN_BAD.search(joined):
                return "%s %s resets or destroys data." % (c.name, joined.strip()[:40])
    return None


# --------------------------------------------------------------------------
# Hook 7: block-protected-paths
# --------------------------------------------------------------------------

_LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock",
              "Gemfile.lock", "composer.lock", "uv.lock"}
_WRITERS = {"cp", "mv", "install", "ln", "tee", "truncate", "touch", "rm", "chmod", "dd"}


def protected_reason(path, project):
    if not path:
        return None
    p = path.replace("\\", "/")
    parts = [x for x in p.split("/") if x]
    base = parts[-1] if parts else ""
    if ".git" in parts[:-1] or base == ".git":
        return "'.git' internals must not be edited by hand."
    if ".github/workflows" in p or ".circleci" in parts or ".gitlab-ci.yml" == base:
        return "CI/CD workflow files are protected."
    if base in _LOCKFILES:
        return "lockfile '%s' is generated by the package manager." % base
    extra = os.environ.get("CLAUDE_HOOKS_PROTECTED", "")
    rel = os.path.relpath(p, project) if os.path.isabs(p) else p
    for pattern in [x.strip() for x in re.split(r"[,:]", extra) if x.strip()]:
        if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(base, pattern):
            return "matches CLAUDE_HOOKS_PROTECTED pattern '%s'." % pattern
    return None


def h_protected_paths(ev):
    project = project_dir(ev)
    name = tool_name(ev)
    if name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        return protected_reason(file_path(ev), project)
    for c in bash_commands(ev):
        paths = list(redirect_targets(c))
        if c.name in _WRITERS or (c.name == "sed" and any(
                a == "-i" or a.startswith("-i") or a == "--in-place" for a in c.argv[1:])):
            paths += _non_opts(c.argv[1:])
        for path in paths:
            reason = protected_reason(path, project)
            if reason:
                return reason
    return None


# --------------------------------------------------------------------------
# Hook 8: block-privileged-commands
# --------------------------------------------------------------------------

_FORK_BOMB = re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")
_HALT = {"shutdown", "reboot", "halt", "poweroff", "init", "telinit"}
_DISK = {"mkfs", "fdisk", "parted", "wipefs", "sfdisk", "diskutil", "mkswap"}


def h_privileged(ev):
    raw = tool_input(ev).get("command") if tool_name(ev) == "Bash" else None
    if isinstance(raw, str) and _FORK_BOMB.search(raw):
        return "fork bomb pattern."
    for c in bash_commands(ev):
        n = c.name
        args = c.argv[1:]
        if c.sudo or n in _PRIV or n == "su":
            return "privilege escalation (sudo/su/doas) is refused."
        if n in _HALT:
            return "%s stops the machine." % n
        if n.startswith("mkfs") or n in _DISK:
            return "%s can destroy a disk." % n
        if n == "dd" and any(a.startswith("of=/dev/") for a in args):
            return "dd writing to a device is refused."
        if any(t.startswith(("/dev/sd", "/dev/nvme", "/dev/disk", "/dev/hd")) for t in redirect_targets(c)):
            return "writing to a raw disk device is refused."
        if n in ("chmod", "chown", "chgrp"):
            recursive = any(a == "--recursive" or (a.startswith("-") and not a.startswith("--") and "R" in a)
                            for a in args)
            plain = _non_opts(args)
            if n == "chmod" and any(re.fullmatch(r"0?777|a\+rwx|ugo\+rwx", a) for a in plain):
                return "chmod 777 makes files writable by everyone."
            if recursive and any(a in ("/", "~", "/*", "$HOME") or a.startswith("~") for a in plain):
                return "recursive %s on / or the home directory is refused." % n
        if n == "crontab" and "-r" in args:
            return "crontab -r deletes every scheduled job."
        if n == "iptables" and ("-F" in args or "--flush" in args):
            return "flushing firewall rules is refused."
        if n == "ufw" and "disable" in args:
            return "disabling the firewall is refused."
        if n in ("kill", "killall", "pkill") and ("-1" in args or "-9" in args and "1" in args):
            return "killing process 1 or every process is refused."
        if n == "systemctl" and any(a in ("disable", "mask", "poweroff", "halt") for a in args):
            return "systemctl %s is refused." % args[0]
    return None


# --------------------------------------------------------------------------
# Hook 9: audit-log (never blocks)
# --------------------------------------------------------------------------

SECRET_PATTERNS = [
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("Anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI-style key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("Stripe live key", re.compile(r"\b[sr]k_live_[0-9a-zA-Z]{20,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("private key block", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
]


def redact(text):
    for label, rx in SECRET_PATTERNS:
        text = rx.sub("[REDACTED %s]" % label, text)
    return text


def audit_path(ev):
    custom = os.environ.get("CLAUDE_HOOKS_AUDIT")
    if custom:
        return custom
    return os.path.join(project_dir(ev), ".claude", "hooks-audit.jsonl")


def h_audit_log(ev):
    ti = tool_input(ev)
    summary = ti.get("command") or file_path(ev) or ti.get("pattern") or ti.get("url") or ""
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z",
        "event": ev.get("hook_event_name", ""),
        "session": ev.get("session_id", ""),
        "tool": tool_name(ev),
        "summary": redact(str(summary))[:300],
    }
    path = audit_path(ev)
    try:
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > 5 * 1024 * 1024:
            os.replace(path, path + ".1")
        with open(path, "a") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError as err:
        sys.stderr.write("%s audit-log: cannot write (%s)\n" % (NAME, err))
    return None


# --------------------------------------------------------------------------
# Hook 10: scan-prompt-secrets (UserPromptSubmit)
# --------------------------------------------------------------------------

def h_prompt_secrets(ev):
    prompt = ev.get("prompt")
    if not isinstance(prompt, str):
        return None
    for label, rx in SECRET_PATTERNS:
        if rx.search(prompt):
            return ("your prompt contains what looks like a secret (%s). It was not sent: "
                    "remove it and rotate it if it is real." % label)
    return None


# --------------------------------------------------------------------------
# Hook 11: emergency-stop
# --------------------------------------------------------------------------

def stop_files(ev):
    custom = os.environ.get("CLAUDE_HOOKS_STOP_FILE")
    if custom:
        return [custom]
    return [os.path.join(project_dir(ev), "STOP"),
            os.path.join(os.path.expanduser("~"), ".claude-hooks-stop")]


def h_emergency_stop(ev):
    for path in stop_files(ev):
        if os.path.exists(path):
            return "STOP file found (%s). Delete it to let the agent work again." % path
    return None


# --------------------------------------------------------------------------
# Hook 12: post-edit-check (PostToolUse)
# --------------------------------------------------------------------------

def h_post_edit_check(ev):
    if tool_name(ev) not in ("Write", "Edit", "MultiEdit"):
        return None
    path = file_path(ev)
    if not path or not os.path.isfile(path) or os.path.getsize(path) > 2 * 1024 * 1024:
        return None
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".py":
            with open(path, "rb") as handle:
                compile(handle.read(), path, "exec")  # compiles only, never runs
        elif ext == ".json":
            with open(path, "rb") as handle:
                json.loads(handle.read().decode("utf-8"))
        elif ext in (".sh", ".bash"):
            res = subprocess.run(["bash", "-n", path], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, timeout=10)
            if res.returncode != 0:
                return "shell syntax error in %s: %s" % (path, res.stderr.decode("utf-8", "replace")[:300])
        elif ext == ".toml":
            try:
                import tomllib
            except ImportError:
                return None
            with open(path, "rb") as handle:
                tomllib.loads(handle.read().decode("utf-8"))
    except (SyntaxError, ValueError) as err:
        return "syntax error in %s: %s. Fix it before going on." % (path, err)
    except (OSError, subprocess.SubprocessError):
        return None
    return None


# --------------------------------------------------------------------------
# Registry and entry point
# --------------------------------------------------------------------------

HOOKS = {
    "block-force-push": (h_force_push, "PreToolUse Bash", "refuses git push --force, -f, +refspec, --mirror"),
    "block-rm-rf": (h_rm_rf, "PreToolUse Bash", "refuses recursive deletes of /, ~, .., .git, wildcards"),
    "block-secret-files": (h_secret_files, "PreToolUse Bash|Read|Edit|Write", "refuses .env, keys, cloud credentials"),
    "block-pipe-to-shell": (h_pipe_to_shell, "PreToolUse Bash", "refuses curl | sh and friends"),
    "block-git-destructive": (h_git_destructive, "PreToolUse Bash", "refuses reset --hard, clean -f, branch -D"),
    "block-sql-destructive": (h_sql_destructive, "PreToolUse Bash|mcp", "refuses DROP, TRUNCATE, DELETE without WHERE"),
    "block-protected-paths": (h_protected_paths, "PreToolUse Bash|Write|Edit", "refuses edits of .git, CI files, lockfiles"),
    "block-privileged": (h_privileged, "PreToolUse Bash", "refuses sudo, mkfs, chmod 777, shutdown"),
    "audit-log": (h_audit_log, "any event", "appends a redacted JSON line per call, never blocks"),
    "scan-prompt-secrets": (h_prompt_secrets, "UserPromptSubmit", "stops a prompt that contains an API key"),
    "emergency-stop": (h_emergency_stop, "PreToolUse (all tools)", "refuses every tool call while a STOP file exists"),
    "post-edit-check": (h_post_edit_check, "PostToolUse Write|Edit", "syntax check of edited .py .json .sh .toml files"),
}

PRE_GUARDS = ["emergency-stop", "block-force-push", "block-rm-rf", "block-secret-files",
              "block-pipe-to-shell", "block-git-destructive", "block-sql-destructive",
              "block-protected-paths", "block-privileged"]


def run_hook(name, ev):
    """Return a reason string if the call must be blocked, else None."""
    if name == "guard-all":
        for sub in PRE_GUARDS:
            reason = HOOKS[sub][0](ev)
            if reason:
                return "[%s] %s" % (sub, reason)
        return None
    reason = HOOKS[name][0](ev)
    return "[%s] %s" % (name, reason) if reason else None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "--list"):
        out = ["%s: usage: claude_hooks.py <hook-name>   (JSON event on stdin)" % NAME, ""]
        for key in sorted(HOOKS):
            out.append("  %-24s %-34s %s" % (key, HOOKS[key][1], HOOKS[key][2]))
        out.append("  %-24s %-34s %s" % ("guard-all", "PreToolUse (all tools)", "runs the 9 blocking PreToolUse hooks in one process"))
        sys.stdout.write("\n".join(out) + "\n")
        return 0
    name = argv[0]
    if name != "guard-all" and name not in HOOKS:
        sys.stderr.write("%s: unknown hook '%s' (see --list)\n" % (NAME, name))
        return 2
    try:
        ev = json.loads(sys.stdin.read())
        if not isinstance(ev, dict):
            raise ValueError("event is not a JSON object")
    except ValueError as err:
        if name == "audit-log":
            return 0
        sys.stderr.write("BLOCKED by %s: cannot read the hook event (%s).\n" % (NAME, err))
        return 2
    try:
        reason = run_hook(name, ev)
    except Exception as err:  # fail closed: a crashing guard must not mean "allowed"
        if name == "audit-log":
            return 0
        sys.stderr.write("BLOCKED by %s: internal error in %s (%s).\n" % (NAME, name, err))
        return 2
    if reason:
        sys.stderr.write("BLOCKED by %s %s\n" % (NAME, reason))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
