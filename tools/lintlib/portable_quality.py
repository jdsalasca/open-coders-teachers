"""Validacion determinista de proyectos externos (--project --validate)."""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, replace
from pathlib import Path

from lintlib import (
    abstractions,
    architecture,
    java_quality,
    quality,
    test_quality,
    ts_quality,
)
from lintlib.common import (
    NODE_EXTS,
    ROOT,
    TOOLS,
    Command,
    changed_files,
    exec_external,
    git_files,
    relative,
)
from lintlib.portable import (
    Project,
    discover,
    is_rust_workspace,
    portable_size,
    project_warnings,
)

RUST_LINTS = (
    "-D",
    "warnings",
    "-D",
    "missing_docs",
    "-D",
    "clippy::many_single_char_names",
    "-D",
    "clippy::too_many_lines",
    "-D",
    "clippy::cognitive_complexity",
    "-D",
    "clippy::too_many_arguments",
    "-D",
    "clippy::module_name_repetitions",
    "-D",
    "clippy::similar_names",
    "-D",
    "clippy::needless_pass_by_value",
    "-D",
    "clippy::redundant_clone",
    "-D",
    "clippy::unnecessary_wraps",
    "-D",
    "clippy::wildcard_imports",
    "-D",
    "clippy::unused_self",
    "-D",
    "clippy::manual_let_else",
    "-D",
    "clippy::items_after_statements",
    "-D",
    "clippy::struct_excessive_bools",
    "-D",
    "clippy::type_complexity",
    "-D",
    "clippy::needless_range_loop",
    "-D",
    "clippy::redundant_closure_for_method_calls",
    "-D",
    "clippy::trivially_copy_pass_by_ref",
    "-D",
    "clippy::return_self_not_must_use",
    "-D",
    "clippy::must_use_candidate",
    "-D",
    "clippy::missing_errors_doc",
    "-D",
    "clippy::missing_panics_doc",
    "-D",
    "clippy::doc_markdown",
    "-D",
    "clippy::unwrap_used",
    "-D",
    "clippy::expect_used",
    "-D",
    "clippy::panic",
    "-D",
    "clippy::todo",
    "-D",
    "clippy::unimplemented",
    "-D",
    "clippy::dbg_macro",
)

SIZE_RE = re.compile(r"^\s*(.+?):1 archivo de (\d+) lineas \(maximo (\d+)\)")

RUST_ENV = {"CLIPPY_CONF_DIR": str(TOOLS / "rust")}


@dataclass(frozen=True)
class MavenCheck:
    """Plugin de Maven que deja un XML de violaciones."""

    goal: str
    settings: tuple[str, ...]
    artifact: str
    report: str


CHECKSTYLE = MavenCheck(
    goal="org.apache.maven.plugins:maven-checkstyle-plugin:3.6.0:check",
    settings=(
        f"-Dcheckstyle.config.location={TOOLS / 'java' / 'checkstyle.xml'}",
        "-Dcheckstyle.failOnViolation=false",
        "-Dcheckstyle.consoleOutput=false",
    ),
    artifact="target/checkstyle-result.xml",
    report="checkstyle-xml",
)

PMD = MavenCheck(
    goal="org.apache.maven.plugins:maven-pmd-plugin:3.28.0:pmd",
    settings=(
        f"-Dpmd.rulesets={TOOLS / 'java' / 'pmd.xml'}",
        "-Dpmd.failOnViolation=false",
        "-Dpmd.printFailingErrors=false",
    ),
    artifact="target/pmd.xml",
    report="pmd-xml",
)

CONFIG_NAMES = {
    "package.json",
    "package-lock.json",
    "Cargo.toml",
    "Cargo.lock",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "pyproject.toml",
    "requirements.txt",
    "requirements.lock",
    "go.mod",
    "go.sum",
    "tsconfig.json",
    "project.godot",
    "eslint.config.js",
    ".golangci.yml",
    "ruff.toml",
}


def project_prefix(project: Project, root: Path) -> str:
    """Prefijo del proyecto relativo a la raiz externa."""
    prefix = project.folder.relative_to(root).as_posix()
    return "" if prefix == "." else prefix


def prefixed(violations: list[quality.Violation], prefix: str) -> list[quality.Violation]:
    """Prefija las rutas de un proyecto con su carpeta externa."""
    if not prefix:
        return violations
    return [replace(violation, path=f"{prefix}/{violation.path}") for violation in violations]


def external_path(violation: quality.Violation, root: Path) -> quality.Violation:
    """Convierte rutas absolutas en relativas a la raiz externa."""
    raw = violation.path.replace("\\", "/")
    path = Path(raw)
    if path.is_absolute():
        with contextlib.suppress(ValueError):
            raw = path.resolve().relative_to(root.resolve()).as_posix()
    return replace(violation, path=raw)


def parse_result(
    cmd: Command,
    result: tuple[int | None, str],
    project: Project,
    root: Path,
) -> list[quality.Violation]:
    """Parsea la salida de una herramienta externa."""
    code, output = result
    folder = project_prefix(project, root)
    found = quality.parse_command(cmd, output, code, folder)
    return [external_path(violation, root) for violation in found]


def fallback(
    cmd: Command, result: tuple[int | None, str], project: Project, root: Path
) -> quality.Violation:
    """Violacion de proyecto cuando la herramienta falla sin archivo."""
    _, output = result
    message = next(
        (line.strip() for line in output.splitlines() if line.strip()),
        "fallo sin salida",
    )
    return quality.Violation(
        project_prefix(project, root) or ".",
        1,
        1,
        "calidad",
        cmd.argv[0],
        message[:300],
        "portable",
        False,
    )


def with_fallback(
    cmd: Command,
    result: tuple[int | None, str],
    project: Project,
    root: Path,
) -> list[quality.Violation]:
    """Anade el fallback solo si no hubo violaciones parseables."""
    found = parse_result(cmd, result, project, root)
    code, _ = result
    if (code is None or code != 0) and not found:
        found.append(fallback(cmd, result, project, root))
    return found


def _result(
    cmd: Command,
    result: tuple[int | None, str],
    project: Project,
    root: Path,
) -> tuple[int, list[quality.Violation]]:
    """Traduce el resultado de una herramienta a estado y violaciones."""
    code, _ = result
    status = 2 if code is None else (0 if code == 0 else 1)
    return status, with_fallback(cmd, result, project, root)


def run_json_result(
    cmd: Command, argv: list[str], project: Project, root: Path
) -> tuple[int, list[quality.Violation]]:
    """Ejecuta una herramienta con salida JSON y normaliza el resultado."""
    result = exec_external(argv, project.folder, json_stdout=True)
    return _result(cmd, result, project, root)


def run_text_result(
    cmd: Command, argv: list[str], project: Project, root: Path
) -> tuple[int, list[quality.Violation]]:
    """Ejecuta una herramienta de texto y normaliza el resultado."""
    result = exec_external(argv, project.folder)
    return _result(cmd, result, project, root)


def size_violations(project: Project, root: Path) -> list[quality.Violation]:
    """Convierte el tamano de archivo en violaciones de SRP."""
    status, lines = portable_size(project)
    if status == 0:
        return []
    prefix = project_prefix(project, root)
    out: list[quality.Violation] = []
    for line in lines:
        match = SIZE_RE.match(line)
        if not match:
            continue
        path = match.group(1) if not prefix else f"{prefix}/{match.group(1)}"
        message = f"archivo de {match.group(2)} lineas (maximo {match.group(3)})"
        out.append(
            quality.Violation(path, 1, 1, "srp", "max-file-lines", message, "portable", False)
        )
    return out


def rust_clippy(project: Project, fix: bool) -> list[str]:
    """Comando clippy estricto para el proyecto Rust."""
    argv = ["cargo", "clippy"]
    if is_rust_workspace(project.folder):
        argv.append("--workspace")
    argv.append("--all-targets")
    if fix:
        argv.extend(["--fix", "--allow-dirty"])
    else:
        argv.append("--message-format=json")
    return [*argv, "--", *RUST_LINTS]


def rust_violations(project: Project, root: Path, fix: bool) -> tuple[int, list[quality.Violation]]:
    """Formato y clippy estricto para Rust."""
    if fix:
        exec_external(["cargo", "fmt"], project.folder)
        exec_external(rust_clippy(project, True), project.folder, env=RUST_ENV)
    fmt = run_text_result(
        Command(["cargo"], report="cargo-fmt", category="formato"),
        ["cargo", "fmt", "--check"],
        project,
        root,
    )
    result = exec_external(
        rust_clippy(project, False), project.folder, json_stdout=True, env=RUST_ENV
    )
    clippy = _result(Command(["cargo"], report="clippy-json"), result, project, root)
    extra = [
        *architecture.analyze(project.folder, "rust"),
        *test_quality.analyze(project.folder, "rust"),
        *abstractions.analyze(project.folder, "rust"),
    ]
    status = max(fmt[0], clippy[0], 1 if extra else 0)
    return status, [
        *fmt[1],
        *clippy[1],
        *prefixed(extra, project_prefix(project, root)),
    ]


def node_violations(project: Project, root: Path, fix: bool) -> tuple[int, list[quality.Violation]]:
    """ESLint, Stylelint y dependency-cruiser con el baseline portable."""
    status = 0
    out: list[quality.Violation] = []
    code = [f for f in project.files if Path(f).suffix in NODE_EXTS]
    styles = [f for f in project.files if Path(f).suffix == ".scss"]
    config = TOOLS / "node"
    if code:
        base = [
            "eslint",
            "--no-config-lookup",
            "--config",
            str(config / "eslint.config.js"),
        ]
        if fix:
            exec_external([*base, "--fix", *relative(code, project.folder)], project.folder)
        result = run_json_result(
            Command(["eslint"], report="eslint-json"),
            [*base, "--format=json", *relative(code, project.folder)],
            project,
            root,
        )
        status = max(status, result[0])
        out.extend(result[1])
    if styles:
        base = ["stylelint", "--config", str(config / "stylelint.config.js")]
        if fix:
            exec_external([*base, "--fix", *relative(styles, project.folder)], project.folder)
        result = run_json_result(
            Command(["stylelint"], report="stylelint-json"),
            [*base, "--formatter=json", *relative(styles, project.folder)],
            project,
            root,
        )
        status = max(status, result[0])
        out.extend(result[1])
    if (project.folder / "src").is_dir():
        result = run_json_result(
            Command(["depcruise"], report="depcruise-json", category="capas"),
            [
                "depcruise",
                "src",
                "--config",
                str(config / "depcruise.cjs"),
                "--output-type",
                "json",
            ],
            project,
            root,
        )
        status = max(status, result[0])
        out.extend(result[1])
    extra = [
        *architecture.analyze(project.folder, "typescript"),
        *test_quality.analyze(project.folder, "typescript"),
        *ts_quality.analyze(project.folder),
        *abstractions.analyze(project.folder, "typescript"),
    ]
    status = max(status, 1 if extra else 0)
    out.extend(prefixed(extra, project_prefix(project, root)))
    return status, out


def go_violations(project: Project, root: Path, fix: bool) -> tuple[int, list[quality.Violation]]:
    """golangci-lint con el baseline portable."""
    base = ["golangci-lint", "run", "--config", str(TOOLS / "go" / ".golangci.yml")]
    if fix:
        exec_external([*base, "--fix"], project.folder)
    status, out = run_json_result(
        Command(["golangci-lint"], report="golangci-json"),
        [*base, "--output.json.path", "stdout", "--output.text.path", "stderr"],
        project,
        root,
    )
    extra = [
        *architecture.analyze(project.folder, "go"),
        *test_quality.analyze(project.folder, "go"),
        *abstractions.analyze(project.folder, "go"),
    ]
    status = max(status, 1 if extra else 0)
    out.extend(prefixed(extra, project_prefix(project, root)))
    return status, out


def python_violations(
    project: Project, root: Path, fix: bool
) -> tuple[int, list[quality.Violation]]:
    """Ruff con el baseline portable."""
    files = relative([f for f in project.files if Path(f).suffix == ".py"], project.folder)
    base = ["ruff", "check", "--config", str(TOOLS / "python" / "ruff.toml")]
    if fix:
        exec_external([*base, "--fix", *files], project.folder)
    status, out = run_json_result(
        Command(["ruff"], report="ruff-json"),
        [*base, "--output-format=json", *files],
        project,
        root,
    )
    extra = [
        *architecture.analyze(project.folder, "python"),
        *test_quality.analyze(project.folder, "python"),
        *abstractions.analyze(project.folder, "python"),
    ]
    status = max(status, 1 if extra else 0)
    out.extend(prefixed(extra, project_prefix(project, root)))
    return status, out


def godot_violations(
    project: Project, root: Path, fix: bool
) -> tuple[int, list[quality.Violation]]:
    """Gdlint y gdformat para proyectos Godot."""
    if fix:
        exec_external(["gdformat", "."], project.folder)
    fmt = run_text_result(
        Command(["gdformat"], report="file-list", category="formato"),
        ["gdformat", "--check", "."],
        project,
        root,
    )
    lint = run_text_result(
        Command(["gdlint"], report="generic"),
        ["gdlint", "."],
        project,
        root,
    )
    return max(fmt[0], lint[0]), [*fmt[1], *lint[1]]


def maven_check(
    check: MavenCheck, project: Project, root: Path
) -> tuple[int, list[quality.Violation]]:
    """Ejecuta un plugin de Maven y lee su XML de violaciones."""
    artifact = project.folder / check.artifact
    artifact.unlink(missing_ok=True)
    result = exec_external(["mvn", "-q", "-B", check.goal, *check.settings], project.folder)
    code, output = result
    prefix = project_prefix(project, root)
    if code is None:
        message = output or "mvn no esta instalado"
        return 2, [
            quality.Violation(
                prefix or ".",
                1,
                1,
                "calidad",
                "herramienta",
                message,
                "portable",
                False,
            )
        ]
    if not artifact.exists():
        if code == 0:
            return 0, []
        message = next((line.strip() for line in output.splitlines() if line.strip()), "mvn fallo")
        return 1, [
            quality.Violation(
                prefix or ".",
                1,
                1,
                "calidad",
                check.report,
                message[:300],
                "portable",
                False,
            )
        ]
    text = artifact.read_text(encoding="utf-8", errors="replace")
    findings = quality.parse_xml(check.report, text)
    violations = [quality.to_violation(finding, prefix, "calidad") for finding in findings]
    return (0 if code == 0 else 1), violations


def java_violations(project: Project, root: Path, fix: bool) -> tuple[int, list[quality.Violation]]:
    """Arquitectura, DTOs, Spring, Checkstyle, PMD y Semgrep para Java."""
    del fix
    status = 0
    prefix = project_prefix(project, root)
    out = prefixed(java_quality.analyze(project.folder), prefix)
    out.extend(abstractions.analyze(project.folder, "java", prefix))
    if (project.folder / "pom.xml").is_file():
        for check in (CHECKSTYLE, PMD):
            check_status, found = maven_check(check, project, root)
            status = max(status, check_status)
            out.extend(found)
    else:
        message = (
            "Checkstyle y PMD portables requieren Maven; el analisis de arquitectura si corrio"
        )
        out.append(
            quality.Violation(prefix or ".", 1, 1, "calidad", "gradle", message, "portable", False)
        )
        status = 1
    semgrep = run_json_result(
        Command(["semgrep"], report="semgrep-json"),
        [
            "semgrep",
            "--config",
            "p/java",
            "--config",
            str(ROOT / ".semgrep" / "rules.yml"),
            "--error",
            "--quiet",
            "--json",
            ".",
        ],
        project,
        root,
    )
    status = max(status, semgrep[0])
    out.extend(semgrep[1])
    return status, out


def project_violations(
    project: Project, root: Path, fix: bool
) -> tuple[int, list[quality.Violation]]:
    """Ejecuta el validador que corresponde al tipo de proyecto."""
    if project.kind == "node":
        return node_violations(project, root, fix)
    if project.kind == "go":
        return go_violations(project, root, fix)
    if project.kind == "python":
        return python_violations(project, root, fix)
    if project.kind == "rust":
        return rust_violations(project, root, fix)
    if project.kind == "godot":
        return godot_violations(project, root, fix)
    return java_violations(project, root, fix)


def validate_project(
    project: Project, root: Path, fix: bool
) -> tuple[int, list[quality.Violation], list[str]]:
    """Valida un proyecto y devuelve estado, violaciones y avisos."""
    status, _ = portable_size(project)
    violations = size_violations(project, root) if status else []
    project_status, found = project_violations(project, root, fix)
    return (
        max(status, project_status),
        [*violations, *found],
        project_warnings(project, root),
    )


def finish(status: int) -> int:
    """Mensaje final del modo externo."""
    if status == 2:
        print("\nFalta una herramienta. Instalala y reintenta (ver README).")
        return 2
    if status == 1:
        print("\nHallazgos. Arreglo automatico: --fix")
        return 1
    print("\nTodo limpio.")
    return 0


def scoped_projects(projects: list[Project], root: Path, changed: set[str]) -> list[Project]:
    """Proyectos con solo los archivos que pertenecen al diff."""
    out: list[Project] = []
    for project in projects:
        files = [
            path for path in project.files if Path(path).relative_to(root).as_posix() in changed
        ]
        if files:
            out.append(Project(project.kind, project.folder, files))
    return out


def apply_base(
    projects: list[Project], root: Path, base: str | None
) -> tuple[list[Project], set[str] | None, int | None]:
    """Limita los proyectos al diff; devuelve tambien una salida temprana."""
    if not base:
        return projects, None, None
    found = changed_files(base, root)
    if found is None:
        print(f"[X] git no pudo comparar {root} contra {base}.")
        return projects, None, 2
    changed = set(found)
    if not changed:
        print(f"Sin cambios frente a {base}.")
        return projects, None, 0
    if any(Path(item).name in CONFIG_NAMES for item in changed):
        print(f"Cambio de configuracion frente a {base}: proyecto completo.")
        return projects, None, None
    scoped = scoped_projects(projects, root, changed)
    if not scoped:
        print(f"Sin cambios de codigo frente a {base}.")
        return projects, None, 0
    return scoped, changed, None


def collect(
    projects: list[Project], root: Path, fix: bool
) -> tuple[int, list[quality.Violation], list[str]]:
    """Valida todos los proyectos y acumula estado, hallazgos y avisos."""
    status = 0
    violations: list[quality.Violation] = []
    warnings: list[str] = []
    for project in projects:
        project_status, found, project_warnings_found = validate_project(project, root, fix)
        status = max(status, project_status)
        violations.extend(found)
        warnings.extend(project_warnings_found)
    return status, quality.dedupe(violations), warnings


def portable_validate(
    path: Path,
    fix: bool,
    as_json: bool,
    base: str | None = None,
    ignore: list[str] | None = None,
    staged: bool = False,
) -> int:
    """Audita un proyecto externo y reporta violaciones por archivo."""
    root = path.resolve()
    if not root.is_dir():
        print(f"[X] no existe la carpeta {root}")
        return 2
    projects = discover(root)
    if not projects:
        print(f"[X] {root}: no encontre un manifiesto de proyecto.")
        print("    Sin manifiesto no hay proyecto que auditar (no es 'todo limpio').")
        return 2
    projects, changed, early = apply_base(projects, root, base)
    if early is not None:
        if as_json:
            print(quality.render_json([]))
        return early
    status, violations, warnings = collect(projects, root, fix)
    if staged:
        staged_files = git_files(
            "diff", "--name-only", "--cached", "--diff-filter=ACMR", root=root
        )
        if staged_files is None:
            print(f"[X] git no pudo leer el indice de {root}.")
            return 2
        staged_set = {name for name in staged_files if (root / name).exists()}
        if not staged_set:
            print("Sin cambios en el indice.")
            return 0
        violations = [violation for violation in violations if violation.path in staged_set]
        status = 2 if status == 2 else (1 if violations else 0)
        warnings = []
    ignored_rules = {rule for rule in (ignore or []) if rule}
    ignored = [violation for violation in violations if violation.rule in ignored_rules]
    if ignored:
        violations = [violation for violation in violations if violation.rule not in ignored_rules]
    if changed is not None:
        violations = [
            violation
            for violation in violations
            if violation.path in changed or violation.rule in {"herramienta", "gradle"}
        ]
        status = 2 if status == 2 else (1 if violations else 0)
        warnings = []
    else:
        status = max(status, 1 if violations else 0)
    # Una herramienta ausente no debe tapar un hallazgo real: si hay violaciones,
    # el gate bloquea igual (y el aviso de herramienta queda en la salida).
    if status == 2 and violations:
        status = 1
    if as_json:
        print(quality.render_json(violations, sorted(ignored_rules)))
        return status
    suffix = f" (base {base})" if base else ""
    print(f"\n== validacion externa: {root.name}{suffix} ==")
    for warning in warnings:
        print(f"  aviso: {warning}")
    print(quality.render_text(violations))
    if ignored:
        print(
            f"\nIgnoradas por --ignore: {len(ignored)} hallazgo(s) de "
            f"{', '.join(sorted(ignored_rules))}"
        )
    if violations:
        counts: dict[str, int] = {}
        for violation in violations:
            counts[violation.rule] = counts.get(violation.rule, 0) + 1
        summary = ", ".join(
            f"{rule}({count})" for rule, count in sorted(counts.items(), key=lambda item: -item[1])
        )
        print(f"\n[BLOQUEADO] {len(violations)} hallazgo(s): {summary}")
        print('  - Para continuar: --ignore <regla> (repetible) o --skip "motivo" en el commit')
    return finish(status)
