"""Validacion determinista de proyectos externos (--project --validate)."""

from __future__ import annotations

import ast
import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path

from lintlib import (
    abstractions,
    architecture,
    java_quality,
    quality,
    refcheck,
    review_quality,
    test_quality,
    ts_quality,
)
from lintlib.common import (
    GO_RACE,
    NODE_EXTS,
    ROOT,
    TOOLS,
    Command,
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
    "-D",
    "clippy::indexing_slicing",
    "-D",
    "clippy::cast_possible_truncation",
    "-D",
    "clippy::cast_sign_loss",
    "-D",
    "clippy::float_cmp",
    "-D",
    "clippy::string_slice",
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


def _has_blocking(
    violations: list[quality.Violation] | tuple[quality.Violation, ...],
) -> bool:
    """Solo las reglas de accion bloqueante frenan el gate."""
    return any(quality.action_of(violation) == "bloqueante" for violation in violations)


def _tool_failed(
    violations: list[quality.Violation] | tuple[quality.Violation, ...],
) -> bool:
    """Una herramienta que no corrio deja el veredicto incompleto."""
    return any(violation.rule in {"cargo", "herramienta"} for violation in violations)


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
    ".teacher.json",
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

    def place(path: str) -> str:
        return prefix if path in {".", ""} else f"{prefix}/{path}"

    return [replace(violation, path=place(violation.path)) for violation in violations]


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
    """Anade el fallback solo si la herramienta corrio y no hubo salida parseable.

    Una herramienta ausente (``code is None``) no es un hallazgo de codigo: deja
    el proyecto en ``incompleto`` y el reporte lo dice en las comprobaciones.
    """
    found = parse_result(cmd, result, project, root)
    code, _ = result
    if code is not None and code != 0 and not found:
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
    tsc = project.folder / "node_modules" / ".bin" / "tsc"
    if (project.folder / "tsconfig.json").is_file() and tsc.is_file():
        result = run_text_result(
            Command(["tsc"], report="tsc"),
            ["./node_modules/.bin/tsc", "--noEmit", "--pretty", "false"],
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
        *routine_violations(project, root, "typescript"),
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
        *routine_violations(project, root, "go"),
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
    if _has_mypy_config(project.folder):
        result = run_text_result(
            Command(["mypy"], report="mypy"),
            ["mypy", "."],
            project,
            root,
        )
        status = max(status, result[0])
        out.extend(result[1])
    extra = [
        *architecture.analyze(project.folder, "python"),
        *test_quality.analyze(project.folder, "python"),
        *abstractions.analyze(project.folder, "python"),
        *routine_violations(project, root, "python"),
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
        return 2, []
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


def _java_build_tool(folder: Path) -> str | None:
    """Sistema de build del proyecto Java: Maven, Gradle o ninguno."""
    if (folder / "pom.xml").is_file():
        return "maven"
    if any((folder / name).is_file() for name in ("build.gradle", "build.gradle.kts")):
        return "gradle"
    return None


def java_violations(project: Project, root: Path, fix: bool) -> tuple[int, list[quality.Violation]]:
    """Arquitectura, DTOs, Spring, Semgrep y Checkstyle/PMD para Maven."""
    del fix
    status = 0
    prefix = project_prefix(project, root)
    out = prefixed(java_quality.analyze(project.folder), prefix)
    out.extend(abstractions.analyze(project.folder, "java", prefix))
    build_tool = _java_build_tool(project.folder)
    if build_tool == "maven":
        for check in (CHECKSTYLE, PMD):
            check_status, found = maven_check(check, project, root)
            status = max(status, check_status)
            out.extend(found)
    elif build_tool is None:
        status = 2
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
    project: Project, root: Path, fix: bool, deep: bool = False
) -> tuple[int, list[quality.Violation], list[str]]:
    """Valida un proyecto y devuelve estado, violaciones y avisos."""
    status, _ = portable_size(project)
    violations = size_violations(project, root) if status else []
    project_status, found = project_violations(project, root, fix)
    fmt_status, formatted = formatter_violations(project, root, fix)
    prefix = project_prefix(project, root)
    reviews = review_quality.analyze(project.folder, project.kind, deep)
    review_status = 1 if _has_blocking(reviews) else 0
    return (
        max(status, project_status, fmt_status, review_status),
        [*violations, *found, *formatted, *prefixed(reviews, prefix)],
        project_warnings(project, root),
    )


def _format_failure(prefix: str, tool: str, output: str) -> tuple[int, list[quality.Violation]]:
    """Hallazgo de formato con el detalle del formatter."""
    detail = _last_line(output)
    return 1, [
        quality.Violation(
            prefix or ".",
            1,
            1,
            "formato",
            "formato",
            f"{tool} rechazo el formato: {detail}",
            "formatter",
            True,
        )
    ]


def _format_python(project: Project, root: Path, fix: bool) -> tuple[int, list[quality.Violation]]:
    """Ruff Format sobre los archivos del proyecto."""
    files = relative([path for path in project.files if path.endswith(".py")], project.folder)
    base = ["format", "--config", str(TOOLS / "python" / "ruff.toml")]
    code, output = exec_external(
        ["ruff", *base, *([] if fix else ["--check"]), *files], project.folder
    )
    if code is None:
        return 2, []
    if code == 0:
        return 0, []
    prefix = project_prefix(project, root)
    out: list[quality.Violation] = []
    located = re.findall(r"(?m)^\s*-->\s+(.+?):(\d+):(\d+)\s*$", output)
    for raw, line, column in located:
        name = raw.strip()
        candidate = Path(name)
        if not candidate.is_absolute():
            candidate = project.folder / candidate
        try:
            name = candidate.resolve().relative_to(project.folder.resolve()).as_posix()
        except ValueError:
            name = candidate.name
        out.append(
            quality.Violation(
                f"{prefix}/{name}" if prefix else name,
                int(line),
                int(column),
                "formato",
                "formato",
                "ruff format cambiaria este archivo; corre --fix",
                "formatter",
                True,
            )
        )
    return (1, out) if out else _format_failure(prefix, "ruff format", output)


def _format_go(project: Project, root: Path, fix: bool) -> tuple[int, list[quality.Violation]]:
    """gofmt: lista de archivos que cambiarian."""
    files = relative([path for path in project.files if path.endswith(".go")], project.folder)
    code, output = exec_external(["gofmt", "-w" if fix else "-l", *files], project.folder)
    if code is None:
        return 2, []
    if fix or code != 0 or not output.strip():
        return (1 if code else 0), []
    prefix = project_prefix(project, root)
    return 1, [
        quality.Violation(
            f"{prefix}/{name}" if prefix else name,
            1,
            1,
            "formato",
            "formato",
            "gofmt cambiaria este archivo; corre --fix",
            "formatter",
            True,
        )
        for name in (line.strip() for line in output.splitlines())
        if name
    ]


def _format_node(project: Project, root: Path, fix: bool) -> tuple[int, list[quality.Violation]]:
    """Prettier local del proyecto, si esta declarado."""
    if not (project.folder / "node_modules" / ".bin" / "prettier").is_file():
        return 2, []
    code, output = _run_native(
        NativeCommand(
            "prettier",
            ("./node_modules/.bin/prettier", "--write" if fix else "--check", "."),
        ),
        project.folder,
    )
    if code is None:
        return 2, []
    if code == 0:
        return 0, []
    return _format_failure(project_prefix(project, root), "prettier", output)


def _format_java(project: Project, root: Path, fix: bool) -> tuple[int, list[quality.Violation]]:
    """Spotless de Maven solo si el pom lo declara; Gradle no exige formatter Maven."""
    build_tool = _java_build_tool(project.folder)
    if build_tool == "gradle":
        return 0, []
    if build_tool != "maven":
        return 2, []
    pom = project.folder / "pom.xml"
    if "spotless-maven-plugin" not in pom.read_text(encoding="utf-8", errors="replace"):
        return 0, []
    goal = "spotless:apply" if fix else "spotless:check"
    code, output = exec_external(["mvn", "-q", "-B", goal], project.folder)
    if code is None:
        return 2, []
    if code == 0:
        return 0, []
    return _format_failure(project_prefix(project, root), "spotless", output)


def _format_rust(project: Project, root: Path, fix: bool) -> tuple[int, list[quality.Violation]]:
    """Rustfmt via cargo fmt."""
    code, output = exec_external(["cargo", "fmt", *([] if fix else ["--check"])], project.folder)
    if code is None:
        return 2, []
    if code == 0:
        return 0, []
    return _format_failure(project_prefix(project, root), "cargo fmt", output)


FORMATTERS = {
    "python": _format_python,
    "go": _format_go,
    "node": _format_node,
    "java": _format_java,
    "rust": _format_rust,
}


def formatter_violations(
    project: Project, root: Path, fix: bool
) -> tuple[int, list[quality.Violation]]:
    """Formato canonico del proyecto; 2 si no hay formatter declarado."""
    formatter = FORMATTERS.get(project.kind)
    return formatter(project, root, fix) if formatter else (0, [])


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


# Solo dependencias y caches: un artefacto generado (target/build/dist) no se
# enlaza, para que la evaluacion no lea una compilacion local distinta al commit.
INDEX_HEAVY = ("node_modules", ".venv", "venv", "vendor", ".gradle")


def _heavy_dirs(root: Path) -> list[Path]:
    """Lista node_modules/target/etc. para enlazarlos al temporal del indice."""
    found: list[Path] = []
    for base, dirs, _files in os.walk(root):
        if ".git" in dirs:
            dirs.remove(".git")
        for heavy in INDEX_HEAVY:
            if heavy in dirs:
                found.append(Path(base) / heavy)
                dirs.remove(heavy)
    return found


def _link_heavy(root: Path, temp: Path, deps: bool = True) -> None:
    """Enlaza dependencias locales; en verificacion estricta no se enlazan."""
    if not deps:
        return
    for heavy in _heavy_dirs(root):
        target = temp / heavy.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(heavy, target_is_directory=True)


def _index_overlay(root: Path, deps: bool = True) -> Path | None:
    """Materializa el indice en un temporal con symlinks a las dependencias."""
    temp = Path(tempfile.mkdtemp(prefix="teacher-index-")).resolve()
    try:
        _link_heavy(root, temp, deps)
        result = subprocess.run(  # noqa: S603 - argumentos fijos, sin shell
            ["git", "checkout-index", "-a", "--prefix", f"{temp}/"],  # noqa: S607
            cwd=root,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        shutil.rmtree(temp, ignore_errors=True)
        return None
    if result.returncode != 0:
        shutil.rmtree(temp, ignore_errors=True)
        return None
    return temp


def _head_entries(root: Path, ref: str) -> list[tuple[str, str, str]] | None:
    """Entradas del arbol de Git, sin filtros de exportacion."""
    result = subprocess.run(  # noqa: S603 - argumentos fijos, sin shell
        ["git", "ls-tree", "-r", "-z", "--full-tree", ref],  # noqa: S607
        cwd=root,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        return None
    entries: list[tuple[str, str, str]] = []
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        meta, _, path = raw.partition(b"\t")
        mode, kind, oid = meta.decode("utf-8", "replace").split(" ")
        if kind == "blob":
            entries.append((mode, oid, path.decode("utf-8", "surrogateescape")))
    return entries


def _write_blobs(root: Path, temp: Path, entries: list[tuple[str, str, str]]) -> bool:
    """Escribe el contenido de cada blob, respetando symlinks y permisos."""
    proc = subprocess.Popen(
        ["git", "cat-file", "--batch"],  # noqa: S607 - git esta en el PATH
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    stdin = proc.stdin
    stdout = proc.stdout
    if stdin is None or stdout is None:
        proc.kill()
        return False
    try:
        for mode, oid, path in entries:
            stdin.write(f"{oid}\n".encode())
            stdin.flush()
            header = stdout.readline().split()
            if len(header) < 3:
                return False
            data = stdout.read(int(header[2]))
            stdout.read(1)
            target = temp / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if mode == "120000":
                target.symlink_to(data.decode("utf-8", "surrogateescape"))
            else:
                target.write_bytes(data)
                if mode == "100755":
                    target.chmod(0o755)
        return True
    except (OSError, ValueError):
        return False
    finally:
        stdin.close()
        proc.wait(timeout=30)


def _ref_overlay(root: Path, ref: str, deps: bool = True) -> Path | None:
    """Materializa un commit sin aplicar ``export-ignore`` ni otros filtros."""
    temp = Path(tempfile.mkdtemp(prefix="teacher-head-")).resolve()
    try:
        entries = _head_entries(root, ref)
        if entries is None or not _write_blobs(root, temp, entries):
            shutil.rmtree(temp, ignore_errors=True)
            return None
        _link_heavy(root, temp, deps)
    except (OSError, subprocess.SubprocessError):
        shutil.rmtree(temp, ignore_errors=True)
        return None
    return temp


def _java_main(path: str) -> str | None:
    """Mapea FooTest.java/FooTests.java/FooIT.java a su Foo.java de main."""
    name = Path(path).name
    for suffix in ("Test.java", "Tests.java", "IT.java"):
        if name.endswith(suffix) and "/src/test/java/" in path:
            main = name[: -len(suffix)] + ".java"
            return path.replace("/src/test/java/", "/src/main/java/").replace(name, main)
    return None


def _go_main(path: str) -> str | None:
    """Mapea foo_test.go a foo.go."""
    return path[: -len("_test.go")] + ".go" if Path(path).name.endswith("_test.go") else None


def _ts_main(path: str) -> str | None:
    """Mapea foo.test.ts/foo.spec.ts a foo.ts y __tests__/foo.ts a foo.ts."""
    if ".test." in path:
        return path.replace(".test.", ".")
    if ".spec." in path:
        return path.replace(".spec.", ".")
    if "/__tests__/" in path:
        return path.replace("/__tests__/", "/")
    return None


def _python_mains(root: Path, path: str) -> list[str]:
    """Busca el modulo foo.py de un test_foo.py borrado."""
    name = Path(path).name
    if not (name.startswith("test_") and name.endswith(".py")):
        return []
    module = name[len("test_") :]
    return [
        candidate.relative_to(root).as_posix()
        for candidate in root.rglob(module)
        if candidate.name == module and "/tests/" not in candidate.as_posix()
    ]


def dependent_sources(root: Path, deleted: list[str]) -> set[str]:
    """Archivos main que dependian de tests borrados en el diff."""
    out: set[str] = set()
    for path in deleted:
        candidates: list[str] = []
        for mapper in (_java_main, _go_main, _ts_main):
            candidate = mapper(path)
            if candidate:
                candidates.append(candidate)
        candidates.extend(_python_mains(root, path))
        out.update(candidate for candidate in candidates if (root / candidate).exists())
    return out


KEEP_ALWAYS = {
    "sin-tests",
    "import-roto",
    "formato",
    "comando-falla",
    "sin-tests-ejecutados",
}


@dataclass(frozen=True)
class Analysis:
    """Lo que se ejecuto, lo que se encontro y lo que quedo sin verificar."""

    status: int
    violations: list[quality.Violation]
    checks: list[quality.Check]
    warnings: list[str]
    unverified: list[str]


def _check(
    project: Project, root: Path, status: int, found: list[quality.Violation]
) -> quality.Check:
    """Comprobacion de un proyecto con su estado legible."""
    folder = project.folder.relative_to(root).as_posix() or "."
    name = f"{project.kind}:{folder}"
    if status == 2:
        return quality.Check(name, "incompleto", "falta una herramienta")
    if found:
        return quality.Check(name, "hallazgos", f"{len(found)} hallazgo(s)")
    return quality.Check(name, "ok", "")


def collect(
    projects: list[Project], root: Path, fix: bool, deep: bool = False
) -> tuple[int, list[quality.Violation], list[str], list[quality.Check]]:
    """Valida todos los proyectos y acumula estado, hallazgos, avisos y checks."""
    status = 0
    violations: list[quality.Violation] = []
    warnings: list[str] = []
    checks: list[quality.Check] = []
    for project in projects:
        project_status, found, project_warnings_found = validate_project(project, root, fix, deep)
        status = max(status, project_status)
        violations.extend(found)
        warnings.extend(project_warnings_found)
        checks.append(_check(project, root, project_status, found))
    return status, quality.dedupe(violations), warnings, checks


def _unverified(checks: list[quality.Check]) -> list[str]:
    """Proyectos que no se pudieron verificar completos."""
    return [check.name for check in checks if check.status == "incompleto"]


VERIFY_TIMEOUT = 900

# Un test rojo no se ignora: es evidencia de que el cambio no cumple.
PROTECTED_RULES = {"comando-falla", "sin-tests-ejecutados"}

REQUIRED_TESTS = {
    "python": ("pytest",),
    "node": ("npm test",),
    "go": ("go test",),
    "rust": ("cargo test",),
    "java": ("mvn test", "gradlew test", "gradle test"),
    "godot": ("godot tests",),
}

NativeCheck = tuple[int, list[quality.Violation], list[quality.Check], list[str]]


@dataclass(frozen=True)
class NativeCommand:
    """Comando declarado por el proyecto para verificar comportamiento."""

    label: str
    argv: tuple[str, ...]


def _package_scripts(folder: Path) -> dict[str, str]:
    """Scripts declarados en package.json; vacio si no se puede leer."""
    try:
        data = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return {}
    return {str(key): str(value) for key, value in scripts.items()}


ROUTINE_MAX_LINES = 40
ROUTINE_MAX_BRANCHES = 8


def _python_routines(text: str) -> list[tuple[str, int, int, int]]:
    """Nombre, linea, lineas y ramas de cada funcion Python."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out: list[tuple[str, int, int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        lines = (node.end_lineno or node.lineno) - node.lineno + 1
        branches = sum(
            1
            for child in ast.walk(node)
            if isinstance(
                child,
                (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.BoolOp),
            )
        )
        out.append((node.name, node.lineno, lines, branches))
    return out


def _go_routines(text: str) -> list[tuple[str, int, int, int]]:
    """Nombre, linea, lineas y ramas de cada funcion Go."""
    code = test_quality._code_only(text, "go")
    out: list[tuple[str, int, int, int]] = []
    pattern = re.compile(r"(?m)^func\s+(?:\([^)]*\)\s*)?(\w+)\s*\(")
    for match in pattern.finditer(code):
        brace = code.find("{", match.end())
        if brace < 0:
            continue
        body = test_quality._block(code, brace)
        lines = body.count("\n")
        branches = len(re.findall(r"\b(?:if|for|case)\b|&&|\|\|", body))
        out.append((match.group(1), code.count("\n", 0, match.start()) + 1, lines, branches))
    return out


def routine_violations(project: Project, root: Path, language: str) -> list[quality.Violation]:
    """Rutinas largas o complejas, con nombre, metrica y limite."""
    del root
    suffixes = {
        "python": (".py",),
        "go": (".go",),
        "typescript": (".ts", ".tsx"),
    }.get(language, (".py",))
    out: list[quality.Violation] = []
    for path in project.files:
        if not path.endswith(suffixes):
            continue
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        display = Path(path).relative_to(project.folder).as_posix()
        if language == "python":
            routines = _python_routines(text)
        elif language == "go":
            routines = _go_routines(text)
        else:
            routines = _ts_routines(text)
        for name, line, lines, branches in routines:
            if lines > ROUTINE_MAX_LINES:
                out.append(
                    quality.Violation(
                        display,
                        line,
                        1,
                        "complejidad",
                        "rutina-larga",
                        f"{name}: {lines} lineas (maximo {ROUTINE_MAX_LINES}); "
                        "divide por responsabilidad",
                        "rutina",
                        False,
                    )
                )
            if branches > ROUTINE_MAX_BRANCHES:
                out.append(
                    quality.Violation(
                        display,
                        line,
                        1,
                        "complejidad",
                        "rutina-compleja",
                        f"{name}: {branches} ramas (maximo {ROUTINE_MAX_BRANCHES}); extrae pasos",
                        "rutina",
                        False,
                    )
                )
    return out


TS_FUNCTION = re.compile(r"\bfunction\s+(\w+)\s*(?:<[^>]*>)?\s*\(")
TS_ARROW = re.compile(
    r"(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:<[^>]*>\s*)?"
    r"\([^)]*\)\s*(?::\s*[^=]+)?=>"
)
TS_METHOD = re.compile(
    r"(?m)^\s{2,}(?:public\s+|private\s+|protected\s+|static\s+|async\s+)*"
    r"\*?\s*(\w+)\s*(?:<[^>]*>)?\s*\([^)]*\)\s*(?::\s*[^{]+)?\{"
)
TS_KEYWORDS = {"if", "for", "while", "switch", "catch"}
TS_CALLBACK = re.compile(r"=>\s*\{")


def _ts_metrics(code: str, brace: int, name: str, start: int) -> tuple[str, int, int, int]:
    """Metrica de un bloque TS ya localizado."""
    body = test_quality._block(code, brace)
    lines = sum(1 for line in body.splitlines() if line.strip())
    branches = len(re.findall(r"\b(?:if|for|while|case)\b|&&|\|\||\?", body))
    return (name, code.count("\n", 0, start) + 1, lines, branches)


def _ts_arrow_brace(code: str, arrow_at: int) -> int:
    """Llave del cuerpo de una flecha, solo si el cuerpo es un bloque."""
    brace = arrow_at + 2
    while brace < len(code) and code[brace] in " \t":
        brace += 1
    return brace if brace < len(code) and code[brace] == "{" else -1


def _ts_body_brace(code: str, start: int) -> int:
    """Llave del cuerpo, salteando tipos de retorno con objeto literal."""
    brace = code.find("{", start)
    while brace >= 0:
        before = code[:brace].rstrip()[-1:]
        if before not in {":", "|", "&", "=", "(", ",", "<"}:
            return brace
        body = test_quality._block(code, brace)
        brace = code.find("{", brace + len(body) + 2)
    return -1


def _ts_generic_end(code: str, start: int) -> int:
    """Posicion despues del ``>`` que cierra un generico balanceado."""
    depth = 0
    index = start
    while index < len(code):
        if code.startswith("=>", index):
            index += 2
            continue
        if code[index] == "<":
            depth += 1
        elif code[index] == ">":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return -1


def _ts_paren_end(code: str, start: int) -> int:
    """Posicion del ``)`` que cierra la lista de parametros."""
    depth = 0
    for index in range(start, len(code)):
        if code[index] == "(":
            depth += 1
        elif code[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _ts_skip_space(code: str, start: int) -> int:
    """Primera posicion no blanca desde ``start``."""
    index = start
    while index < len(code) and code[index] in " \t\n\r":
        index += 1
    return index


def _ts_signed_body(code: str, start: int) -> int:
    """Llave del cuerpo, cortando en sobrecarga y saltando tipos de retorno."""
    brace = code.find("{", start)
    semicolon = code.find(";", start)
    if semicolon >= 0 and (brace < 0 or semicolon < brace):
        return -1
    return _ts_body_brace(code, start)


def _ts_declarations(code: str) -> dict[int, tuple[str, int, int, int]]:
    """Funciones declaradas, con genericos y firmas multilinea."""
    out: dict[int, tuple[str, int, int, int]] = {}
    for match in re.finditer(r"\bfunction\s*\*?\s*(\w+)", code):
        pos = _ts_skip_space(code, match.end())
        if pos < len(code) and code[pos] == "<":
            pos = _ts_generic_end(code, pos)
            if pos < 0:
                continue
            pos = _ts_skip_space(code, pos)
        if pos >= len(code) or code[pos] != "(":
            continue
        close = _ts_paren_end(code, pos)
        if close < 0:
            continue
        brace = _ts_signed_body(code, close + 1)
        if brace >= 0:
            out[brace] = _ts_metrics(code, brace, match.group(1), match.start())
    return out


def _ts_arrows(code: str) -> dict[int, tuple[str, int, int, int]]:
    """Flechas con nombre, incluidas las de genericos anidados."""
    out: dict[int, tuple[str, int, int, int]] = {}
    for match in re.finditer(r"(?:const|let|var)\s+(\w+)\s*=", code):
        pos = _ts_skip_space(code, match.end())
        if pos < len(code) and code[pos] == "<":
            pos = _ts_generic_end(code, pos)
            if pos < 0:
                continue
            pos = _ts_skip_space(code, pos)
        if pos >= len(code) or code[pos] != "(":
            continue
        close = _ts_paren_end(code, pos)
        if close < 0:
            continue
        arrow = code.find("=>", close + 1)
        brace = _ts_arrow_brace(code, arrow) if arrow >= 0 else -1
        if brace >= 0:
            out[brace] = _ts_metrics(code, brace, match.group(1), match.start())
    return out


def _ts_functional(code: str) -> dict[int, tuple[str, int, int, int]]:
    """Funciones declaradas y flechas, por separado."""
    found = _ts_declarations(code)
    found.update(_ts_arrows(code))
    return found


def _ts_methods(code: str) -> dict[int, tuple[str, int, int, int]]:
    """Metodos de clase con llave en la misma linea."""
    out: dict[int, tuple[str, int, int, int]] = {}
    for match in TS_METHOD.finditer(code):
        if match.group(1) in TS_KEYWORDS:
            continue
        brace = match.end() - 1
        out[brace] = _ts_metrics(code, brace, match.group(1), match.start())
    return out


def _ts_callbacks(code: str) -> dict[int, tuple[str, int, int, int]]:
    """Callbacks anonimos con cuerpo de bloque."""
    out: dict[int, tuple[str, int, int, int]] = {}
    for match in TS_CALLBACK.finditer(code):
        brace = match.end() - 1
        out[brace] = _ts_metrics(code, brace, "callback", match.start())
    return out


def _ts_routines(text: str) -> list[tuple[str, int, int, int]]:
    """Nombre, linea, lineas y ramas de funciones, metodos y callbacks."""
    code = test_quality._code_only(text, "typescript")
    found = _ts_functional(code)
    found.update(_ts_methods(code))
    for brace, value in _ts_callbacks(code).items():
        found.setdefault(brace, value)
    return [found[key] for key in sorted(found)]


def _has_mypy_config(folder: Path) -> bool:
    """True si el proyecto declara configuracion de mypy."""
    for name in ("mypy.ini", ".mypy.ini"):
        if (folder / name).is_file():
            return True
    pyproject = folder / "pyproject.toml"
    if pyproject.is_file() and "[tool.mypy]" in pyproject.read_text(
        encoding="utf-8", errors="replace"
    ):
        return True
    setup = folder / "setup.cfg"
    return setup.is_file() and "[mypy" in setup.read_text(encoding="utf-8", errors="replace")


def _python_commands(folder: Path) -> list[NativeCommand]:
    """Tests y, si el proyecto lo declara, chequeo de tipos."""
    out = [NativeCommand("pytest", ("pytest", "-q"))]
    if _has_mypy_config(folder):
        out.insert(0, NativeCommand("mypy", ("mypy", ".")))
    return out


def _node_commands(folder: Path) -> list[NativeCommand]:
    """Tipos, tests y build declarados en package.json."""
    scripts = _package_scripts(folder)
    out: list[NativeCommand] = []
    if (folder / "node_modules" / ".bin" / "tsc").is_file():
        out.append(NativeCommand("tsc", ("./node_modules/.bin/tsc", "--noEmit")))
    if "test" in scripts:
        out.append(NativeCommand("npm test", ("npm", "test", "--silent")))
    if "build" in scripts:
        out.append(NativeCommand("npm run build", ("npm", "run", "build", "--silent")))
    return out


def _go_commands(folder: Path) -> list[NativeCommand]:
    """Build y tests con el detector de carreras del proyecto."""
    del folder
    return [
        NativeCommand("go build", ("go", "build", "./...")),
        NativeCommand("go test", ("go", "test", "-v", *GO_RACE, "./...")),
    ]


def _rust_commands(folder: Path) -> list[NativeCommand]:
    """Build y tests del crate."""
    del folder
    return [
        NativeCommand("cargo build", ("cargo", "build", "--quiet")),
        NativeCommand("cargo test", ("cargo", "test", "--quiet")),
    ]


def _godot_commands(folder: Path) -> list[NativeCommand]:
    """Arranque headless y, si existe, el runner de tests del proyecto."""
    binary = "godot" if shutil.which("godot") else "godot4"
    out = [NativeCommand("godot arranque", (binary, "--headless", "--quit"))]
    for runner in ("tests/run_tests.gd", "test/run_tests.gd"):
        if (folder / runner).is_file():
            out.append(
                NativeCommand(
                    "godot tests",
                    (binary, "--headless", "--script", runner),
                )
            )
            break
    return out


def _java_commands(folder: Path) -> list[NativeCommand]:
    """Tests de Maven o Gradle segun el manifiesto."""
    out: list[NativeCommand] = []
    if (folder / "pom.xml").is_file():
        out.append(NativeCommand("mvn test", ("mvn", "-q", "-B", "test")))
    if (folder / "gradlew").is_file():
        out.append(NativeCommand("gradlew test", ("./gradlew", "test", "-q")))
    elif any((folder / name).is_file() for name in ("build.gradle", "build.gradle.kts")):
        out.append(NativeCommand("gradle test", ("gradle", "test", "-q")))
    return out


NATIVE_COMMANDS = {
    "python": _python_commands,
    "node": _node_commands,
    "go": _go_commands,
    "rust": _rust_commands,
    "java": _java_commands,
    "godot": _godot_commands,
}


def _native_commands(project: Project) -> list[NativeCommand]:
    """Comandos que el proyecto declara para tipos, build y tests."""
    builder = NATIVE_COMMANDS.get(project.kind)
    return builder(project.folder) if builder else []


def _run_native(command: NativeCommand, folder: Path) -> tuple[int | None, str]:
    """Ejecuta un comando declarado por el proyecto, sin shell."""
    if "/" in command.argv[0] or "\\" in command.argv[0]:
        local = folder / command.argv[0]
        exe = str(local) if local.exists() else None
    else:
        exe = shutil.which(command.argv[0])
    if exe is None:
        return None, f"[X] falta '{command.argv[0]}'"
    env = {**os.environ}
    if command.argv[0].endswith("pytest"):
        env["PYTHONPATH"] = str(folder)
    try:
        proc = subprocess.run(  # noqa: S603 - comando declarado por el proyecto, sin shell
            [exe, *command.argv[1:]],
            cwd=folder,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=VERIFY_TIMEOUT,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return 1, f"[X] '{command.argv[0]}' excedio {VERIFY_TIMEOUT}s"
    return proc.returncode, proc.stdout + proc.stderr


def _last_line(output: str) -> str:
    """Ultima linea con contenido, recortada para el reporte."""
    for line in reversed(output.splitlines()):
        if line.strip():
            return line.strip()[:200]
    return "fallo sin salida"


def _missing_tests(project: Project, commands: list[NativeCommand]) -> str | None:
    """Motivo si el proyecto no declara un comando de tests obligatorio."""
    required = REQUIRED_TESTS.get(project.kind)
    if not required:
        return None
    labels = {command.label for command in commands}
    if any(label in labels for label in required):
        return None
    return f"sin comando de tests ({' o '.join(required)})"


PYTEST_COUNTS = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected)")


def _pytest_counts(output: str) -> dict[str, int]:
    """Conteos del resumen de pytest por resultado."""
    return {kind: int(number) for number, kind in PYTEST_COUNTS.findall(output)}


def _zero_pytest(output: str, code: int) -> str:
    """pytest: sin recoleccion, sin pases o solo fallos esperados."""
    if code not in {0, 5}:
        return ""
    if code == 5 or "no tests ran" in output:
        return "no recolecto tests"
    counts = _pytest_counts(output)
    failures = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
    if failures:
        return "hubo tests fallidos"
    if counts.get("passed", 0) == 0:
        return "no aprobo ningun test"
    return ""


def _zero_go(output: str, _code: int) -> str:
    """Go test: sin === RUN o todos SKIP."""
    runs = len(re.findall(r"(?m)^=== RUN\s", output))
    if runs == 0:
        return "no ejecuto tests"
    skips = len(re.findall(r"(?m)^--- SKIP", output))
    return "todos los tests se omitieron" if skips == runs else ""


def _zero_cargo(output: str, _code: int) -> str:
    """Cargo test: cero ejecutados."""
    result = re.search(r"test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored", output)
    if result and int(result.group(1)) == 0 and int(result.group(2)) == 0:
        return "no ejecuto tests"
    return ""


def _npm_report(output: str) -> tuple[int, int] | None:
    """(ejecutados, omitidos) de un reporte estructurado del runner."""
    jest = re.search(r"Tests:\s+(\d+) passed", output, re.IGNORECASE)
    if jest and "Test Suites:" in output:
        skipped = re.search(r"(\d+) skipped", output)
        return int(jest.group(1)), int(skipped.group(1)) if skipped else 0
    vitest = re.search(r"Tests\s+(\d+) passed", output)
    if vitest and "Test Files" in output:
        skipped = re.search(r"(\d+) skipped", output)
        return int(vitest.group(1)), int(skipped.group(1)) if skipped else 0
    mocha = re.search(r"(\d+) passing", output)
    if mocha and re.search(r"\d+ms", output) and re.search(r"failing|pending", output):
        skipped = re.search(r"(\d+) pending", output)
        return int(mocha.group(1)), int(skipped.group(1)) if skipped else 0
    node_spec = re.search(r"(?:ℹ|i)\s*pass\s+(\d+)", output)
    if node_spec and re.search(r"(?:ℹ|i)\s*tests\s+(\d+)", output):
        skipped = re.search(r"(?:ℹ|i)\s*skipped\s+(\d+)", output)
        return int(node_spec.group(1)), int(skipped.group(1)) if skipped else 0
    tests = re.search(r"# tests (\d+)", output)
    passed = re.search(r"# pass (\d+)", output)
    plan = re.search(r"1\.\.(\d+)", output)
    ok = re.search(r"(?m)^ok \d+", output)
    evidence = passed or plan or ok
    if tests is not None and evidence is not None:
        ran = int(evidence.group(1))
        skip = re.search(r"# skip (\d+)", output)
        return ran, int(skip.group(1)) if skip else 0
    return None


def _zero_npm(output: str, _code: int) -> str:
    """Npm test: exige un reporte con conteo de casos."""
    if re.search(r"No tests found", output):
        return "no ejecuto tests"
    report = _npm_report(output)
    if report is None:
        return "sin reporte de tests"
    ran, skipped = report
    if ran:
        return ""
    return "todos los tests se omitieron" if skipped else "no ejecuto tests"


def _pytest_report(path: Path) -> tuple[int, int, int] | None:
    """(aprobados, omitidos, fallidos) del JUnit XML que escribe pytest."""
    try:
        root = ET.parse(path).getroot()  # noqa: S314 - reporte propio
    except (OSError, ET.ParseError):
        return None
    tests = failures = errors = skipped = 0
    for suite in root.iter("testsuite"):
        tests += int(suite.attrib.get("tests", "0"))
        failures += int(suite.attrib.get("failures", "0"))
        errors += int(suite.attrib.get("errors", "0"))
        skipped += int(suite.attrib.get("skipped", "0"))
    return max(0, tests - failures - errors - skipped), skipped, failures + errors


def _pytest_zero(report: tuple[int, int, int] | None) -> str:
    """Motivo si el reporte JUnit no acredita ningun pase real."""
    if report is None:
        return "sin reporte de tests"
    passed, _skipped, failed = report
    if failed:
        return "hubo tests fallidos"
    return "" if passed else "no aprobo ningun test"


def _pytest_detail(report: tuple[int, int, int] | None) -> str:
    """Conteos del reporte JUnit para el check."""
    if report is None:
        return ""
    passed, skipped, failed = report
    return f"{passed} passed, {skipped} skipped, {failed} failed"


def _runner_detail(label: str, output: str) -> str:
    """Cuantos casos ejecuto el runner, para el check del reporte."""
    if label in {"npm test", "npm run test"}:
        report = _npm_report(output)
        return f"{report[0]} test(s), {report[1]} omitido(s)" if report else ""
    patterns = {
        "pytest": r"(\d+) passed",
        "cargo test": r"(\d+) passed",
        "mvn test": r"Tests run: (\d+)",
        "gradlew test": r"Tests run: (\d+)",
    }
    pattern = patterns.get(label)
    if pattern:
        match = re.search(pattern, output)
        return f"{match.group(1)} test(s)" if match else ""
    if label == "go test":
        runs = len(re.findall(r"(?m)^=== RUN\s", output))
        return f"{runs} test(s)"
    return ""


def _zero_godot(output: str, _code: int) -> str:
    """Runner de Godot: sin evidencia de tests ejecutados."""
    if re.search(r"(?i)\b0 tests?\b|no tests (?:found|ran)", output):
        return "no ejecuto tests"
    return ""


def _zero_maven(output: str, _code: int) -> str:
    """Maven o Gradle: sin tests ejecutados."""
    if re.search(r"Tests run: 0|No tests to run", output):
        return "no ejecuto tests"
    return ""


ZERO_TESTS = {
    "pytest": _zero_pytest,
    "go test": _zero_go,
    "cargo test": _zero_cargo,
    "npm test": _zero_npm,
    "npm run test": _zero_npm,
    "mvn test": _zero_maven,
    "gradlew test": _zero_maven,
    "godot tests": _zero_godot,
}


def _zero_tests(label: str, output: str, code: int) -> str:
    """Motivo si el runner no ejecuto ningun caso; vacio si ejecuto."""
    checker = ZERO_TESTS.get(label)
    return checker(output, code) if checker else ""


def _pytest_command(command: NativeCommand) -> tuple[NativeCommand, Path | None]:
    """Agrega el reporte JUnit a pytest y devuelve su ruta temporal."""
    if command.label != "pytest":
        return command, None
    handle, name = tempfile.mkstemp(prefix="teacher-pytest-", suffix=".xml")
    os.close(handle)
    path = Path(name)
    path.unlink(missing_ok=True)
    return NativeCommand(command.label, (*command.argv, f"--junitxml={path}")), path


def _test_outcome(
    label: str, code: int | None, output: str, report_path: Path | None
) -> tuple[str, str]:
    """Motivo de bloqueo y detalle a partir del reporte estructurado o del texto."""
    if report_path is not None and code in {0, 5}:
        report = _pytest_report(report_path)
        zero = (
            _pytest_zero(report)
            if report
            else ("no recolecto tests" if code == 5 else "sin reporte de tests")
        )
        return zero, _pytest_detail(report)
    return _zero_tests(label, output, code or 0), _runner_detail(label, output)


NODE_RUNNERS = {
    "jest",
    "vitest",
    "mocha",
    "ava",
    "tap",
    "playwright",
    "karma",
    "uvu",
    "jasmine",
    "web-test-runner",
}
NODE_WRAPPERS = {"npx", "cross-env", "env", "dotenv", "nyc", "c8", "time"}


def _segment_tokens(segment: str) -> list[str]:
    """Tokens del comando, sin wrappers ni variables de entorno."""
    try:
        tokens = shlex.split(segment)
    except ValueError:
        return []
    while tokens and (tokens[0] in NODE_WRAPPERS or "=" in tokens[0]):
        tokens = tokens[1:]
    return tokens


def _segment_runner(tokens: list[str], scripts: dict[str, str], seen: set[str]) -> bool:
    """True si el comando de un segmento es un runner o delega en un alias."""
    if not tokens:
        return False
    command = Path(tokens[0]).name
    if command in NODE_RUNNERS:
        return True
    if command == "node" and "--test" in tokens:
        return True
    if command not in {"npm", "yarn", "pnpm"}:
        return False
    alias = ""
    if len(tokens) >= 3 and tokens[1] == "run":
        alias = tokens[2]
    elif len(tokens) >= 2 and tokens[1] == "test":
        alias = "test"
    if not alias or alias in seen or alias not in scripts:
        return False
    return _script_runner(scripts[alias], scripts, seen | {alias})


def _script_runner(script: str, scripts: dict[str, str], seen: set[str]) -> bool:
    """True si el script (o su alias de npm) invoca un runner real."""
    for segment in re.split(r"&&|\|\||;", script):
        if _segment_runner(_segment_tokens(segment), scripts, seen):
            return True
    return False


def _node_runner_missing(project: Project) -> bool:
    """True si el script de test no termina invocando un runner conocido."""
    scripts = _package_scripts(project.folder)
    script = scripts.get("test", "")
    return bool(script) and not _script_runner(script, scripts, {"test"})


def _guard_checks(
    project: Project, root: Path, changed: set[str]
) -> tuple[int, list[quality.Violation], list[quality.Check], list[str]]:
    """Controles obligatorios: tests declarados, runner y cambio ejercitado."""
    folder = project.folder.relative_to(root).as_posix() or "."
    name = f"{project.kind}:{folder}:verificacion"
    status = 0
    violations: list[quality.Violation] = []
    checks: list[quality.Check] = []
    unverified: list[str] = []
    missing = _missing_tests(project, _native_commands(project))
    if missing:
        checks.append(quality.Check(name, "incompleto", missing))
        unverified.append(f"{name}: {missing}")
        status = max(status, 2)
    if project.kind == "node" and _node_runner_missing(project):
        detail = "el script de test no invoca un runner conocido"
        checks.append(quality.Check(name, "incompleto", detail))
        unverified.append(f"{name}: {detail}")
        status = max(status, 2)
    if changed:
        violations.extend(_tests_touch_changes(project, root, changed))
        if violations:
            status = 1
    return status, violations, checks, unverified


def _success_detail(project: Project, command: NativeCommand, detail: str) -> str:
    """Aclara que el arranque de Godot no ejecuta tests."""
    if project.kind == "godot" and command.label == "godot arranque":
        return "solo confirma el arranque; no ejecuta tests"
    return detail


def _verify_project(project: Project, root: Path, changed: set[str] | None = None) -> NativeCheck:
    """Ejecuta los comandos nativos del proyecto y reporta cada uno."""
    folder = project.folder.relative_to(root).as_posix() or "."
    name = f"{project.kind}:{folder}:verificacion"
    commands = _native_commands(project)
    if not commands:
        check = quality.Check(name, "incompleto", "sin comando declarado")
        return 2, [], [check], [f"{name}: sin comando de tests o build"]
    prefix = project_prefix(project, root)
    status = 0
    violations: list[quality.Violation] = []
    checks: list[quality.Check] = []
    unverified: list[str] = []
    for command in commands:
        command_name = f"{project.kind}:{folder}:{command.label}"
        prepared, report_path = _pytest_command(command)
        code, output = _run_native(prepared, project.folder)
        zero, detail = _test_outcome(command.label, code, output, report_path)
        if report_path is not None:
            report_path.unlink(missing_ok=True)
        if code is None:
            checks.append(quality.Check(command_name, "incompleto", "herramienta ausente"))
            unverified.append(f"{command_name}: herramienta ausente")
            status = max(status, 2)
            continue
        if zero:
            checks.append(quality.Check(command_name, "hallazgos", zero))
            violations.append(
                quality.Violation(
                    prefix or ".",
                    1,
                    1,
                    "tests",
                    "sin-tests-ejecutados",
                    f"{command.label}: {zero}",
                    "verify",
                    False,
                )
            )
            status = 1
            continue
        if code == 0:
            checks.append(
                quality.Check(
                    command_name,
                    "ok",
                    _success_detail(project, command, detail),
                )
            )
            continue
        detail = _last_line(output)
        checks.append(quality.Check(command_name, "hallazgos", detail))
        violations.append(
            quality.Violation(
                prefix or ".",
                1,
                1,
                "tests",
                "comando-falla",
                f"{command.label} fallo: {detail}",
                "verify",
                False,
            )
        )
        status = 1
    guard_status, guard_found, guard_checks, guard_unverified = _guard_checks(
        project, root, changed or set()
    )
    status = max(status, guard_status)
    violations.extend(guard_found)
    checks.extend(guard_checks)
    unverified.extend(guard_unverified)
    return status, violations, checks, unverified


@dataclass(frozen=True)
class Scope:
    """Alcance del diff: archivos cambiados, removidos y modo de filtro."""

    changed: set[str]
    deleted: list[str]
    config: bool = False
    deep: bool = False
    lines: dict[str, set[int]] | None = None


def _projects_touching(projects: list[Project], root: Path, removed: list[str]) -> list[Project]:
    """Proyectos que pierden un archivo en el diff (borrado o renombre)."""
    out: list[Project] = []
    for project in projects:
        relative = project.folder.relative_to(root).as_posix()
        prefix = "" if relative == "." else f"{relative}/"
        if any(path == relative or path.startswith(prefix) for path in removed):
            out.append(project)
    return out


def _merge_projects(base: list[Project], extra: list[Project]) -> list[Project]:
    """Une proyectos sin repetir carpeta."""
    seen = {project.folder for project in base}
    out = list(base)
    out.extend(project for project in extra if project.folder not in seen)
    return out


def _test_files(project: Project) -> list[Path]:
    """Suite completa del proyecto, aunque sus tests no esten en el diff."""
    found: list[Path] = []
    for language in ("python", "typescript"):
        found.extend(test_quality._files(project.folder, language))
    return sorted(found)


def _references_module(path: Path, module: str) -> bool:
    """True si el test importa el modulo cambiado, no solo lo nombra."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".py":
        return bool(
            re.search(rf"(?m)^\s*(?:from|import)\s+(?:[\w.]*\.)?{re.escape(module)}\b", text)
        )
    return bool(
        re.search(
            rf"""(?:from\s*|require\s*\(\s*)['"][^'"]*\b{re.escape(module)}\b""",
            text,
        )
    )


def _static_test_changes(
    projects: list[Project], root: Path, changed: set[str]
) -> list[quality.Violation]:
    """TDD estatico: cada fuente cambiada debe tener un test que la ejercite."""
    if not changed:
        return []
    out: list[quality.Violation] = []
    for project in projects:
        out.extend(_tests_touch_changes(project, root, changed))
    return out


def _tests_touch_changes(
    project: Project, root: Path, changed: set[str]
) -> list[quality.Violation]:
    """Cada fuente de produccion cambiada debe aparecer en algun test."""
    tests = _test_files(project)
    if not tests:
        return []
    out: list[quality.Violation] = []
    prefix = project_prefix(project, root)
    for path in sorted(changed):
        absolute = root / path
        if not absolute.is_file() or not absolute.is_relative_to(project.folder):
            continue
        relative = absolute.relative_to(project.folder)
        if test_quality._is_test("python", relative) or test_quality._is_test(
            "typescript", relative
        ):
            continue
        if relative.suffix not in {".py", ".ts", ".tsx"}:
            continue
        module = relative.stem
        if any(_references_module(test_path, module) for test_path in tests):
            continue
        out.append(
            quality.Violation(
                f"{prefix}/{relative.as_posix()}" if prefix else relative.as_posix(),
                1,
                1,
                "tests",
                "test-sin-cambio",
                f"ningun test referencia {module}; el cambio de produccion queda sin prueba",
                "verify",
                False,
            )
        )
    return out


def _verify_all(
    projects: list[Project],
    root: Path,
    changed: set[str] | None = None,
) -> tuple[int, list[quality.Violation], list[quality.Check], list[str]]:
    """Ejecuta los comandos nativos de cada proyecto y acumula el resultado."""
    status = 0
    violations: list[quality.Violation] = []
    checks: list[quality.Check] = []
    unverified: list[str] = []
    for project in projects:
        project_status, found, project_checks, project_unverified = _verify_project(
            project, root, changed or set()
        )
        status = max(status, project_status)
        violations.extend(found)
        checks.extend(project_checks)
        unverified.extend(project_unverified)
    return status, violations, checks, unverified


def _verification_note(verify: bool) -> quality.Check:
    """Deja visible si los tests y el build se ejecutaron o no."""
    if verify:
        return quality.Check("verificacion", "ejecutada", "tests y build del proyecto")
    return quality.Check("verificacion", "omitida", "usa --verify para tests y build")


FILE_LEVEL_RULES = {
    "sin-tests",
    "test-sin-cambio",
    "herramienta",
    "comando-falla",
    "sin-tests-ejecutados",
    "max-file-lines",
    "max-file-slop",
    "filelength",
    "classfanoutcomplexity",
    "methodcount",
    "outertypenumber",
    "cargo",
}
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
ALWAYS_BLOCKING = {
    "secreto-hardcodeado",
    "sql-concatenacion",
    "go-exec-shell",
    "shell-injection",
    "tls-inseguro",
    "deserializacion-insegura",
    "cripto-debil",
}


def _diff_path(line: str) -> str:
    """Ruta de un encabezado +++, sin prefijo b/ ni comillas de Git."""
    raw = line[4:].strip()
    if raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1].encode("utf-8").decode("unicode_escape")
    return raw[2:] if raw.startswith("b/") else raw


def _parse_hunk_lines(output: str) -> dict[str, set[int]]:
    """Lineas nuevas por archivo a partir de un diff unificado."""
    out: dict[str, set[int]] = {}
    current: str | None = None
    for line in output.splitlines():
        if line.startswith("+++ "):
            path = _diff_path(line)
            current = None if path == "/dev/null" else path
            if current is not None:
                out.setdefault(current, set())
            continue
        if line.startswith("--- "):
            current = None
            continue
        match = HUNK.match(line)
        if match and current is not None:
            start = int(match.group(1))
            count = int(match.group(2) or 1)
            out[current].update(range(start, start + count))
    return out


def _diff_lines(
    root: Path, *, staged: bool = False, base: str | None = None, rev: str = "HEAD"
) -> dict[str, set[int]]:
    """Lineas nuevas por archivo: solo lo que el cambio agrega o modifica."""
    args = ["git", "diff", "--unified=0", "--no-color", "--diff-filter=ACMR"]
    if staged:
        args.append("--cached")
    elif base:
        args.append(f"{base}...{rev}")
    else:
        return {}
    try:
        proc = subprocess.run(  # noqa: S603 - git esta en el PATH
            args,
            cwd=root,
            capture_output=True,
            text=True,
        )
    except OSError:
        return {}
    if proc.returncode != 0:
        return {}
    return _parse_hunk_lines(proc.stdout)


def _downgrade_preexisting(
    violations: list[quality.Violation], lines: dict[str, set[int]]
) -> list[quality.Violation]:
    """Una linea vieja no bloquea: se muestra como sugerencia con su alcance."""
    out: list[quality.Violation] = []
    for violation in violations:
        changed = lines.get(violation.path)
        if (
            changed is None
            or violation.line in changed
            or violation.rule in FILE_LEVEL_RULES
            or violation.rule in ALWAYS_BLOCKING
            or not violation.blocking
        ):
            out.append(violation)
            continue
        out.append(
            replace(
                violation,
                blocking=False,
                evidence=(
                    *violation.evidence,
                    (
                        "alcance",
                        "la linea no fue modificada por este cambio; se muestra como sugerencia",
                    ),
                ),
            )
        )
    return out


def _relative_paths(violations: list[quality.Violation], root: Path) -> list[quality.Violation]:
    """Quita el prefijo absoluto del overlay de las rutas del reporte."""
    absolute = root.as_posix().rstrip("/")
    prefixes = (absolute + "/", absolute.lstrip("/") + "/")
    out: list[quality.Violation] = []
    for violation in violations:
        path = violation.path
        for prefix in prefixes:
            if path.startswith(prefix):
                path = path[len(prefix) :]
                break
        out.append(replace(violation, path=path))
    return out


def _analyze_tree(overlay: Path, scope: Scope, full: bool, verify: bool = False) -> Analysis:
    """Analiza un arbol materializado (indice o commit) y limita al diff."""
    projects = discover(overlay)
    if not projects:
        return Analysis(2, [], [], [], ["no encontre un manifiesto en el arbol evaluado"])
    # Un borrado sin archivo de origen inferible igual se audita completo:
    # puede dejar el proyecto sin tests o romper un import.
    scoped = (
        projects if full or not scope.changed else scoped_projects(projects, overlay, scope.changed)
    )
    # Un borrado en otro modulo deja su proyecto sin tests aunque el diff no
    # lo liste como archivo cambiado: ese proyecto tambien se audita.
    scoped = _merge_projects(scoped, _projects_touching(projects, overlay, scope.deleted))
    if not scoped:
        return Analysis(0, [], [], [], [])
    status, violations, warnings, checks = collect(scoped, overlay, False, scope.deep)
    violations.extend(refcheck.broken_references(overlay, scope.deleted))
    violations.extend(_static_test_changes(scoped, overlay, set() if verify else scope.changed))
    violations = _relative_paths(violations, overlay)
    if scope.lines is not None:
        violations = _downgrade_preexisting(violations, scope.lines)
    if not scope.config:
        violations = [
            violation
            for violation in violations
            if violation.path in scope.changed or violation.rule in KEEP_ALWAYS
        ]
    checks.append(_verification_note(verify))
    if verify:
        verify_status, found, verify_checks, verify_unverified = _verify_all(
            scoped, overlay, scope.changed
        )
        status = max(status, verify_status)
        violations.extend(found)
        checks.extend(verify_checks)
    unverified = _unverified(checks) + (verify_unverified if verify else [])
    if _has_blocking(violations):
        status = 1
    elif unverified or status == 2 or _tool_failed(violations):
        status = 2
    else:
        status = 0
    return Analysis(status, violations, checks, warnings, unverified)


def _removed_paths(root: Path, *revision: str) -> list[str]:
    """Archivos que desaparecen: borrados y origen de renombres.

    ``git_files`` corre con ``-z``: la salida viene como tokens separados por
    NUL, asi que un borrado es ``("D", ruta)`` y un renombre
    ``("R100", origen, destino)``.
    """
    tokens = git_files("diff", "--name-status", "--diff-filter=DR", *revision, root=root) or []
    out: list[str] = []
    index = 0
    while index + 1 < len(tokens):
        status = tokens[index]
        out.append(tokens[index + 1])
        index += 3 if status.startswith(("R", "C")) else 2
    return out


def materialize_index(root: Path, deps: bool = True) -> Path | None:
    """Arbol del indice para analizar; None si git falla."""
    return _index_overlay(root, deps)


def materialize_head(root: Path, deps: bool = True) -> Path | None:
    """Arbol de HEAD para analizar; None si git falla."""
    return _ref_overlay(root, "HEAD", deps)


def _with_dependency_note(analysis: Analysis, root: Path, verify: bool) -> Analysis:
    """En verificacion estricta, dependencias locales dejan el resultado incompleto."""
    if not verify or not _heavy_dirs(root):
        return analysis
    note = "dependencias locales excluidas: resuelvelas desde el lockfile en un entorno aislado"
    status = 1 if _has_blocking(analysis.violations) else 2
    return replace(analysis, status=status, unverified=[*analysis.unverified, note])


def _staged_analysis(root: Path, verify: bool = False, deep: bool = False) -> Analysis:
    """Analiza el contenido del indice, no el working tree."""
    staged_files = git_files("diff", "--name-only", "--cached", "--diff-filter=ACMRD", root=root)
    if staged_files is None:
        return Analysis(2, [], [], [], ["git no pudo comparar el indice"])
    if not staged_files:
        return Analysis(0, [], [], [], [])
    overlay = _index_overlay(root, deps=not verify)
    if overlay is None:
        return Analysis(2, [], [], [], ["git no pudo materializar el indice"])
    try:
        deleted = _removed_paths(root, "--cached")
        added = git_files("diff", "--cached", "--name-only", "--diff-filter=ACMR", root=root) or []
        missing = [name for name in added if not (overlay / name).exists()]
        if missing:
            return Analysis(
                2,
                [],
                [],
                [],
                [f"faltan {len(missing)} ruta(s) del indice: {', '.join(missing[:3])}"],
            )
        changed = set(added) | dependent_sources(overlay, deleted)
        config = any(Path(name).name in CONFIG_NAMES for name in changed)
        lines = _diff_lines(root, staged=True)
        scope = Scope(changed, deleted, config, deep, lines)
        return _with_dependency_note(
            _analyze_tree(overlay, scope, config or not changed, verify),
            root,
            verify,
        )
    finally:
        shutil.rmtree(overlay, ignore_errors=True)


def _base_analysis(  # noqa: PLR0913, PLR0917
    root: Path,
    base: str,
    verify: bool = False,
    deep: bool = False,
    rev: str = "HEAD",
) -> Analysis:
    """Analiza el commit que va al PR, no la copia de trabajo."""
    compare = f"{base}...{rev}"
    found = git_files("diff", "--name-only", "--diff-filter=ACMR", compare, root=root)
    if found is None:
        return Analysis(2, [], [], [], [f"git no pudo comparar {root} contra {base}"])
    deleted = _removed_paths(root, compare)
    if not found and not deleted:
        return Analysis(0, [], [], [], [])
    overlay = _ref_overlay(root, rev, deps=not verify)
    if overlay is None:
        return Analysis(2, [], [], [], [f"git no pudo materializar {rev}"])
    try:
        # La existencia se comprueba en el arbol de HEAD: un archivo borrado o
        # cambiado en la copia local no altera la seleccion del commit.
        missing = [path for path in found if not (overlay / path).exists()]
        if missing:
            return Analysis(
                2,
                [],
                [],
                [],
                [f"faltan {len(missing)} ruta(s) del commit: {', '.join(missing[:3])}"],
            )
        changed = set(found) | dependent_sources(overlay, deleted)
        config = any(Path(item).name in CONFIG_NAMES for item in changed)
        lines = _diff_lines(root, base=base, rev=rev)
        scope = Scope(changed, deleted, config, deep, lines)
        return _with_dependency_note(
            _analyze_tree(overlay, scope, config or not changed, verify),
            root,
            verify,
        )
    finally:
        shutil.rmtree(overlay, ignore_errors=True)


def _run_analysis(root: Path, options: ValidateOptions) -> Analysis:
    """Corre el modo elegido y devuelve el analisis, sin imprimir."""
    if options.staged:
        return _staged_analysis(root, options.verify, options.deep)
    if options.base:
        return _base_analysis(
            root, options.base, options.verify, options.deep, options.rev or "HEAD"
        )
    projects = discover(root)
    if not projects:
        return Analysis(2, [], [], [], [f"{root}: no encontre un manifiesto de proyecto"])
    status, violations, warnings, checks = collect(projects, root, options.fix, options.deep)
    checks.append(_verification_note(options.verify))
    verify_unverified: list[str] = []
    if options.verify:
        verify_status, found, verify_checks, verify_unverified = _verify_all(projects, root)
        status = max(status, verify_status)
        violations.extend(found)
        checks.extend(verify_checks)
    unverified = _unverified(checks) + verify_unverified
    if _has_blocking(violations):
        status = 1
    elif unverified or status == 2 or _tool_failed(violations):
        status = 2
    return Analysis(status, violations, checks, warnings, unverified)


def _parse_ignores(specs: tuple[str, ...]) -> tuple[set[str], list[tuple[str, str]]]:
    """Reglas ignoradas y el motivo declarado con ``regla:motivo``."""
    rules: set[str] = set()
    reasons: list[tuple[str, str]] = []
    for spec in specs:
        rule, _, reason = spec.partition(":")
        rule = rule.strip()
        if not rule:
            continue
        rules.add(rule)
        if reason.strip():
            reasons.append((rule, reason.strip()))
    return rules, reasons


def _apply_ignores(
    status: int, violations: list[quality.Violation], ignored_rules: set[str]
) -> tuple[int, list[quality.Violation], list[quality.Violation]]:
    """Quita las reglas ignoradas y alinea el estado con lo que queda."""
    ignored = [violation for violation in violations if violation.rule in ignored_rules]
    if ignored:
        violations = [violation for violation in violations if violation.rule not in ignored_rules]
    if _has_blocking(violations):
        return 1, violations, ignored
    return (2 if status == 2 else 0), violations, ignored


def _print_ignored(
    ignored: list[quality.Violation], rules: set[str], reasons: dict[str, str]
) -> None:
    """Detalle de las reglas ignoradas, con el motivo declarado."""
    if not ignored:
        return
    detail = ", ".join(
        f"{rule} ({reasons[rule]})" if rule in reasons else rule for rule in sorted(rules)
    )
    print(f"\nIgnoradas por --ignore: {len(ignored)} hallazgo(s) de {detail}")


def _print_summary(violations: list[quality.Violation], advisory: bool = False) -> None:
    """Resumen de bloqueo por regla, con el peso que corresponde al modo."""
    if not violations:
        return
    counts: dict[str, int] = {}
    for violation in violations:
        counts[violation.rule] = counts.get(violation.rule, 0) + 1
    summary = ", ".join(
        f"{rule}({count})" for rule, count in sorted(counts.items(), key=lambda item: -item[1])
    )
    if advisory:
        print(f"\n[HALLAZGOS] {len(violations)} hallazgo(s): {summary}")
        print("  El commit sigue; revisa el veredicto tecnico antes de continuar.")
        return
    print(f"\n[BLOQUEADO] {len(violations)} hallazgo(s): {summary}")
    hint = '  - Para continuar: --ignore <regla>[:motivo] o --skip "motivo" en el commit'
    print(hint)


@dataclass(frozen=True)
class ValidateOptions:
    """Flags del modo de validacion externa."""

    fix: bool = False
    base: str | None = None
    ignore: tuple[str, ...] = ()
    staged: bool = False
    verify: bool = False
    deep: bool = False
    hook: bool = False
    skip_reason: str | None = None
    rev: str | None = None


def _completion_command(root: Path, staged: bool) -> str:
    """Comando para completar la verificacion omitida."""
    flags = " --staged" if staged else ""
    return f"python tools/lint.py --project {root}{flags} --validate --verify"


def _extra_checks(options: ValidateOptions, root: Path, rejected: set[str]) -> list[quality.Check]:
    """Checks del skip y de las excepciones rechazadas."""
    extra: list[quality.Check] = []
    if options.skip_reason:
        extra.append(
            quality.Check(
                "verificacion",
                "omitida",
                f"por --skip: {options.skip_reason}",
            )
        )
        extra.append(
            quality.Check(
                "completar-verificacion",
                "pendiente",
                _completion_command(root, options.staged),
            )
        )
    if rejected:
        extra.append(
            quality.Check(
                "excepciones",
                "rechazado",
                f"no se puede ignorar: {', '.join(sorted(rejected))}",
            )
        )
    return extra


def _build_report(
    analysis: Analysis,
    options: ValidateOptions,
    root: Path,
    ignores: tuple[set[str], list[tuple[str, str]], set[str]],
) -> tuple[quality.Report, list[quality.Violation], list[quality.Violation]]:
    """Aplica ignores y arma el reporte con checks y veredicto."""
    ignored_rules, reasons, rejected = ignores
    status, violations, ignored = _apply_ignores(
        analysis.status, analysis.violations, ignored_rules
    )
    # Una excepcion de estilo no convierte un control pendiente en aprobado.
    if status == 0 and analysis.unverified:
        status = 2
    report = quality.Report(
        violations=violations,
        status=status,
        ignored_rules=tuple(sorted(ignored_rules)),
        ignored_violations=tuple(ignored),
        ignore_reasons=tuple(reasons),
        checks=tuple(analysis.checks) + tuple(_extra_checks(options, root, rejected)),
        unverified=tuple(analysis.unverified),
    )
    return report, violations, ignored


def portable_validate(path: Path, options: ValidateOptions, as_json: bool) -> int:
    """Audita un proyecto externo y emite un veredicto unico."""
    root = path.resolve()
    if not root.is_dir():
        analysis = Analysis(2, [], [], [], [f"no existe la carpeta {root}"])
    else:
        analysis = _run_analysis(root, options)
    ignored_rules, reasons = _parse_ignores(options.ignore)
    rejected = ignored_rules & PROTECTED_RULES
    ignored_rules -= PROTECTED_RULES
    report, violations, ignored = _build_report(
        analysis, options, root, (ignored_rules, reasons, rejected)
    )
    advisory = options.hook or options.skip_reason is not None
    if as_json:
        payload = json.loads(quality.render_json(report))
        if advisory:
            payload["technical_verdict"] = report.verdict
            payload["technical_exit_code"] = report.exit_code
            payload["hook_decision"] = "permitir"
            payload["hook_mode"] = "consultivo"
        if options.skip_reason:
            payload["skip"] = {
                "reason": options.skip_reason,
                "static_analysis": "ejecutado",
                "skipped_checks": ["build", "tests"],
                "completion_command": _completion_command(root, options.staged),
            }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return report.exit_code
    print(f"\n== validacion externa: {root.name} ==")
    print(quality.render_report(report))
    for warning in analysis.warnings:
        print(f"  aviso: {warning}")
    print(quality.render_text(violations))
    _print_ignored(ignored, ignored_rules, dict(reasons))
    _print_summary(violations, advisory)
    return report.exit_code
