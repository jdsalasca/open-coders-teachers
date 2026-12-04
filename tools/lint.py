"""Ejecuta el linter de cada lenguaje sobre los archivos indicados.

uso:
  python tools/lint.py             # todo el repo
  python tools/lint.py --fix       # arregla y vuelve a revisar
  python tools/lint.py --fix --unsafe   # incluye arreglos que cambian comportamiento
  python tools/lint.py --staged    # solo lo que esta en el indice
  python tools/lint.py --hook --staged  # hook consultivo: informa y permite
  python tools/lint.py --base develop   # solo lo que difiere de develop (merge-base)
  python tools/lint.py --changed main   # alias de --base
  python tools/lint.py <ruta> --validate  # violaciones por archivo y aspecto
  python tools/lint.py <ruta> --validate --json  # el mismo reporte, JSON
  python tools/lint.py <ruta> --validate --fix   # arregla lo determinista y reporta
  python tools/lint.py --audit     # vulnerabilidades en dependencias
  python tools/lint.py --security  # secretos, patrones inseguros y dependencias
  python tools/lint.py --skip "motivo"  # permite el proximo commit mostrando hallazgos
  python tools/lint.py a.py b.ts   # archivos concretos

Sale 0 si todo pasa, 1 si hay problemas, 2 si falta una herramienta.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

from lintlib import (
    abstractions,
    architecture,
    common,
    java_quality,
    portable_quality,
    review_quality,
    test_quality,
    ts_quality,
)
from lintlib.audit import (  # noqa: F401 - reexportado para tests y CLI
    AUDIT,
    MUTATION,
    audit,
    mutation,
    osv_queries,
    parse_cargo_lock,
    parse_maven_dependencies,
    parse_osv_response,
    security,
)
from lintlib.common import (
    LANGS,
    ROOT,
    SKIP_FILE,
    SKIP_LOG,
    SKIP_TTL,
    Command,
    Lang,
    candidates,
    changed_files,
    expand,
    git_files,
    lang_by_folder,
    lang_for,
    languages_of,
    root_command,
    run,
    should_run,
    staged_deleted,
    walk_files,
)
from lintlib.portable import (
    Project,
    discover,
    portable,
    portable_size,
    project_warnings,
    target_flags,
)
from lintlib.portable_quality import ValidateOptions, portable_validate
from lintlib.quality import (
    Check,
    Report,
    Violation,
    action_of,
    dedupe,
    parse_command,
    parse_generic,
    render_json,
    render_report,
    render_text,
    to_violation,
)

__all__ = [
    "LANGS",
    "ROOT",
    "SKIP_FILE",
    "SKIP_LOG",
    "SKIP_TTL",
    "Lang",
    "Project",
    "add_config_langs",
    "classify",
    "consume_skip",
    "discover",
    "expand",
    "lang_for",
    "languages_of",
    "missing_tests",
    "osv_queries",
    "parse_cargo_lock",
    "parse_maven_dependencies",
    "parse_osv_response",
    "portable",
    "portable_size",
    "project_warnings",
    "size_check",
    "slop_check",
    "target_flags",
    "write_skip",
]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def skip_warning(reason: str, origin: str) -> None:
    """Aviso cuando se omite la verificacion nativa a proposito."""
    print(f"\n[AVISO] Commit con {origin}.")
    print(f"  Motivo declarado: {reason}")
    print("  Esto NO es una aprobacion.")
    print("  El analisis estatico se ejecuta igual; build y tests se omiten.")
    print("  Pide confirmacion del skip al humano, dile lo que vas a permitir")
    print("  y el porque antes de hacerlo.")


def _git_output(root: Path, *args: str) -> str | None:
    """Salida de git, o None si el comando falla."""
    proc = subprocess.run(  # noqa: S603 - git esta en el PATH
        ["git", *args],  # noqa: S607 - git esta en el PATH
        cwd=root,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _effective_git_dir(root: Path) -> Path | None:
    """Directorio git efectivo del worktree."""
    found = _git_output(root, "rev-parse", "--absolute-git-dir")
    return Path(found) if found else None


def write_skip(reason: str, root: Path | None = None) -> int:
    """Deja un permiso de un solo uso ligado al arbol staged."""
    text = reason.strip()
    if not text:
        print("[X] --skip necesita un motivo no vacio.")
        return 2
    base = (root or ROOT).resolve()
    git_dir = _effective_git_dir(base)
    if git_dir is None:
        print("[X] No es un repositorio git.")
        return 2
    tree = _git_output(base, "write-tree")
    if tree is None:
        print("[X] No pude leer el arbol staged para ligar el skip.")
        return 2
    path = git_dir / "lint-skip"
    path.write_text(
        json.dumps({"reason": text, "created": time.time(), "tree": tree}),
        encoding="utf-8",
    )
    path.chmod(0o600)
    skip_warning(text, "--skip")
    print("\n  El proximo `git commit` corre el analisis estatico y omite build/tests.")
    print("  Un solo uso, 10 minutos, ligado al arbol staged.")
    return 0


def consume_skip(root: Path | None = None) -> str | None:
    """Consume el permiso si sigue vigente y el arbol staged no cambio."""
    base = (root or ROOT).resolve()
    git_dir = _effective_git_dir(base)
    if git_dir is None:
        return None
    path = git_dir / "lint-skip"
    if not path.exists():
        return None
    consumed = path.with_name(f"lint-skip.{os.getpid()}.used")
    try:
        os.replace(path, consumed)
    except OSError:
        return None
    try:
        data = json.loads(consumed.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    finally:
        consumed.unlink(missing_ok=True)
    reason = str(data.get("reason", "")).strip()
    expired = time.time() - float(data.get("created", 0)) > SKIP_TTL
    tree = _git_output(base, "write-tree")
    if expired:
        print("\n[AVISO] El skip caduco; se ejecuta la revision normal.")
    elif tree is None or data.get("tree") != tree:
        print("\n[AVISO] El arbol staged cambio desde --skip; se ejecuta la revision normal.")
    elif not reason:
        print("\n[AVISO] El skip no tiene motivo; se ejecuta la revision normal.")
    else:
        with (git_dir / "lint-skip.log").open("a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{reason}\n")
        return reason
    return None


def _verdict_name(status: int) -> str:
    """Nombre estable del veredicto tecnico."""
    return {0: "aprobado", 1: "bloqueado"}.get(status, "incompleto")


def print_skip_banner(reason: str, args: argparse.Namespace, status: int) -> None:
    """Separa el veredicto tecnico de la decision consultiva del hook."""
    headline = "sin hallazgos bloqueantes" if status == 0 else "hay un riesgo de comportamiento"
    print(f"\nTeacher · commit permitido · {headline}")
    print(f"  --skip aplicado: {reason}")
    print("  Checks omitidos: build, tests y cobertura.")
    print("  Checks ejecutados: analisis estatico del indice (detalle en el reporte).")
    print(f"  Veredicto tecnico: {_verdict_name(status)} (exit {status})")
    print("  Decision del hook: permitir (modo consultivo)")
    command = "python tools/lint.py --validate --staged --verify"
    if args.project:
        command = f"python tools/lint.py --project {args.project} --validate --staged --verify"
    print(f"  Para completar la verificacion: {command}")


def print_hook_banner(status: int) -> None:
    """Aviso del modo consultivo del hook."""
    verdict = _verdict_name(status)
    print(f"\nTeacher · commit permitido · veredicto tecnico: {verdict}")
    if status == 0:
        print("  Sin hallazgos en el analisis.")
    else:
        print("  Hay hallazgos o verificacion incompleta; revisalos antes de seguir.")
    print("  Decision del hook: permitir (modo consultivo)")


def go_cover(cmd: Command, lang: Lang) -> tuple[int | None, str]:
    """Corre las pruebas de Go y exige 50% de cobertura total."""
    code, output = run(cmd, lang, [])
    if code is None or code != 0:
        return code, output
    code, report = run(Command(["go", "tool", "cover", "-func=coverage.out"]), lang, [])
    if code is None or code != 0:
        return code, report
    total = next(
        (
            float(line.split()[-1].rstrip("%"))
            for line in report.splitlines()
            if line.startswith("total:")
        ),
        0.0,
    )
    run(
        Command(["go", "tool", "cover", "-html=coverage.out", "-o", "coverage.html"]),
        lang,
        [],
    )
    if total < 50.0:
        return 1, f"{report}\n[!] cobertura total {total:.1f}% < 50%"
    return 0, f"  cobertura Go: {total:.1f}%"


def execute(
    cmd: Command, lang: Lang, files: list[str], validate: bool = False
) -> tuple[int | None, str]:
    """Ejecuta un comando de revision, con su parser si lo tiene."""
    if cmd.parser == "go-cover":
        return go_cover(cmd, lang)
    argv = list(cmd.validate_argv) if validate and cmd.validate_argv else None
    return run(cmd, lang, files, argv)


def tool_missing(code: int | None, output: str) -> bool:
    """True si el comando no arranco: herramienta ausente, no hallazgo."""
    return code is None or code == 127 or "command not found" in output


# Marcadores de código generado sin cuidado. "needs" es la marca de
# justificación que debe seguir a la directiva en la misma línea.
SLOP_RULES = (
    (
        (".ts", ".tsx", ".js", ".jsx"),
        re.compile(r"\b(?:it|test|describe)\.only\s*\("),
        "test enfocado (.only)",
        None,
    ),
    (
        (".ts", ".tsx", ".js", ".jsx"),
        re.compile(r"\b(?:it|test|describe)\.skip\s*\("),
        "test omitido (.skip)",
        None,
    ),
    (
        (".ts", ".tsx", ".js", ".jsx"),
        re.compile(r"\b(?:xit|xdescribe)\s*\("),
        "test omitido (xit/xdescribe)",
        None,
    ),
    (
        (".ts", ".tsx", ".js", ".jsx"),
        re.compile(r"eslint-disable(?:-next-line|-line)?"),
        "eslint-disable",
        "--",
    ),
    (
        (".py",),
        re.compile(r"pytest\.mark\.skip\b(?!if)"),
        "test omitido (pytest.mark.skip)",
        None,
    ),
    ((".py",), re.compile(r"@unittest\.skip\b"), "test omitido (unittest.skip)", None),
    ((".py",), re.compile(r"#\s*noqa"), "noqa", " - "),
    (
        (".ts", ".tsx", ".js", ".jsx"),
        re.compile(
            r"^\s*//\s*(?:const|let|var|function|class|if|for|while|return|import|export)\b"
        ),
        "codigo comentado",
        None,
    ),
    (
        (".py",),
        re.compile(r"^\s*#\s*(?:def|class|import|from|return|if|for|while)\b"),
        "codigo comentado",
        None,
    ),
    (
        (".tsx",),
        re.compile(r"#[0-9a-fA-F]{3,8}\b"),
        "color hex en TSX (usa tokens SCSS)",
        None,
    ),
    ((".java",), re.compile(r"@Disabled\b"), "test deshabilitado (@Disabled)", None),
    ((".go",), re.compile(r"//\s*nolint"), "nolint", "//"),
    ((".rs",), re.compile(r"#\[allow\("), "allow sin justificar", "reason"),
)


def slop_check(files: list[str], base: Path = ROOT) -> tuple[int, list[str]]:
    """Busca tests apagados y supresiones sin justificar."""
    status = 0
    lines: list[str] = []
    for name in files:
        suffix = Path(name).suffix
        rules = [
            (pattern, label, needs) for exts, pattern, label, needs in SLOP_RULES if suffix in exts
        ]
        if not rules:
            continue
        try:
            content = (base / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for number, line in enumerate(content, 1):
            for pattern, label, needs in rules:
                match = pattern.search(line)
                if not match:
                    continue
                if needs and needs in line[match.end() :]:
                    continue
                lines.append(f"  {name}:{number}: {label} sin justificar: {line.strip()}")
                status = 1
    return status, lines


def size_check(lang: Lang, files: list[str], base: Path = ROOT) -> tuple[int, list[str]]:
    """Reporta archivos que exceden el maximo de lineas del lenguaje."""
    if not lang.max_file_lines:
        return 0, []
    status = 0
    lines: list[str] = []
    for name in files:
        if Path(name).suffix not in lang.exts:
            continue
        try:
            total = sum(1 for _ in (base / name).open(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if total > lang.max_file_lines:
            lines.append(f"  {name}:1 archivo de {total} lineas (maximo {lang.max_file_lines})")
            status = 1
    return status, lines


def gate_violations(size_lines: list[str], slop_lines: list[str]) -> list[Violation]:
    """Convierte los chequeos propios del runner en violaciones."""
    out: list[Violation] = []
    for line in size_lines:
        match = re.match(r"^\s*(.+?):1 archivo de (\d+) lineas \(maximo (\d+)\)", line)
        if match:
            message = f"archivo de {match.group(2)} lineas (maximo {match.group(3)})"
            out.append(
                Violation(
                    match.group(1),
                    1,
                    1,
                    "srp",
                    "max-file-lines",
                    message,
                    "gate",
                    False,
                )
            )
    for line in slop_lines:
        match = re.match(r"^\s*(.+?):(\d+): (.+)$", line)
        if match:
            out.append(
                Violation(
                    match.group(1),
                    int(match.group(2)),
                    1,
                    "calidad",
                    "slop",
                    match.group(3),
                    "gate",
                    False,
                )
            )
    return out


def banned_violations(banned: list[str]) -> list[Violation]:
    """Convierte las extensiones prohibidas en violaciones."""
    out: list[Violation] = []
    for line in banned:
        match = re.match(r"^\s*(.+?): extension prohibida", line)
        if match:
            out.append(
                Violation(
                    match.group(1),
                    1,
                    1,
                    "calidad",
                    "extension-prohibida",
                    "usa SCSS en lugar de CSS",
                    "estructura",
                    False,
                )
            )
    return out


def repo_category(label: str) -> str:
    """Categoria de un chequeo del repo por su nombre."""
    if "nombres" in label:
        return "nombres"
    if "format" in label or "prettier" in label:
        return "formato"
    return "calidad"


def repo_violations(lines: list[str]) -> list[Violation]:
    """Convierte la salida de los chequeos del repo en violaciones."""
    out: list[Violation] = []
    label = "repo"
    failed = False
    parsed = 0
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[X] falta"):
            # Una herramienta ausente no es un hallazgo: el estado 2 lo reporta.
            label = stripped[3:].strip()
            failed = False
            parsed = 0
            continue
        if stripped.startswith("[X]"):
            if failed and parsed == 0:
                out.append(repo_fallback(label))
            label = stripped[3:].strip()
            failed = True
            parsed = 0
            continue
        if not stripped or stripped.startswith(("ok:", "==")):
            continue
        for finding in parse_generic(stripped, label):
            out.append(to_violation(finding, "", repo_category(label)))
            parsed += 1
    if failed and parsed == 0:
        out.append(repo_fallback(label))
    return out


def repo_fallback(label: str) -> Violation:
    """Violacion de repo sin archivo concreto en la salida."""
    return Violation(
        "repo",
        1,
        1,
        repo_category(label),
        label,
        "revisa la salida del gate",
        "repo",
        False,
    )


def abstraction_violations(lang: Lang) -> list[Violation]:
    """Puertos, DIP y abstracciones operacionales del lenguaje."""
    return abstractions.analyze(ROOT / lang.folder, lang.name, lang.folder)


def engine_violations(lang: Lang, root: Path | None = None, deep: bool = False) -> list[Violation]:
    """Analisis estructural propio: capas, tests y reglas del gate por lenguaje.

    Corre en todos los modos, incluido ``--fast``: mira archivos, no herramientas.
    Con ``root`` apunta al arbol materializado del indice o del commit.
    """
    folder = (root or ROOT) / lang.folder
    language = "typescript" if lang.name == "react" else lang.name
    found: list[Violation] = []
    if lang.name == "java":
        found.extend(java_quality.analyze(folder))
        found.extend(review_quality.analyze(folder, "java", deep))
    elif language in {"python", "go", "typescript", "rust"}:
        found.extend(architecture.analyze(folder, language))
        found.extend(test_quality.analyze(folder, language))
        found.extend(review_quality.analyze(folder, language, deep))
        if language == "typescript":
            found.extend(ts_quality.strict_config_violations(folder))
    return [replace(violation, path=f"{lang.folder}/{violation.path}") for violation in found]


@contextlib.contextmanager
def at_root(root: Path) -> Iterator[None]:
    """Ejecuta el gate con ROOT apuntando al arbol materializado."""
    original_lint = globals()["ROOT"]
    original_common = common.ROOT
    globals()["ROOT"] = root
    common.ROOT = root
    try:
        yield
    finally:
        globals()["ROOT"] = original_lint
        common.ROOT = original_common


def diff_paths(staged: bool, base: str | None) -> list[str] | None:
    """Rutas del indice o del commit, sin filtrar por la copia local."""
    if staged:
        return git_files("diff", "--cached", "--name-only", "--diff-filter=ACMRD")
    if base:
        return git_files("diff", "--name-only", "--diff-filter=ACMRD", f"{base}...HEAD")
    return None


def overlay_scope(args: argparse.Namespace) -> tuple[Path, set[str]] | None:
    """Arbol materializado y rutas del cambio, para no leer la copia local."""
    if args.files:
        return None
    base = base_ref(args)
    paths = diff_paths(args.staged, base)
    if not paths:
        return None
    overlay = (
        portable_quality.materialize_index(ROOT)
        if args.staged
        else portable_quality.materialize_head(ROOT)
    )
    return (overlay, set(paths)) if overlay else None


def worktree_engine(by_lang: dict[str, list[str]], deep: bool = False) -> list[Violation]:
    """Reglas estructurales sobre la copia de trabajo (sin overlay)."""
    out: list[Violation] = []
    for lang in LANGS:
        if lang.name in by_lang:
            out.extend(engine_violations(lang, deep=deep))
    return out


def overlay_engine(overlay: Path, paths: set[str], deep: bool = False) -> list[Violation]:
    """Reglas estructurales sobre el arbol del indice o del commit."""
    langs = languages_of(sorted(paths))
    out: list[Violation] = []
    for lang in LANGS:
        if lang.name in langs:
            out.extend(engine_violations(lang, overlay, deep))
    return [
        violation for violation in out if violation.path in paths or violation.rule == "sin-tests"
    ]


def architecture_lines(lang: Lang) -> tuple[int, list[str]]:
    """Estado y lineas de las reglas de abstraccion del lenguaje."""
    found = abstraction_violations(lang)
    lines = [f"  {item.path}:{item.line}: {item.message} [{item.rule}]" for item in found]
    return (1 if found else 0), lines


NATIVE_REPORTS = {"pytest", "vitest", "go-test", "maven-test", "coverage"}


def _is_native_command(cmd: Command) -> bool:
    """True para build, tests y cobertura: lo unico que omite --skip."""
    return cmd.category in {"tests", "cobertura"} or cmd.report in NATIVE_REPORTS


def _should_skip(cmd: Command, fast: bool, skip_native: bool) -> bool:
    """Omite un comando por --fast o por --skip."""
    return (fast and not cmd.file_exts) or (skip_native and _is_native_command(cmd))


def report(  # noqa: PLR0913, PLR0917
    lang: Lang,
    files: list[str],
    fix: tuple[Command, ...] = (),
    fast: bool = False,
    skip_native: bool = False,
) -> tuple[int, list[str]]:
    """Corre el linter. 0 limpio, 1 problemas, 2 herramienta ausente."""
    lines = [f"== {lang.name} ({len(files)} archivo(s)) =="]
    for cmd in fix:
        run(cmd, lang, files)
    status, size_lines = size_check(lang, files)
    slop_status, slop_lines = slop_check(files)
    status = max(status, slop_status)
    lines.extend(size_lines + slop_lines)
    arch_status, arch_lines = architecture_lines(lang)
    status = max(status, arch_status)
    lines.extend(arch_lines)
    for cmd in lang.check:
        if _should_skip(cmd, fast, skip_native):
            continue
        if not should_run(cmd, lang, files):
            continue
        code, output = execute(cmd, lang, files)
        if tool_missing(code, output):
            lines.append(output)
            return 2, lines
        if code != 0:
            status = 1
            if output:
                lines.append(output)
    lines.append("  ok" if status == 0 else "  con problemas")
    return status, lines


def report_validate(  # noqa: PLR0913, PLR0917
    lang: Lang,
    files: list[str],
    fix: tuple[Command, ...] = (),
    fast: bool = False,
    skip_native: bool = False,
) -> tuple[int, list[str], list[Violation]]:
    """Corre el linter y devuelve violaciones normalizadas por archivo."""
    lines = [f"== {lang.name} ({len(files)} archivo(s)) =="]
    for cmd in fix:
        run(cmd, lang, files)
    status, size_lines = size_check(lang, files)
    slop_status, slop_lines = slop_check(files)
    status = max(status, slop_status)
    violations = gate_violations(size_lines, slop_lines)
    arch = abstraction_violations(lang)
    violations.extend(arch)
    if arch:
        status = 1
    for cmd in lang.check:
        if _should_skip(cmd, fast, skip_native):
            continue
        if not should_run(cmd, lang, files):
            continue
        code, output = execute(cmd, lang, files, True)
        if tool_missing(code, output):
            lines.append(output)
            return 2, lines, violations
        violations.extend(parse_command(cmd, output, code, lang.folder))
        if code != 0:
            status = 1
    violations = dedupe(violations)
    status = 1 if violations else status
    return status, lines, violations


def classify(files: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """Separa por lenguaje y detecta extensiones prohibidas."""
    by_lang: dict[str, list[str]] = {}
    banned: list[str] = []
    for f in files:
        lang = lang_by_folder(f)
        suffix = Path(f).suffix
        if lang and suffix in lang.banned:
            banned.append(f"  {f}: extension prohibida, usa SCSS (.scss)")
        elif lang and suffix in lang.exts:
            by_lang.setdefault(lang.name, []).append(f)
    return by_lang, banned


def parse_args() -> argparse.Namespace:
    """Lee las banderas de la linea de comandos."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", help="archivos concretos (por defecto todo)")
    parser.add_argument(
        "--fast",
        action="store_true",
        help="solo herramientas de archivo (sin tests, tipos ni arquitectura)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="salida JSON para agentes (solo modo normal)",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="reporte determinista por archivo (calidad, capas, nombres, ...)",
    )
    parser.add_argument(
        "--unsafe",
        action="store_true",
        help="con --fix: incluye arreglos que pueden cambiar comportamiento",
    )
    parser.add_argument(
        "--base",
        metavar="RAMA",
        help="solo archivos que difieren de RAMA, comparando contra el merge-base",
    )
    parser.add_argument(
        "--rev",
        metavar="COMMIT",
        help="commit a analizar con --base (default HEAD)",
    )
    parser.add_argument(
        "--changed",
        metavar="BASE",
        help="alias de --base (compatibilidad)",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--staged", action="store_true", help="solo lo que esta en stage")
    group.add_argument("--fix", action="store_true", help="aplica arreglos automaticos")
    group.add_argument(
        "--audit", action="store_true", help="busca vulnerabilidades en dependencias"
    )
    group.add_argument(
        "--security",
        action="store_true",
        help="secretos, patrones inseguros y dependencias",
    )
    group.add_argument("--mutation", action="store_true", help="mutation testing (Stryker)")
    parser.add_argument(
        "--project",
        metavar="RUTA",
        help="audita un proyecto externo detectado por manifiesto",
    )
    parser.add_argument(
        "--ignore",
        action="append",
        default=[],
        metavar="REGLA",
        help="ignora una regla concreta (repetible); queda registrado en la salida",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="ejecuta tests y build declarados por el proyecto externo",
    )
    parser.add_argument(
        "--review",
        action="store_true",
        help="activa las reglas profundas de revisión (estado y fuentes)",
    )
    parser.add_argument(
        "--hook",
        action="store_true",
        help="modo consultivo del hook: informa hallazgos y no bloquea el commit",
    )
    parser.add_argument(
        "--skip",
        nargs="?",
        const="",
        metavar="MOTIVO",
        help="permite el proximo commit mostrando los hallazgos (un solo uso)",
    )
    return parser.parse_args()


def dirty_count() -> int:
    """Cuantos archivos tienen cambios sin commitear."""
    proc = subprocess.run(
        ["git", "status", "--porcelain"],  # noqa: S607 - git esta en el PATH
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return len([line for line in proc.stdout.splitlines() if line.strip()])


def emit_json(
    status: int,
    banned: list[str],
    records: list[dict[str, object]],
    hook: bool = False,
) -> int:
    """Imprime el resumen estructurado y devuelve el estado."""
    payload: dict[str, object] = {
        "ok": status == 0,
        "status": status,
        "banned": banned,
        "languages": records,
    }
    if hook:
        payload["technical_verdict"] = _verdict_name(status)
        payload["technical_exit_code"] = status
        payload["hook_decision"] = "permitir"
        payload["hook_mode"] = "consultivo"
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return status


def finish(status: int, advisory: bool = False) -> int:
    """Mensaje final en texto segun el estado y el modo del hook."""
    if status == 2:
        print("\nFalta una herramienta. Instalala y reintenta (ver README).")
        return 2
    if status == 1:
        if advisory:
            print("\n[HALLAZGOS] Hay problemas de lint; el commit sigue en modo consultivo.")
            return 1
        print("\n[BLOQUEADO] Hay problemas de lint.")
        print("  - Arreglo automatico: python tools/lint.py --fix")
        print('  - Para continuar sin arreglar (commit): python tools/lint.py --skip "motivo"')
        print("  - En --validate, para ignorar una regla: --ignore <regla>")
        return 1
    print("\nTodo limpio.")
    return 0


def run_languages(
    args: argparse.Namespace,
    by_lang: dict[str, list[str]],
    banned: list[str],
    validate: bool,
) -> tuple[int, list[dict[str, object]], list[Violation]]:
    """Corre cada lenguaje y acumula su estado y sus violaciones."""
    status = 1 if banned else 0
    violations = banned_violations(banned) if validate else []
    fixers = args.fix or args.unsafe
    records: list[dict[str, object]] = []
    for lang in LANGS:
        if lang.name not in by_lang:
            continue
        commands = lang.fix_unsafe if args.unsafe else lang.fix
        if validate:
            lang_status, lines, found = report_validate(
                lang,
                by_lang[lang.name],
                commands if fixers else (),
                args.fast,
                getattr(args, "skip_native", False),
            )
        else:
            lang_status, lines = report(
                lang,
                by_lang[lang.name],
                commands if fixers else (),
                args.fast,
                getattr(args, "skip_native", False),
            )
            found = []
        status = max(status, lang_status)
        violations.extend(found)
        records.append(
            {
                "name": lang.name,
                "files": len(by_lang[lang.name]),
                "status": lang_status,
                "output": lines,
            }
        )
        if not args.json and not validate:
            print("\n".join(lines))
    return status, records, violations


def _ignore_specs(specs: list[str] | None) -> tuple[set[str], list[tuple[str, str]]]:
    """Reglas ignoradas y el motivo declarado con ``regla:motivo``."""
    rules: set[str] = set()
    reasons: list[tuple[str, str]] = []
    for spec in specs or []:
        rule, _, reason = spec.partition(":")
        rule = rule.strip()
        if not rule:
            continue
        rules.add(rule)
        if reason.strip():
            reasons.append((rule, reason.strip()))
    return rules, reasons


def finish_validate(  # noqa: C901 - tres veredictos y sus excepciones
    args: argparse.Namespace, status: int, violations: list[Violation]
) -> int:
    """Cierra el modo --validate con un veredicto unico en texto o JSON."""
    violations = dedupe(violations)
    base = base_ref(args)
    lines = portable_quality._diff_lines(ROOT, staged=bool(args.staged), base=base)
    if lines:
        violations = portable_quality._downgrade_preexisting(violations, lines)
    ignored_rules, reasons = _ignore_specs(args.ignore)
    ignored = [violation for violation in violations if violation.rule in ignored_rules]
    if ignored:
        violations = [violation for violation in violations if violation.rule not in ignored_rules]
    if any(violation.rule in {"cargo", "herramienta"} for violation in violations):
        status = 2
    elif any(action_of(violation) == "bloqueante" for violation in violations):
        status = 1
    elif status != 2:
        status = 0
    report = Report(
        violations=violations,
        status=status,
        ignored_rules=tuple(sorted(ignored_rules)),
        ignored_violations=tuple(ignored),
        ignore_reasons=tuple(reasons),
        unverified=("hay comprobaciones que no se pudieron ejecutar",) if status == 2 else (),
    )
    if args.json:
        print(render_json(report))
        return report.exit_code
    print("\n== validacion ==")
    print(render_report(report))
    print(render_text(violations))
    _print_ignored(ignored, ignored_rules, dict(reasons))
    if violations:
        counts: dict[str, int] = {}
        for violation in violations:
            counts[violation.rule] = counts.get(violation.rule, 0) + 1
        summary = ", ".join(
            f"{rule}({count})" for rule, count in sorted(counts.items(), key=lambda item: -item[1])
        )
        if args.hook:
            print(f"\n[HALLAZGOS] {len(violations)} hallazgo(s): {summary}")
            print("  El commit sigue; revisa el veredicto tecnico antes de continuar.")
        else:
            print(f"\n[BLOQUEADO] {len(violations)} hallazgo(s): {summary}")
            hint = '  - Para continuar: --ignore <regla>[:motivo] o --skip "motivo" en el commit'
            print(hint)
    return report.exit_code


def _print_ignored(ignored: list[Violation], rules: set[str], reasons: dict[str, str]) -> None:
    """Detalle de las reglas ignoradas, con el motivo declarado."""
    if not ignored:
        return
    detail = ", ".join(
        f"{rule} ({reasons[rule]})" if rule in reasons else rule for rule in sorted(rules)
    )
    print(f"\nIgnoradas por --ignore: {len(ignored)} hallazgo(s) de {detail}")


def merge_status(
    status: int, repo_status: int, records: list[dict[str, object]], validate: bool
) -> int:
    """Estado final: un hallazgo real gana sobre una herramienta ausente."""
    findings = any(record["status"] == 1 for record in records)
    merged = max(status, repo_status)
    return 1 if not validate and merged == 2 and findings else merged


def report_banned(validate: bool, banned: list[str]) -> None:
    """Muestra las extensiones prohibidas cuando no es modo reporte."""
    if banned and not validate:
        print("\n== estructura ==")
        print("\n".join(banned))


def report_fixes(args: argparse.Namespace, before: int) -> None:
    """Avisa cuantos archivos cambiaron los arreglos automaticos."""
    if (args.fix or args.unsafe) and not args.json:
        print(f"\nArreglos automaticos: {dirty_count() - before} archivo(s) modificado(s).")


def finish_repo_validate(
    args: argparse.Namespace, status: int, violations: list[Violation], scope: set[str] | None
) -> int:
    """Cierra --validate del monorepo, limitado al alcance del cambio."""
    violations = dedupe(violations)
    if scope is not None:
        violations = [
            violation
            for violation in violations
            if violation.path in scope or violation.rule == "sin-tests"
        ]
    return finish_validate(args, status, violations)


def engine_report(
    args: argparse.Namespace, engine: list[Violation], files: int
) -> tuple[int, dict[str, object] | None, list[Violation]]:
    """Arma el registro del motor estructural ya ejecutado."""
    if not engine:
        return 0, None, []
    lines = [f"  {item.path}:{item.line}: {item.message} [{item.rule}]" for item in engine]
    if not args.json and not args.validate:
        print("\n".join(lines))
    record: dict[str, object] = {
        "name": "estructural",
        "files": files,
        "status": 1,
        "output": lines,
    }
    return 1, record, engine


def _missing_gate() -> int | None:
    """Frena si una carpeta se quedo sin tests, leyendo el arbol activo."""
    missing = missing_tests()
    if not missing:
        return None
    print("[X] tests obligatorios ausentes:")
    print("\n".join(missing))
    return 1


def lint_all(  # noqa: C901, PLR0912 - dos modos de arbol
    args: argparse.Namespace,
    by_lang: dict[str, list[str]],
    banned: list[str],
    files: list[str],
) -> int:
    """Corre los linters de cada lenguaje y resume el resultado."""
    before = dirty_count() if (args.fix or args.unsafe) else 0
    validate = args.validate
    report_banned(validate, banned)

    overlay = overlay_scope(args)
    overlay_paths = overlay[1] if overlay else set()
    if overlay is not None:
        overlay_root = overlay[0]
        try:
            with at_root(overlay_root):
                gate = _missing_gate()
                if gate is not None:
                    return gate
                status, records, violations = run_languages(args, by_lang, banned, validate)
                engine_found = overlay_engine(overlay_root, overlay_paths, args.review)
        finally:
            shutil.rmtree(overlay_root, ignore_errors=True)
    else:
        gate = _missing_gate()
        if gate is not None:
            return gate
        status, records, violations = run_languages(args, by_lang, banned, validate)
        engine_found = worktree_engine(by_lang, args.review)
    engine_status, engine_record, engine_found = engine_report(
        args, engine_found, len(overlay_paths) or sum(len(paths) for paths in by_lang.values())
    )
    status = max(status, engine_status)
    if engine_record is not None:
        records.append(engine_record)
        if validate:
            violations.extend(engine_found)
    repo_status, repo_lines = repo_checks(files, args.fix or args.unsafe)
    status = merge_status(status, repo_status, records, validate)
    if validate:
        violations.extend(repo_violations(repo_lines))
    records.append(
        {
            "name": "repo",
            "files": len(files),
            "status": repo_status,
            "output": repo_lines,
        }
    )
    if not args.json and not validate:
        print("\n" + "\n".join(repo_lines))
    report_fixes(args, before)
    if validate:
        scope = overlay_paths or (set(files) if base_ref(args) else None)
        return finish_repo_validate(args, status, violations, scope)
    if args.json:
        return emit_json(status, banned, records, args.hook)
    return finish(status, args.hook)


def is_inside(path: Path) -> bool:
    """True si la ruta esta dentro de este repo."""
    try:
        path.resolve().relative_to(ROOT)
        return True
    except ValueError:
        return False


def external_target(files: list[str]) -> Path | None:
    """Ruta externa unica, si el usuario apunto a otro proyecto."""
    if not files:
        return None
    first = Path(files[0])
    candidate = first.resolve() if first.is_absolute() else (ROOT / first).resolve()
    if is_inside(candidate):
        return None
    return candidate


def external_mode(args: argparse.Namespace) -> int | None:
    """Corre el modo portable si la ruta apunta fuera del repo."""
    target = external_target(args.files)
    if target is None:
        return None
    base = base_ref(args)
    if args.validate or base or args.verify:
        if target.is_dir():
            return portable_validate(
                target,
                ValidateOptions(
                    fix=args.fix or args.unsafe,
                    base=base,
                    ignore=tuple(args.ignore or ()),
                    staged=args.staged,
                    verify=args.verify,
                    deep=args.review,
                    hook=args.hook,
                    skip_reason=getattr(args, "skip_reason", None),
                    rev=args.rev,
                ),
                args.json,
            )
        print("[X] --validate/--base externo necesita una carpeta de proyecto")
        return 2
    if len(args.files) == 1 and target.is_dir():
        return portable(target, args.fix or args.unsafe)
    print("[X] ruta fuera del repo: usa --project <carpeta>")
    return 2


def staged_lines() -> int:
    """Lineas cambiadas en el indice (suma de altas y bajas)."""
    try:
        out = subprocess.run(
            ["git", "diff", "--cached", "--numstat"],  # noqa: S607 - git en el PATH
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        FileNotFoundError,
    ):
        return 0
    total = 0
    for line in out.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            total += int(parts[0]) + int(parts[1])
    return total


def special_mode(args: argparse.Namespace, by_lang: dict[str, list[str]]) -> int | None:
    """Modos globales que no dependen del lote de archivos."""
    if not (args.audit or args.security or args.mutation):
        return None
    langs = sorted(by_lang) or [lang.name for lang in LANGS]
    if args.audit:
        return audit(langs)
    if args.security:
        return security(langs)
    return mutation(langs)


def tools_checks(files: list[str], fix: bool) -> list[tuple[str, list[str]]]:
    """Ruff sobre el propio runner y sus tests."""
    if not any(f.startswith("tools/") and f.endswith(".py") for f in files):
        return []
    base = ["--config", "python-teacher/pyproject.toml", "--exclude", "tools/fixtures"]
    check = ["ruff", "check", "tools", *base]
    fmt = ["ruff", "format", "tools", *base]
    if fix:
        check.append("--fix")
    else:
        fmt.append("--check")
    mypy = [
        "mypy",
        "tools",
        "--config-file",
        "python-teacher/pyproject.toml",
        "--exclude",
        "tools/fixtures",
    ]
    return [
        ("tools (ruff)", check),
        ("tools (format)", fmt),
        ("tools (mypy)", mypy),
    ]


def workflow_checks(files: list[str]) -> list[tuple[str, list[str]]]:
    """Actionlint sobre los workflows."""
    workflows = [
        f for f in files if f.startswith(".github/workflows/") and f.endswith((".yml", ".yaml"))
    ]
    if not workflows:
        return []
    return [("workflows (actionlint)", ["actionlint", *workflows])]


def repo_checks(files: list[str], fix: bool = False) -> tuple[int, list[str]]:
    """Docs, nombres, tools, workflows y politica del repo."""
    lines = ["== repo =="]
    status = 0
    md = [f for f in files if f.endswith(".md")]

    checks: list[tuple[str, list[str]]] = []
    if any(f.startswith("tools/") and f.endswith(".py") for f in files):
        checks.append(("autochequeo (test_lint)", ["python", "tools/test_lint.py"]))
    checks.extend(tools_checks(files, fix))
    checks.extend(workflow_checks(files))
    if md:
        markdown = ["markdownlint", *md, "--config", ".markdownlint.json"]
        checks.append(("docs (markdownlint)", markdown + (["--fix"] if fix else [])))
        checks.append(("docs (enlaces)", ["python", "tools/check_links.py", *md]))
    policy_exts = (".ts", ".tsx", ".js", ".jsx", ".py", ".go", ".java", ".rs")
    policy = [
        f for f in files if Path(f).suffix in policy_exts and not f.startswith("tools/fixtures/")
    ]
    if policy:
        checks.append(
            (
                "politica (semgrep)",
                [
                    "semgrep",
                    "--config",
                    ".semgrep/rules.yml",
                    "--error",
                    "--quiet",
                    *policy,
                ],
            )
        )
    checks.append(("nombres (ls-lint)", ["ls-lint"]))

    for label, argv in checks:
        code, output = root_command(argv)
        if code is None:
            lines.append(output)
            return 2, lines
        if code != 0:
            status = 1
            lines.append(f"  [X] {label}")
            if output:
                lines.append(output)
        else:
            lines.append(f"  ok: {label}")
    return status, lines


# Un cambio de configuracion debe disparar el gate completo del proyecto.
CONFIG_LANGS = {
    "python-teacher/pyproject.toml": "python",
    "python-teacher/requirements.txt": "python",
    "python-teacher/requirements.lock": "python",
    "typescript-teacher/package.json": "typescript",
    "typescript-teacher/tsconfig.json": "typescript",
    "typescript-teacher/eslint.config.js": "typescript",
    "typescript-teacher/vitest.config.ts": "typescript",
    "typescript-teacher/.jscpd.json": "typescript",
    "typescript-teacher/.prettierrc.json": "typescript",
    "typescript-teacher/stryker.conf.json": "typescript",
    "React-teacher/package.json": "react",
    "React-teacher/tsconfig.json": "react",
    "React-teacher/eslint.config.js": "react",
    "React-teacher/stylelint.config.js": "react",
    "React-teacher/knip.json": "react",
    "React-teacher/vitest.config.ts": "react",
    "React-teacher/.jscpd.json": "react",
    "React-teacher/stryker.conf.json": "react",
    "React-teacher/playwright.config.ts": "react",
    "typescript-teacher/package-lock.json": "typescript",
    "typescript-teacher/.dependency-cruiser.js": "typescript",
    "React-teacher/package-lock.json": "react",
    "React-teacher/.dependency-cruiser.js": "react",
    "React-teacher/.prettierrc.json": "react",
    "go-teacher/.golangci.yml": "go",
    "go-teacher/go.mod": "go",
    "Java-teacher/pom.xml": "java",
    "Java-teacher/config/checkstyle/checkstyle.xml": "java",
    "Java-teacher/config/pmd/ruleset.xml": "java",
    "Rust-teacher/Cargo.toml": "rust",
    "Rust-teacher/Cargo.lock": "rust",
    "Rust-teacher/clippy.toml": "rust",
    "Rust-teacher/rust-toolchain.toml": "rust",
    "Rust-teacher/rustfmt.toml": "rust",
    # Afectan a todo el repo o al propio gate: corren las cinco carpetas.
    ".semgrep/rules.yml": "*",
    ".markdownlint.json": "*",
    ".ls-lint.yml": "*",
    ".github/workflows/ci.yml": "*",
    ".github/workflows/mutation.yml": "*",
    "tools/lint.py": "*",
    "tools/check_links.py": "*",
    "tools/check_adr.py": "*",
    "tools/coverage_gate.py": "*",
    "tools/rust/clippy.toml": "*",
    "tools/java/checkstyle.xml": "*",
    "tools/java/pmd.xml": "*",
    "tools/quality.ps1": "*",
}


def staged_guard(files: list[str]) -> int | None:
    """Avisa del tamano y rechaza staging parcial o git roto."""
    changed = staged_lines()
    if changed > 400:
        print(f"[aviso] commit grande: {changed} lineas cambiadas. Considera partirlo.")
    unstaged = git_files("diff", "--name-only")
    if unstaged is None:
        print("[X] git no respondio al comparar el indice con el arbol.")
        return 2
    mixed = sorted(set(files) & set(unstaged))
    if not mixed:
        return None
    print("[X] archivos staged con cambios sin stagear:")
    for name in mixed:
        print(f"    {name}")
    print("    Se analiza el indice, no la copia local; el commit puede seguir.")
    return None


def add_config_langs(files: list[str], by_lang: dict[str, list[str]]) -> bool:
    """Un cambio de configuracion dispara el gate completo de su lenguaje.

    Devuelve True si hubo configuracion en el lote, aunque ya hubiera archivos
    de ese lenguaje: un config staged con codigo no debe saltarse el gate.
    """
    changed = [
        path
        for path in files
        if path in CONFIG_LANGS or (path.startswith("tools/lintlib/") and path.endswith(".py"))
    ]
    if not changed:
        return False
    everything = candidates(False) or []
    for path in changed:
        language = CONFIG_LANGS.get(path, "*")
        names = [lang.name for lang in LANGS] if language == "*" else [language]
        for name in names:
            lang = next(lg for lg in LANGS if lg.name == name)
            project = [
                f
                for f in everything
                if f.startswith(lang.folder + "/") and Path(f).suffix in lang.exts
            ]
            by_lang[name] = project or by_lang.get(name, [path])
    return True


def missing_tests() -> list[str]:
    """Cada lenguaje del repo debe conservar al menos un test versionado."""
    found = git_files("ls-files", "--cached")
    if found is None:
        found = [path.relative_to(ROOT).as_posix() for path in walk_files(ROOT)]
    missing = []
    for lang in LANGS:
        if not lang.test_glob:
            continue
        if not any(Path(path).match(lang.test_glob) for path in found):
            missing.append(f"  {lang.folder}: no encontre {lang.test_glob}")
    return missing


def empty_result(args: argparse.Namespace) -> int:
    """Sin lenguajes ni docs: explica el caso y devuelve el estado."""
    if args.json:
        if args.validate:
            print(render_json(Report([], 0, checks=(Check("lenguajes", "ok", "sin archivos"),))))
            return 0
        print(
            json.dumps(
                {"ok": True, "status": 0, "banned": [], "languages": []},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    print("Nada que revisar.")
    if args.files:
        print("Si es un proyecto externo, usa: --project <ruta>")
        return 2
    return 0


def expand_deleted(deleted: list[str], by_lang: dict[str, list[str]]) -> None:
    """Un borrado de codigo dispara el gate completo de su lenguaje."""
    names = languages_of(deleted)
    if not names:
        return
    everything = candidates(False) or []
    for name in names:
        lang = next(lg for lg in LANGS if lg.name == name)
        by_lang[name] = [
            f for f in everything if f.startswith(lang.folder + "/") and Path(f).suffix in lang.exts
        ]


def expand_config(
    files: list[str],
    deleted: list[str],
    by_lang: dict[str, list[str]],
    fixing: bool,
) -> list[str]:
    """Expande el alcance cuando cambia una configuracion."""
    if add_config_langs([*files, *deleted], by_lang) and not fixing:
        # El gate completo tambien cubre semgrep, docs y nombres del repo.
        # Con --fix no se expande: evita reformatear docs y JSON ajenos al cambio.
        return sorted(set(files) | set(candidates(False) or []))
    return files


def base_ref(args: argparse.Namespace) -> str | None:
    """Rama base del diff, aceptando --base o su alias --changed."""
    value = args.base or args.changed
    return value if isinstance(value, str) else None


def overlay_languages(
    raw: list[str], by_lang: dict[str, list[str]], banned: list[str]
) -> list[str]:
    """Suma los lenguajes de rutas que solo existen en el arbol evaluado."""
    if not raw:
        return banned
    overlay_langs, overlay_banned = classify(raw)
    for name, paths in overlay_langs.items():
        by_lang[name] = sorted(set(by_lang.get(name, [])) | set(paths))
    return sorted(set(banned) | set(overlay_banned))


def repo_mode(args: argparse.Namespace) -> int:
    """Modo repo: las seis carpetas de este proyecto."""
    base = base_ref(args)
    files = expand(args.files) if args.files else candidates(args.staged)
    if base and not args.files:
        files = changed_files(base)
    raw = diff_paths(args.staged, base if not args.files else None) or []
    deleted = staged_deleted() if args.staged else []
    if files is None or deleted is None:
        print("[X] git no respondio: no pude listar los archivos a revisar.")
        return 2
    guard = staged_guard(files) if args.staged else None
    if guard is not None:
        return guard
    by_lang, banned = classify(files)
    # El overlay tiene el indice o el commit: los archivos borrados en la copia
    # local tambien se ejecutan alli.
    banned = overlay_languages(raw, by_lang, banned)
    expand_deleted(deleted, by_lang)
    files = expand_config(files, deleted, by_lang, args.fix or args.unsafe or args.validate)
    mode = special_mode(args, by_lang)
    if mode is not None:
        return mode
    has_docs = any(f.endswith(".md") for f in files)
    if not by_lang and not banned and not has_docs and not deleted and not raw:
        return empty_result(args)
    return lint_all(args, by_lang, banned, files)


def validate(args: argparse.Namespace) -> str | None:
    """Errores de combinacion de banderas, o None si todo esta bien."""
    base = base_ref(args)
    checks = (
        (
            args.unsafe and not args.fix,
            "--unsafe solo tiene sentido junto a --fix",
        ),
        (
            bool(args.base and args.changed),
            "--base y --changed son alias; usa solo uno",
        ),
        (
            base is not None and args.staged,
            "--base no se combina con --staged",
        ),
        (
            args.rev is not None and (not args.project or base is None),
            "--rev requiere --project y --base",
        ),
        (
            base is not None and (args.audit or args.security or args.mutation),
            "--base solo aplica al lint normal, no a --audit/--security/--mutation",
        ),
        (
            base is not None and args.skip is not None,
            "--base no se combina con --skip",
        ),
        (
            args.project and (args.audit or args.security),
            "--project no se combina con --audit ni --security",
        ),
        (
            args.hook and not args.staged,
            "--hook requiere --staged",
        ),
        (
            args.hook and (args.fix or args.unsafe),
            "--hook no arregla archivos: usa --staged --fix sin --hook",
        ),
        (
            args.hook and args.skip is not None,
            "--skip se escribe antes del commit y no se combina con --hook",
        ),
        (
            args.fast
            and (
                args.audit
                or args.security
                or args.mutation
                or args.project
                or args.skip is not None
            ),
            "--fast solo aplica al modo normal (sin --audit, --security, --project ni --skip)",
        ),
        (
            args.json
            and (
                args.audit
                or args.security
                or args.mutation
                or (args.project and not (args.validate or base or args.verify or args.hook))
                or args.skip is not None
            ),
            "--json solo aplica al modo normal (sin --audit, --security, --project ni --skip)",
        ),
        (
            args.validate
            and (args.audit or args.security or args.mutation or args.skip is not None),
            "--validate solo aplica al modo normal (sin --audit, --security, --mutation ni --skip)",
        ),
    )
    for active, message in checks:
        if active:
            return message
    return None


def run_mode(args: argparse.Namespace) -> int:
    """Ejecuta el modo normal, externo o de proyecto."""
    base = base_ref(args)
    if args.project:
        if args.validate or base or args.verify or args.staged or args.hook:
            return portable_validate(
                Path(args.project),
                ValidateOptions(
                    fix=args.fix or args.unsafe,
                    base=base,
                    ignore=tuple(args.ignore or ()),
                    staged=args.staged,
                    verify=args.verify,
                    deep=args.review,
                    hook=args.hook,
                    skip_reason=getattr(args, "skip_reason", None),
                    rev=args.rev,
                ),
                args.json,
            )
        return portable(Path(args.project), args.fix or args.unsafe)
    external = external_mode(args)
    if external is not None:
        return external
    return repo_mode(args)


def _consume_hook_skip(args: argparse.Namespace) -> str | None:
    """Consume el permiso solo en el hook; una validacion manual no lo gasta."""
    project = Path(args.project) if args.project else None
    skip_reason = consume_skip(project) if args.staged and args.hook else None
    if skip_reason:
        # El analisis estatico sigue; solo se omite build, tests y cobertura.
        args.verify = False
        args.skip_native = True
    args.skip_reason = skip_reason
    return skip_reason


def main() -> int:
    """Punto de entrada: decide el modo y delega."""
    args = parse_args()
    error = validate(args)
    if error:
        print(f"[X] {error}")
        return 2
    project = Path(args.project) if args.project else None
    if args.skip is not None:
        return write_skip(args.skip, project)
    skip_reason = _consume_hook_skip(args)
    status = run_mode(args)
    if skip_reason:
        if not args.json:
            print_skip_banner(skip_reason, args, status)
        return 0
    if args.hook:
        if not args.json:
            print_hook_banner(status)
        return 0
    return status


if __name__ == "__main__":
    raise SystemExit(main())
