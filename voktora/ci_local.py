"""
Voktora — ci_local
Essayer la CI GitHub d'un projet chez soi : les workflows sont lus, traduits en un script par tâche, puis exécutés dans un
conteneur Docker sur une COPIE du projet. Rien n'est exécuté directement sur la machine.

Ce n'est pas GitHub : les actions tierces ne sont pas rejouées, et Windows / macOS ne s'émulent pas.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

MARK = "@@voktora-step"
MAX_MATRIX, MAX_LOG, TIMEOUT = 6, 200_000, 1800
MAX_FILE, MAX_NODES = 256 * 1024, 20_000
IGNORED = ("node_modules", "target", ".venv", "venv", "__pycache__", "dist")
_EXPR = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# outil absent de l'image principale : installé à l'intérieur du conteneur (réseau requis)
_EXTRA = {
    "rust": ('command -v cargo >/dev/null || { curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal; }\n'
             'echo "$HOME/.cargo/bin" >> "$GITHUB_PATH"'),
    "node": "command -v node >/dev/null || { apt-get update -qq && apt-get install -y -qq nodejs npm; }",
}
_VERSION = re.compile(r"[0-9]+(\.[0-9]+){0,2}\Z")


@dataclass
class Step:
    name: str
    script: str = ""                     # vide : étape non rejouée
    note: str = ""
    env: dict[str, str] = field(default_factory=dict)
    directory: str = ""
    soft: bool = False                   # continue-on-error


@dataclass
class Job:
    ident: str
    title: str
    image: str = ""                      # vide : tâche non émulable
    steps: list[Step] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    needs: list[str] = field(default_factory=list)


@dataclass
class Plan:
    jobs: list[Job] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass
class Result:
    job: str
    ok: bool | None                      # None : non exécutée
    failed_step: str = ""
    log: str = ""


def workflows(project: Path | str) -> list[Path]:
    folder = Path(project) / ".github" / "workflows"
    return sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")])


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _bounded(data, limit: int = MAX_NODES) -> None:
    """Refuse un document qui, alias YAML développés, serait énorme ou circulaire (« bombe »)."""
    stack, seen = [(data, 0)], 0
    while stack:
        value, depth = stack.pop()
        seen += 1
        if seen > limit or depth > 40:
            raise ValueError("document trop grand")
        if isinstance(value, dict):
            stack.extend((v, depth + 1) for v in value.values())
        elif isinstance(value, list):
            stack.extend((v, depth + 1) for v in value)


def _substitute(text: str, matrix: dict, unknown: set[str]) -> str:
    def value(match):
        expression = match.group(1)
        if expression.startswith("matrix.") and expression[7:] in matrix:
            return str(matrix[expression[7:]])
        unknown.add(expression)
        return ""

    return _EXPR.sub(value, str(text)).replace("\x00", "")


def _combinations(strategy) -> list[dict]:
    matrix = dict(_dict(_dict(strategy).get("matrix")))
    include = matrix.pop("include", None)
    matrix.pop("exclude", None)
    combos = [{}]
    for key, values in matrix.items():
        if isinstance(values, list) and values:       # borné à chaque étape : jamais le produit complet en mémoire
            combos = [{**c, key: v} for c in combos for v in values[:MAX_MATRIX]][:MAX_MATRIX]
    if isinstance(include, list):
        extra = [e for e in include[:MAX_MATRIX] if isinstance(e, dict)]
        combos = combos + extra if matrix else (extra or combos)
    return combos[:MAX_MATRIX]


def _image(action: str, options: dict, matrix: dict, unknown: set[str]) -> str:
    def version(key: str, default: str) -> str:
        found = _substitute(options.get(key, ""), matrix, unknown).strip().removesuffix(".x")
        return found if _VERSION.match(found) else default

    if action == "actions/setup-python":
        return f"python:{version('python-version', '3')}-bookworm"
    if action == "actions/setup-node":
        return f"node:{version('node-version', '22')}-bookworm"
    if action == "actions/setup-go":
        return f"golang:{version('go-version', '1')}-bookworm"
    if action == "actions/setup-java":
        return f"eclipse-temurin:{version('java-version', '21')}-jdk"
    return "rust:bookworm" if "rust-toolchain" in action or action == "actions-rs/toolchain" else ""


def _job(ident: str, spec: dict, matrix: dict, env: dict, problems: list[str], where: str) -> Job:
    unknown: set[str] = set()
    runner = _substitute(spec.get("runs-on", "") if not isinstance(spec.get("runs-on"), list)
                         else " ".join(map(str, spec["runs-on"])), matrix, unknown).lower()
    suffix = f" ({', '.join(str(v) for v in matrix.values())})" if matrix else ""
    job = Job(ident, f"{spec.get('name', ident)}{suffix}".replace("${{", "").replace("}}", ""))
    needs = spec.get("needs") or []
    job.needs = [needs] if isinstance(needs, str) else [str(n) for n in needs] if isinstance(needs, list) else []
    if "uses" in spec:
        problems.append(f"{where} : tâche « {ident} » qui appelle un autre workflow, non rejouée.")
        return job
    if "windows" in runner or "macos" in runner:
        problems.append(f"{where} : « {job.title} » vise {runner} — non émulable ici, à vérifier sur GitHub.")
        return job
    container = spec.get("container")
    images = [str(container.get("image", "") if isinstance(container, dict) else container)] if container else []
    if spec.get("services"):
        problems.append(f"{where} : « {job.title} » utilise des services (base de données…), non démarrés.")
    for name, value in {**env, **_dict(spec.get("env"))}.items():
        if _ENV_NAME.match(str(name)):
            job.env[str(name)] = _substitute(value, matrix, unknown)
    steps = spec.get("steps") if isinstance(spec.get("steps"), list) else []
    for number, raw in enumerate(steps[:200], 1):
        if not isinstance(raw, dict):
            continue
        uses = str(raw.get("uses", ""))
        action = uses.split("@")[0]
        step = Step(str(raw.get("name") or action or f"étape {number}"), soft=bool(raw.get("continue-on-error")))
        if uses:
            if uses.endswith(("@master", "@main")):
                problems.append(f"{where} : « {uses} » suit une branche : figez une version ou un commit.")
            if image := _image(action, _dict(raw.get("with")), matrix, unknown):
                images.append(image)
                step.note = f"fourni par l'image {image}"
            elif action == "astral-sh/setup-uv":
                step.script, step.note = "command -v uv >/dev/null || pip install -q uv", "uv installé avec pip"
            elif action == "actions/checkout":
                step.note = "le projet est déjà copié"
            else:
                step.note = "action non rejouée"
                problems.append(f"{where} : action « {action} » non rejouée.")
        elif "run" in raw:
            shell = (str(raw.get("shell", "bash")).split() or ["bash"])[0]
            if "if" in raw and str(raw["if"]).strip() not in ("always()", "success()"):
                step.note = f"condition « {raw['if']} » non évaluée : étape sautée"
            elif shell not in ("bash", "sh", "python"):
                step.note = f"interpréteur « {shell} » indisponible"
            else:
                body = _substitute(raw["run"], matrix, unknown)
                step.script = f"python3 -c {shlex.quote(body)}" if shell == "python" else body
                step.directory = _substitute(raw.get("working-directory", ""), matrix, unknown)
                for name, value in _dict(raw.get("env")).items():
                    if _ENV_NAME.match(str(name)):
                        step.env[str(name)] = _substitute(value, matrix, unknown)
        job.steps.append(step)
    job.image = images[0] if images else "ubuntu:24.04"
    if not re.match(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*\Z", job.image):          # jamais une option de docker
        problems.append(f"{where} : image « {job.image} » refusée.")
        job.image = ""
    others = sorted({i.split(":")[0] for i in images[1:]} - {job.image.split(":")[0]})
    for tool in [t for t in others if t in _EXTRA and job.image]:
        wanted = next(i for i in images if i.split(":")[0] == tool)
        step = next(s for s in job.steps if s.note == f"fourni par l'image {wanted}")
        step.script, step.note = _EXTRA[tool], f"{tool} installé dans le conteneur"
        others.remove(tool)
    if others:
        problems.append(f"{where} : « {job.title} » demande aussi {', '.join(others)} : absent de l'image {job.image}.")
    for expression in sorted(unknown):
        kind = "secret non fourni" if expression.startswith("secrets.") else "expression non évaluée"
        problems.append(f"{where} : {kind} « {expression} » (remplacé par du vide).")
    if "timeout-minutes" not in spec:
        problems.append(f"{where} : « {job.title} » sans timeout-minutes : une tâche bloquée tourne jusqu'à 6 h.")
    return job


def load(project: Path | str) -> Plan:
    plan = Plan()
    files = workflows(project)
    if not files:
        plan.problems.append("Aucun workflow dans .github/workflows.")
    for path in files:
        try:
            if path.stat().st_size > MAX_FILE:
                raise ValueError("fichier trop grand")
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            _bounded(data)
            jobs = data["jobs"]
            assert isinstance(jobs, dict)
        except (OSError, UnicodeError, yaml.YAMLError, KeyError, TypeError, AssertionError, ValueError,
                RecursionError) as exc:
            plan.problems.append(f"{path.name} : illisible ({type(exc).__name__}).")
            continue
        for ident, spec in jobs.items():
            if not isinstance(spec, dict):
                continue
            for matrix in _combinations(spec.get("strategy")):
                plan.jobs.append(_job(str(ident), spec, matrix, _dict(data.get("env")), plan.problems, path.name))
            if len(plan.jobs) > 100:
                plan.problems.append(f"{path.name} : plus de 100 tâches, le reste est ignoré.")
                break
    plan.problems = list(dict.fromkeys(plan.problems))
    return plan


def script_of(job: Job, owner: str = "") -> str:
    """Script bash d'une tâche : chaque étape dans son sous-shell, repérée dans le journal."""
    lines = ["set -u", "export CI=true GITHUB_ACTIONS=true GITHUB_WORKSPACE=/work",
             "export GITHUB_ENV=/tmp/gh_env GITHUB_OUTPUT=/tmp/gh_out GITHUB_PATH=/tmp/gh_path GITHUB_STEP_SUMMARY=/tmp/gh_sum",
             "touch /tmp/gh_env /tmp/gh_out /tmp/gh_path /tmp/gh_sum",
             # les images n'ont pas « sudo » : une fonction suffit, sans rien écrire sur le disque
             'command -v sudo >/dev/null || { sudo() { while [[ "${1:-}" == -* ]]; do shift; done; "$@"; }; export -f sudo; }']
    if owner:                                       # la copie reste supprimable par l'utilisateur
        lines.append(f"trap 'chown -R {owner} /work' EXIT")
    for index, step in enumerate(job.steps):
        if not step.script:
            continue
        exports = "".join(f"export {k}={shlex.quote(v)}; " for k, v in step.env.items())
        move = f"cd {shlex.quote(step.directory)} && " if step.directory else ""
        lines += [f"echo '{MARK} {index}'", "set -a; . /tmp/gh_env 2>/dev/null; set +a",
                  'while read -r p; do PATH="$p:$PATH"; done </tmp/gh_path',
                  f"(cd /work && {exports}{move}bash -eo pipefail -c {shlex.quote(step.script)})"]
        if not step.soft:
            lines.append(f"code=$?; [ $code -eq 0 ] || {{ echo '{MARK}-failed {index}'; exit $code; }}")
    return "\n".join(lines) + "\n"


def docker_available() -> str:
    """'' si Docker répond, sinon la raison."""
    if not shutil.which("docker"):
        return "Docker n'est pas installé."
    try:
        done = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "Docker ne répond pas."
    return "" if done.returncode == 0 else "Le service Docker n'est pas démarré, ou vous n'y avez pas accès."


def command(job: Job, folder: Path, name: str, network: bool = True) -> list[str]:
    """Commande docker : la copie seule est montée ; aucune variable de la machine n'est transmise."""
    args = ["docker", "run", "--rm", "--name", name, "--memory", "4g", "--cpus", "2", "--pids-limit", "1024",
            "--security-opt", "no-new-privileges", "-v", f"{folder}:/work", "-w", "/work"]
    if not network:
        args += ["--network", "none"]
    for key, value in job.env.items():
        args += ["-e", f"{key}={value}"]
    return [*args, job.image, "bash", "-s"]


def _docker(args: list[str], script: str, on_line: Callable[[str], None], cancelled: Callable[[], bool]) -> int:
    name = args[args.index("--name") + 1]
    with tempfile.TemporaryFile() as feed:
        feed.write(script.encode())
        feed.seek(0)
        process = subprocess.Popen(args, stdin=feed, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   errors="replace")
        import threading
        finished = threading.Event()

        def watch():                                    # annulation et délai maximal, même sans sortie
            waited = 0.0
            while not finished.wait(0.5):
                waited += 0.5
                if cancelled() or waited > TIMEOUT:
                    subprocess.run(["docker", "kill", name], capture_output=True, check=False)
                    return

        threading.Thread(target=watch, daemon=True).start()
        try:
            for line in process.stdout:
                on_line(line.rstrip("\n"))
            return process.wait()
        finally:
            finished.set()


def run(project: Path | str, plan: Plan, network: bool = True, on_line: Callable[[str], None] = lambda _l: None,
        cancelled: Callable[[], bool] = lambda: False, runner=_docker) -> list[Result]:
    """Exécute les tâches dans l'ordre de leurs dépendances, chacune sur une copie neuve du projet."""
    results: list[Result] = []
    state: dict[str, bool] = {}
    pending = list(plan.jobs)
    known = {j.ident for j in pending}
    while pending and not cancelled():
        ready = [j for j in pending if all(n in state or n not in known for n in j.needs)
                 and not any(o.ident in j.needs for o in pending if o is not j)]
        job = (ready or pending)[0]
        pending.remove(job)
        if not job.image or any(state.get(n) is False for n in job.needs):
            results.append(Result(job.title, None, log="Dépendance en échec." if job.image else "Non émulable."))
            continue
        with tempfile.TemporaryDirectory(prefix="voktora-ci-", ignore_cleanup_errors=True) as temporary:
            folder = Path(temporary) / "work"
            shutil.copytree(project, folder, symlinks=True, ignore=shutil.ignore_patterns(*IGNORED))
            owner = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else ""
            log: list[str] = []
            failed: list[int] = []

            def line(text: str, log=log, failed=failed, job=job) -> None:
                if text.startswith(MARK + "-failed "):
                    failed.append(int(text.rsplit(" ", 1)[1]))
                    return
                if text.startswith(MARK + " "):
                    text = f"▶ {job.steps[int(text.rsplit(' ', 1)[1])].name}"
                log.append(text)
                on_line(text)

            line(f"══ {job.title} — image {job.image}")
            name = f"voktora-ci-{uuid.uuid4().hex[:12]}"
            try:
                code = runner(command(job, folder, name, network), script_of(job, owner), line, cancelled)
            except OSError as exc:
                code, log = 1, [*log, f"Impossible de lancer Docker : {exc}"]
        step = job.steps[failed[0]].name if failed else ""
        state[job.ident] = state.get(job.ident, True) and code == 0
        results.append(Result(job.title, code == 0, step, "\n".join(log)[-MAX_LOG:]))
    return results
