"""Calidad de tests portable para Python, Go, Rust y TypeScript."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from lintlib import quality

SKIP = {
    "node_modules",
    ".git",
    "dist",
    "build",
    "target",
    "vendor",
    ".venv",
    "venv",
    "__pycache__",
    "coverage",
}

TEST_PATTERNS = {
    "python": re.compile(r"^\s*(?:async\s+)?def test_", re.MULTILINE),
    "go": re.compile(r"^func (?:Test|Benchmark|Example)", re.MULTILINE),
    "rust": re.compile(r"#\[(?:[\w:]+::)?test\]"),
    "typescript": re.compile(r"\b(?:it|test)\s*\("),
}

ASSERTIONS = {
    # Una asercion cuenta si es una sentencia real o una llamada de helper:
    # "# assert later" no protege nada.
    "python": re.compile(r"(?m)^\s*assert\b|\bassert[A-Z_]\w*\s*\(|pytest\.raises\("),
    "go": re.compile(r"t\.(?:Error|Fatal|Fail|Errorf|Fatalf)|(?:assert|require)\."),
    "rust": re.compile(r"assert!|assert_eq!|assert_ne!|expect\(|unwrap\("),
    "typescript": re.compile(r"expect\(|assert\(|toThrow|toBe|toEqual"),
}

RUST_INLINE_TESTS = re.compile(r"(?m)^\s*#\[cfg\(test\)\]")
RUST_TEST_MODULE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?mod\s+\w+")


def _skip(relative: str) -> bool:
    """True si la ruta es generada o de dependencias."""
    return bool(set(Path(relative).parts) & SKIP)


def _is_test(language: str, path: Path) -> bool:
    """True si el archivo es un test del lenguaje."""
    name = path.name
    if language == "python":
        return name.startswith("test_") or name.endswith("_test.py")
    if language == "go":
        return name.endswith("_test.go")
    if language == "rust":
        return name.endswith(".rs") and (
            "tests" in path.parts or "#[test]" in path.read_text(encoding="utf-8", errors="replace")
        )
    if language == "typescript":
        return name.endswith((".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx"))
    return False


def _files(root: Path, language: str) -> list[Path]:
    """Archivos de test del lenguaje."""
    found: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file() or _skip(path.relative_to(root).as_posix()):
            continue
        if _is_test(language, path):
            found.append(path)
    return sorted(found)


def _violation(relative: str, rule: str, message: str) -> quality.Violation:
    """Violacion de tests relativa a la raiz del proyecto."""
    return quality.Violation(relative, 1, 1, "tests", rule, message, "test-quality", False)


def _violation_at(relative: str, line: int, rule: str, message: str) -> quality.Violation:
    """Violacion de tests en una linea concreta."""
    return quality.Violation(relative, line, 1, "tests", rule, message, "test-quality", False)


def _line(text: str, position: int) -> int:
    """Linea 1-based de una posicion."""
    return text.count("\n", 0, position) + 1


def _code_only(text: str, language: str) -> str:
    """Quita comentarios y literales, conservando los saltos de linea.

    Una asercion escrita en un comentario o en un string no es evidencia.
    """
    out: list[str] = []
    index = 0
    size = len(text)
    line_comment = "#" if language == "python" else "//"
    while index < size:
        triple = text[index : index + 3]
        if triple in {'"""', "'''"}:
            end = text.find(triple, index + 3)
            end = size if end < 0 else end + 3
            out.append("".join("\n" if char == "\n" else " " for char in text[index:end]))
            index = end
            continue
        if text.startswith(line_comment, index):
            end = text.find("\n", index)
            end = size if end < 0 else end
            out.append(" " * (end - index))
            index = end
            continue
        if language != "python" and text.startswith("/*", index):
            end = text.find("*/", index + 2)
            end = size if end < 0 else end + 2
            out.append("".join("\n" if char == "\n" else " " for char in text[index:end]))
            index = end
            continue
        if text[index] in {'"', "'", "`"}:
            quote = text[index]
            if language == "rust" and quote == "'" and not _rust_char_literal(text, index):
                out.append(quote)
                index += 1
                continue
            end = index + 1
            while end < size and text[end] != quote:
                end += 2 if text[end] == "\\" else 1
            out.append(" ")
            index = min(end, size - 1) + 1
            continue
        out.append(text[index])
        index += 1
    return "".join(out)


def _rust_char_literal(text: str, index: int) -> bool:
    r"""True para 'a' o '\n'; False para vidas y etiquetas como 'queries."""
    following = text[index + 1 : index + 2]
    if following == "\\":
        return True
    return text[index + 2 : index + 3] == "'"


def _block(text: str, open_at: int) -> str:
    """Contenido entre llaves desde la apertura."""
    depth = 0
    for index in range(open_at, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return text[open_at + 1 : index]
    return text[open_at + 1 :]


TS_TEST = re.compile(r"\b(?:it|test)\s*\(")
RUST_TEST = re.compile(r"(?m)#\s*\[\s*(?:[\w:]+::)?test\s*\]")
RUST_ASSERT = re.compile(r"\b(?:prop_)?assert(?:_eq|_ne)?!|should_panic")
RUST_FN = re.compile(r"(?m)^\s*fn\s+([a-z_]\w*)\s*\(")
GO_TEST = re.compile(r"(?m)^func\s+(Test\w+)\s*\(")
GO_FUNC = re.compile(r"(?m)^func\s+([A-Za-z_]\w*)\s*\(")
GO_ASSERTIONS = re.compile(r"t\.(?:Error|Fatal|Fail|Errorf|Fatalf)|(?:assert|require)\.")


def _go_asserting_functions(root: Path) -> set[str]:
    """Funciones Go del proyecto que fallan el test cuando algo no se cumple."""
    helpers: set[str] = set()
    for path in root.rglob("*.go"):
        relative = path.relative_to(root).as_posix()
        if _skip(relative):
            continue
        code = _code_only(path.read_text(encoding="utf-8", errors="replace"), "go")
        for match in GO_FUNC.finditer(code):
            brace = code.find("{", match.end())
            if brace >= 0 and GO_ASSERTIONS.search(_block(code, brace)):
                helpers.add(match.group(1))
    return helpers


def _go_tests_without_assert(text: str, helpers: set[str]) -> list[int]:
    """Lineas de tests Go que no verifican ni por si mismos ni por helper."""
    code = _code_only(text, "go")
    out: list[int] = []
    for match in GO_TEST.finditer(code):
        brace = code.find("{", match.end())
        if brace < 0:
            continue
        body = _block(code, brace)
        if GO_ASSERTIONS.search(body):
            continue
        called = {item.group(1) for item in re.finditer(r"\b([A-Za-z_]\w*)\s*\(", body)}
        if called & helpers or any(name.startswith(("assert", "require")) for name in called):
            continue
        out.append(_line(code, match.start()))
    return out


def _ts_tests_without_assert(text: str) -> list[int]:
    """Lineas de casos TS/React sin expectativa en su propio cuerpo."""
    code = _code_only(text, "typescript")
    out: list[int] = []
    for match in TS_TEST.finditer(code):
        arrow = code.find("=>", match.end())
        brace = code.find("{", arrow) if arrow >= 0 else -1
        if brace < 0:
            continue
        body = _block(code, brace)
        if ASSERTIONS["typescript"].search(body):
            continue
        called = {item.group(1) for item in re.finditer(r"\b([A-Za-z_]\w*)\s*\(", body)}
        if any(name.startswith(("assert", "expect", "verify")) for name in called):
            continue
        out.append(_line(code, match.start()))
    return out


def _rust_tests_without_assert(text: str) -> list[int]:
    """Lineas de tests Rust sin asercion propia ni helper invocado."""
    code = _code_only(text, "rust")
    helpers: set[str] = set()
    for match in RUST_FN.finditer(code):
        brace = code.find("{", match.end())
        if brace >= 0 and RUST_ASSERT.search(_block(code, brace)):
            helpers.add(match.group(1))
    out: list[int] = []
    for match in RUST_TEST.finditer(code):
        brace = code.find("{", match.end())
        if brace < 0:
            continue
        if "should_panic" in code[match.end() : brace]:
            continue
        body = _block(code, brace)
        if RUST_ASSERT.search(body):
            continue
        called = {item.group(1) for item in re.finditer(r"\b([a-z_]\w*)\s*\(", body)}
        if called & helpers:
            continue
        out.append(_line(code, match.start()))
    return out


def _node_names(node: ast.AST) -> str:
    """Nombre completo de una llamada: ``self.assertEqual`` o ``assert_that``."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _node_names(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _raises_assertion(node: ast.Raise) -> bool:
    """True si el raise es un AssertionError (directo o por nombre)."""
    names = {item.id for item in ast.walk(node) if isinstance(item, ast.Name)}
    return any("AssertionError" in name or name.startswith("assert") for name in names)


def _assert_helpers(tree: ast.Module) -> set[str]:
    """Funciones del archivo que fallan cuando la condicion no se cumple."""
    helpers: set[str] = set()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.Assert) or (
                isinstance(child, ast.Raise) and _raises_assertion(child)
            ):
                helpers.add(node.name)
                break
    return helpers


def _walk_test_body(node: ast.AST) -> list[ast.AST]:
    """Nodos del cuerpo del test, sin entrar en funciones o clases anidadas."""
    out: list[ast.AST] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        out.append(child)
        out.extend(_walk_test_body(child))
    return out


def _node_has_assert(node: ast.FunctionDef | ast.AsyncFunctionDef, helpers: set[str]) -> bool:
    """True si el cuerpo del test verifica algo por si mismo."""
    for child in _walk_test_body(node):
        if isinstance(child, ast.Assert):
            return True
        if isinstance(child, ast.Call):
            name = _node_names(child.func)
            if name and (name.startswith("assert") or name.startswith("self.assert")):
                return True
            if name and (name.endswith("raises") or name in helpers):
                return True
    return False


def _python_tests_without_assert(text: str) -> list[int]:
    """Lineas de tests Python sin asercion; cada caso cuenta por separado."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    helpers = _assert_helpers(tree)
    out = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test")
        and not _node_has_assert(node, helpers)
    ]
    return sorted(out)


def _has_assertion(language: str, text: str) -> bool:
    """True si el test verifica algo de verdad.

    En Python se mira el AST: asi una asercion comentada o dentro de un
    docstring no cuenta como evidencia. En el resto de lenguajes se mantiene
    la regla del ecosistema.
    """
    if language == "python":
        return _python_assertion(text)
    return bool(ASSERTIONS[language].search(_code_only(text, language)))


def _python_assertion(text: str) -> bool:
    """Asercion real en Python: sentencia o llamada de helper."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return bool(ASSERTIONS["python"].search(text))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call):
            name = _call_name(node.func)
            if name and (name.startswith("assert") or name.startswith("self.assert")):
                return True
            if name and name.endswith("raises"):
                return True
    return False


def _call_name(node: ast.expr) -> str:
    """Nombre completo de una llamada: ``self.assertEqual`` o ``assert_that``."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _call_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _test_span(language: str, text: str) -> tuple[int, int]:
    """Lineas que ocupa el bloque de tests, o el archivo entero.

    En Rust los tests viven dentro del codigo de produccion, asi que medir el
    archivo entero marca como "test largo" a cualquier modulo con tests
    inline. Se mide desde el ``#[cfg(test)]`` que abre ``mod tests`` hasta el
    final; un helper marcado con ``#[cfg(test)]`` no cuenta como bloque.
    """
    total = text.count("\n") + 1
    if language != "rust":
        return 1, total
    for match in RUST_INLINE_TESTS.finditer(text):
        rest = text[match.end() :].lstrip()
        if RUST_TEST_MODULE.match(rest):
            return text.count("\n", 0, match.start()) + 1, total
    return 1, total


def _file_violations(
    path: Path, root: Path, language: str, helpers: set[str] | None = None
) -> list[quality.Violation]:
    """Tamano, cantidad y aserciones de un archivo de test."""
    relative = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8", errors="replace")
    out: list[quality.Violation] = []
    start, total = _test_span(language, text)
    lines = total - start + 1
    if lines > 400:
        donde = "bloque de tests" if start > 1 else "test"
        out.append(
            _violation(relative, "test-largo", f"{donde} de {lines} lineas; divide por caso")
        )
    code = _code_only(text, language)
    tests = len(TEST_PATTERNS[language].findall(code))
    if tests > 15:
        out.append(
            _violation(
                relative,
                "test-gigante",
                f"test con {tests} casos; divide por responsabilidad",
            )
        )
    missing: list[int] = []
    if language == "python":
        missing = _python_tests_without_assert(text)
    elif language == "go":
        missing = _go_tests_without_assert(text, helpers or set())
    elif language == "typescript":
        missing = _ts_tests_without_assert(text)
    elif language == "rust":
        missing = _rust_tests_without_assert(text)
    elif tests and not ASSERTIONS[language].search(code):
        missing = [1]
    out.extend(
        _violation_at(relative, line, "test-sin-assert", "test sin aserciones") for line in missing
    )
    return out


def analyze(root: Path, language: str) -> list[quality.Violation]:
    """Analiza la calidad de los tests de un proyecto externo."""
    if language not in TEST_PATTERNS:
        return []
    files = _files(root, language)
    if not files:
        return [_violation(".", "sin-tests", "no encontre tests")]
    out: list[quality.Violation] = []
    helpers = _go_asserting_functions(root) if language == "go" else None
    for path in files:
        out.extend(_file_violations(path, root, language, helpers))
    return quality.dedupe(out)
