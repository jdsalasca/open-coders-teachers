"""Imports que quedan apuntando a un archivo que el cambio elimino.

Ningun linter de un archivo resuelve borrados: si ``pkg/util.py`` desaparece y
otro modulo sigue haciendo ``from pkg.util import x``, el reporte estatico no lo
ve y el proyecto queda roto hasta compilar. Estas reglas resuelven el import a
una ruta concreta y lo comparan contra los borrados del diff.

Solo se reporta lo demostrable: una ruta resuelta que esta en la lista de
borrados. Un import dinamico o un paquete Go sin compilar quedan fuera, y el
reporte lo dice en las comprobaciones no verificadas.
"""

from __future__ import annotations

import ast
import os
import posixpath
import re
from pathlib import Path

from lintlib import quality

SKIP = {"node_modules", "target", "build", "dist", ".venv", "vendor", ".gradle", ".git"}
LANGS = {".py", ".java", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
JAVA_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)\s*;")
TS_IMPORT = re.compile(r"""(?:from\s*|import\s*\(\s*|require\s*\(\s*)["'](\.[^"']+)["']""")
TS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".json")


def _normalize(path: str) -> str:
    """Ruta relativa POSIX sin ``./`` ni segmentos redundantes."""
    clean = posixpath.normpath(path.replace("\\", "/"))
    return clean[2:] if clean.startswith("./") else clean


def _names(raw: str) -> list[str]:
    """Nombres importados de una clausula ``from ... import ...``."""
    out = []
    for item in raw.split(","):
        name = item.strip().split(" as ")[0].strip().strip("()")
        if name and name != "*":
            out.append(name)
    return out


def _python_candidates(importer: str, dots: str, module: str, names: str) -> set[str]:
    """Rutas probables del modulo Python que importa una linea."""
    out: set[str] = set()
    module_parts = [part for part in module.split(".") if part]
    if dots:
        base = Path(importer).parent
        for _ in range(len(dots) - 1):
            base = base.parent
        target = base.joinpath(*module_parts)
        out.add(f"{target.as_posix()}.py")
        out.add((target / "__init__.py").as_posix())
        for name in _names(names):
            if module_parts:
                out.add((target / f"{name}.py").as_posix())
            out.add((base / f"{name}.py").as_posix())
            out.add((base / name / "__init__.py").as_posix())
        return out
    for prefix in ("", "src/", "lib/"):
        path = Path(prefix).joinpath(*module_parts).as_posix()
        out.add(f"{path}.py")
        out.add(f"{path}/__init__.py")
        for name in _names(names):
            out.add(f"{path}/{name}.py")
            out.add(f"{path}/{name}/__init__.py")
    return out


def _java_candidates(imported: str) -> str:
    """Sufijo de ruta de una clase Java importada."""
    return imported.replace(".", "/") + ".java"


def _ts_candidates(importer: str, spec: str) -> set[str]:
    """Rutas probables de un import relativo de TypeScript o JavaScript."""
    base = posixpath.normpath(posixpath.join(posixpath.dirname(_normalize(importer)), spec))
    out = {base + ext for ext in TS_EXTS}
    out.update(f"{base}/index{ext}" for ext in TS_EXTS)
    return out


def _violation(relative: str, line: int, gone: str) -> quality.Violation:
    """Referencia a un archivo que el diff elimina."""
    message = f"{gone} ya no existe y {relative} lo sigue importando; actualiza el import"
    return quality.Violation(relative, line, 1, "capas", "import-roto", message, "refcheck", False)


def _python_imports(text: str) -> list[tuple[int, str, int, str]]:
    """Imports reales de un modulo Python: linea, modulo, nivel y nombres.

    Se usa el AST: un ``import`` dentro de un docstring o de un comentario no
    es una dependencia y no puede bloquear.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out: list[tuple[int, str, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend((node.lineno, alias.name, 0, "") for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names = ",".join(alias.name for alias in node.names)
            out.append((node.lineno, node.module or "", node.level, names))
    return out


def _python_file_hits(relative: str, text: str, gone: set[str]) -> list[quality.Violation]:
    """Imports Python del archivo que apuntan a un borrado."""
    out: list[quality.Violation] = []
    for line, module, level, names in _python_imports(text):
        targets = _python_candidates(relative, "." * level, module, names)
        out.extend(_violation(relative, line, target) for target in targets & gone)
    return out


def _java_hits(relative: str, line: int, text: str, gone: set[str]) -> list[quality.Violation]:
    """Imports Java cuyo archivo de origen ya no esta."""
    found = JAVA_IMPORT.match(text)
    if not found:
        return []
    suffix = _java_candidates(found.group(1))
    return [_violation(relative, line, deleted) for deleted in gone if deleted.endswith(suffix)]


def _ts_hits(relative: str, line: int, text: str, gone: set[str]) -> list[quality.Violation]:
    """Imports relativos de TS/JS que apuntan a un borrado."""
    out: list[quality.Violation] = []
    for found in TS_IMPORT.finditer(text):
        targets = _ts_candidates(relative, found.group(1))
        out.extend(_violation(relative, line, target) for target in targets & gone)
    return out


def _files(root: Path) -> list[Path]:
    """Fuentes relevantes, sin carpetas de dependencias."""
    out: list[Path] = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name not in SKIP]
        out.extend(Path(base) / name for name in files if Path(name).suffix in LANGS)
    return out


def broken_references(root: Path, deleted: list[str]) -> list[quality.Violation]:
    """Hallazgos de imports que apuntan a archivos borrados en el diff."""
    gone = {_normalize(path) for path in deleted}
    if not gone:
        return []
    out: list[quality.Violation] = []
    for path in _files(root):
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        if relative.endswith(".py"):
            out.extend(_python_file_hits(relative, text, gone))
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if relative.endswith(".java"):
                out.extend(_java_hits(relative, number, line, gone))
            else:
                out.extend(_ts_hits(relative, number, line, gone))
    return quality.dedupe(out)
