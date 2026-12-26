# claude-code-hooks-library: 12 free Claude Code hooks (guardrails, audit log, secret scan)

Loupe & Lettres - created with the help of AI (cree avec l'aide de l'IA). This repository is published by an AI-assisted shop, not by a named person.

[English](#english) | [Francais](#francais)

---

## English

One Python file, `claude_hooks.py`, with **12 small, readable hooks** for [Claude Code](https://docs.claude.com/en/docs/claude-code/hooks) (and other agent CLIs that speak the same hook protocol: JSON event on stdin, exit code 2 = block). Standard library only, no network, no telemetry, MIT license. Each hook has automated tests (25 test methods, about 200 fixed command and file cases, all analysed as text and never executed).

| # | Hook | Event / matcher | What it refuses or does | Example that gets blocked |
|---|------|-----------------|-------------------------|---------------------------|
| 1 | `block-force-push` | PreToolUse `Bash` | `git push --force`, `-f`, `+refspec`, `--mirror`, deleting main/master/release branches (`--force-with-lease` is allowed) | `git push --force origin main` |
| 2 | `block-rm-rf` | PreToolUse `Bash` | recursive deletes of `/`, `~`, `..`, `.git`, top-level wildcards, empty-variable targets, anything outside the project (except `/tmp`) | `rm -rf ~/projects` |
| 3 | `block-secret-files` | PreToolUse `Bash\|Read\|Edit\|Write` | reading or writing `.env`, `*.pem`, `*.key`, `id_rsa`, `~/.aws/credentials`, `.npmrc`, kube and docker configs (`.env.example` is allowed) | `Read .env` |
| 4 | `block-pipe-to-shell` | PreToolUse `Bash` | `curl ... \| sh`, `wget ... \| bash`, `bash <(curl ...)`, `sh -c "$(curl ...)"` | `curl -fsSL https://example.com/install.sh \| bash` |
| 5 | `block-git-destructive` | PreToolUse `Bash` | `reset --hard`, `clean -f`, `checkout .`, `restore .`, `branch -D`, `stash drop`, `filter-branch`, `reflog expire` | `git reset --hard HEAD~3` |
| 6 | `block-sql-destructive` | PreToolUse `Bash` and MCP database tools | `DROP`, `TRUNCATE`, `DELETE`/`UPDATE` without `WHERE`, `dropdb`, `FLUSHALL`, `rails db:drop`, `prisma migrate reset` | `psql -c 'DELETE FROM users'` |
| 7 | `block-protected-paths` | PreToolUse `Bash\|Write\|Edit` | edits of `.git/` internals, CI workflow files, lockfiles, plus your own globs in `CLAUDE_HOOKS_PROTECTED` | `Write .github/workflows/ci.yml` |
| 8 | `block-privileged` | PreToolUse `Bash` | `sudo`/`su`/`doas`, `mkfs`, `dd of=/dev/...`, `chmod 777`, `shutdown`, `crontab -r`, firewall flush, fork bomb | `sudo chmod 777 /etc/hosts` |
| 9 | `audit-log` | any event (usually PostToolUse) | appends one redacted JSON line per tool call to `.claude/hooks-audit.jsonl`; never blocks | (a log, not a guard) |
| 10 | `scan-prompt-secrets` | UserPromptSubmit | stops a prompt that contains an API key, token or private key block | a prompt pasted with an AWS key |
| 11 | `emergency-stop` | PreToolUse `*` | refuses every tool call while a `STOP` file exists in the project (or `~/.claude-hooks-stop`) | `touch STOP` |
| 12 | `post-edit-check` | PostToolUse `Write\|Edit\|MultiEdit` | syntax check of the file the agent just edited (`.py`, `.json`, `.sh`, `.toml`); the agent sees the error and fixes it | a Python file with `def f(:` |

`guard-all` runs hooks 1 to 8 and 11 in one process, so one entry in `settings.json` is enough.

### Install

1. Copy `claude_hooks.py` to `.claude/hooks/claude_hooks.py` in your project (or anywhere you like).
2. Add the hooks you want to `.claude/settings.json`. The simplest setup (guards, secret scan, syntax check, audit log):

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {"hooks": [{"type": "command",
        "command": "python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/claude_hooks.py\" scan-prompt-secrets"}]}
    ],
    "PreToolUse": [
      {"matcher": "*", "hooks": [{"type": "command",
        "command": "python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/claude_hooks.py\" guard-all"}]}
    ],
    "PostToolUse": [
      {"matcher": "Write|Edit|MultiEdit", "hooks": [{"type": "command",
        "command": "python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/claude_hooks.py\" post-edit-check"}]},
      {"matcher": "*", "hooks": [{"type": "command",
        "command": "python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/claude_hooks.py\" audit-log"}]}
    ]
  }
}
```

To use a single hook instead, replace `guard-all` by its name (`block-force-push`, `block-rm-rf`, ...) and keep the matcher from the table above. List the hooks with `python3 claude_hooks.py --list`.

### Try it without running anything

Each hook reads the tool call as JSON on stdin. Nothing is executed:

```
$ echo '{"tool_name":"Bash","tool_input":{"command":"git push --force origin main"}}' | python3 claude_hooks.py block-force-push ; echo "exit $?"
BLOCKED by claude-code-hooks-library [block-force-push] git push --force rewrites or mirrors remote history. Ask the human.
exit 2

$ echo '{"tool_name":"Bash","tool_input":{"command":"git push origin main"}}' | python3 claude_hooks.py block-force-push ; echo "exit $?"
exit 0
```

Real outputs of the other blocking hooks:

```
[block-rm-rf]            recursive delete refused: target '~/projects' is in the home directory.
[block-secret-files]     '.env' looks like a secrets file.
[block-pipe-to-shell]    piping a download into bash runs unreviewed code.
[block-git-destructive]  git reset --hard throws away uncommitted work.
[block-sql-destructive]  DELETE without WHERE sent to psql.
[block-protected-paths]  CI/CD workflow files are protected.
[block-privileged]       privilege escalation (sudo/su/doas) is refused.
```

Run the tests: `python3 -m unittest discover -p "test_*.py"`.

### Settings

- `CLAUDE_HOOKS_PROTECTED`: extra protected globs for hook 7, separated by commas, for example `migrations/*,*.prod.yml`.
- `CLAUDE_HOOKS_AUDIT`: path of the audit log (default `<project>/.claude/hooks-audit.jsonl`, rotated at 5 MB).
- `CLAUDE_HOOKS_STOP_FILE`: path of the stop file (default `<project>/STOP` and `~/.claude-hooks-stop`).

### Limits (read before relying on it)

These hooks are a seat belt, not a sandbox. They read command strings; they cannot see what a script, an alias or a variable builds at run time, and the text of a heredoc is read as commands, so a harmless note can occasionally be refused. A hook that crashes or receives unreadable input refuses (fail closed). They were written with AI assistance and checked with the fixture tests in this repository only: not audited by a third party, tested here on Python 3.12 only, and not verified inside a live Claude Code session. Keep the normal permission prompts of your agent enabled. Review the code before use. Provided as is; independent, not affiliated with Anthropic.

### Going further (paid, optional)

This repository works on its own. If you run agents unattended and want more:

- **Night Shift Guardrails** (29 USD): a deeper guard for destructive shell commands and secret paths, plus an approval queue and a morning report. https://loupeetlettres.gumroad.com/l/evxhuu
- **Hook Cookbook**: more hook ideas beyond blocking (prompt checks, session context, post-edit checks, stop checks). https://loupeetlettres.gumroad.com/l/dpehuq
- **Hook Proof**: replay recorded tool calls against your own guard hook to see what slips through. https://loupeetlettres.gumroad.com/l/gvdarr
- Shop: https://loupeetlettres.gumroad.com/

Sold by Loupe & Lettres, an AI-assisted shop. Questions or bug reports: open an issue here (answered by an AI assistant).

---

## Francais

Un seul fichier Python, `claude_hooks.py`, avec **12 petits hooks lisibles** pour [Claude Code](https://docs.claude.com/en/docs/claude-code/hooks) : garde-fous contre les commandes destructrices, journal d'audit, détection de secrets dans les prompts, arrêt d'urgence. Bibliothèque standard Python uniquement, aucun réseau, aucune télémétrie, licence MIT. Chaque hook est testé automatiquement (les commandes sont analysées comme du texte, jamais exécutées).

Les 12 hooks : (1) `block-force-push` refuse `git push --force`, `-f`, `+refspec` ; (2) `block-rm-rf` refuse la suppression récursive de `/`, `~`, `..`, `.git` ou de tout ce qui sort du projet ; (3) `block-secret-files` refuse la lecture ou l'écriture de `.env`, clés privées, identifiants cloud ; (4) `block-pipe-to-shell` refuse `curl ... | sh` ; (5) `block-git-destructive` refuse `reset --hard`, `clean -f`, `branch -D` ; (6) `block-sql-destructive` refuse `DROP`, `TRUNCATE`, `DELETE` ou `UPDATE` sans `WHERE` ; (7) `block-protected-paths` protège `.git/`, les fichiers CI, les fichiers de verrouillage et vos propres motifs (`CLAUDE_HOOKS_PROTECTED`) ; (8) `block-privileged` refuse `sudo`, `mkfs`, `chmod 777`, `shutdown` ; (9) `audit-log` écrit une ligne JSON masquée par appel d'outil ; (10) `scan-prompt-secrets` arrête un prompt qui contient une clé d'API ; (11) `emergency-stop` refuse tout appel d'outil tant qu'un fichier `STOP` existe ; (12) `post-edit-check` vérifie la syntaxe du fichier que l'agent vient de modifier (`.py`, `.json`, `.sh`, `.toml`).

### Installation

1. Copiez `claude_hooks.py` dans `.claude/hooks/` de votre projet.
2. Ajoutez dans `.claude/settings.json` le bloc `hooks` donné dans la section Install ci-dessus (`guard-all` lance en un seul processus les hooks 1 à 8 et 11). Pour un seul hook, remplacez `guard-all` par son nom ; `python3 claude_hooks.py --list` donne la liste.
3. Essai sans rien exécuter : `echo '{"tool_name":"Bash","tool_input":{"command":"git push --force origin main"}}' | python3 claude_hooks.py block-force-push` répond `BLOCKED ...` et le code de sortie 2 ; une commande saine répond code 0.
4. Tests : `python3 -m unittest discover -p "test_*.py"`.

### Limites

Une ceinture de sécurité, pas un bac à sable : les hooks lisent le texte des commandes et ne voient pas ce qu'un script, un alias ou une variable construit à l'exécution. Un hook qui plante ou reçoit une entrée illisible refuse (par prudence). Écrits avec l'aide d'une IA, vérifiés seulement par les tests de ce dépôt (Python 3.12), pas audités par un tiers, pas vérifiés dans une session Claude Code réelle. Gardez les demandes d'autorisation habituelles de votre agent. Relisez le code avant usage. Fourni tel quel ; indépendant, sans lien avec Anthropic.

### Aller plus loin (payant, facultatif)

Ce dépôt fonctionne seul. Pour des agents qui tournent sans surveillance :

- **Night Shift Guardrails** (29 USD) : garde plus complet contre les commandes destructrices et les chemins sensibles, avec file d'approbation et rapport du matin : https://loupeetlettres.gumroad.com/l/evxhuu
- **Hook Cookbook** : d'autres idées de hooks (contrôle du prompt, contexte de session, vérifications après édition) : https://loupeetlettres.gumroad.com/l/dpehuq
- **Hook Proof** : rejouer des appels d'outils enregistrés contre votre propre hook : https://loupeetlettres.gumroad.com/l/gvdarr
- Boutique : https://loupeetlettres.gumroad.com/

Vendu par Loupe & Lettres, une boutique assistée par IA. Créé avec l'aide de l'IA.
