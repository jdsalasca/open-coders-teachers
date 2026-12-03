"""Criterios de revisión convertidos en reglas deterministas.

Cada hallazgo sigue un caso concreto: qué entra, qué rama se ejecuta, qué
resultado queda y qué prueba distingue el defecto del arreglo. Las reglas que
solo tienen una señal se emiten como sugerencia no bloqueante.

Reglas base (siempre):

- ``exito-falso``: una rama de error termina en el éxito del camino feliz,
  aunque el ``return`` esté fuera del ``catch``.
- ``escritura-sin-outbox``: el mismo método guarda y publica sin un registro
  durable que contenga el evento publicado.
- ``serializacion-variable``: serializa y vuelve a parsear el mismo valor vía
  variable.
- ``assert-subcadena``: un test compara límites numéricos como subcadenas.
- ``assert-findfirst``: un test usa ``findFirst`` sin afirmar la cardinalidad
  de la misma colección en ese test.

Reglas profundas (``--review``):

- ``cache-sin-orden``: una respuesta async escribe estado sin guarda de versión.
- ``fuente-ambigua``: el mismo método lee site del request y del persistido sin
  resolver un site efectivo.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

from lintlib import quality, test_quality

SKIP = {"node_modules", ".git", "dist", "build", "target", "vendor", ".venv", "venv"}
SOURCES = {
    "java": (".java",),
    "python": (".py",),
    "typescript": (".ts", ".tsx", ".js", ".jsx"),
    "go": (".go",),
    "rust": (".rs",),
}
WRITE = re.compile(
    r"(?:\b(?:repository|repo|dao|db|session|entityManager|tx|prisma|knex)\s*\.\s*"
    r"(?:save|saveAll|persist|insert|update|delete|add|commit|exec|execContext|query)\s*\()"
    r"|\.\s*save(?:All)?\s*\(",
    re.IGNORECASE,
)
PUBLISH = re.compile(
    r"\.\s*(?:publish|emit|produce|dispatch)\s*\(\s*([^()]*)\)",
    re.IGNORECASE,
)
IDEMPOTENCY = re.compile(r"(?i)idempoten")
ENDPOINTS = {
    "java": re.compile(r"@(?:Post|Put|Patch)Mapping\b"),
    "typescript": re.compile(r"\b(?:router|app)\.(?:post|put|patch)\s*\("),
    "python": re.compile(r"@(?:app|router)\.(?:post|put|patch)\b"),
    "go": re.compile(
        r"http\.Method(?:Post|Put|Patch)|"
        r"r\.Method\s*==\s*http\.Method(?:Post|Put|Patch)"
    ),
}
GO_SUCCESS = re.compile(r"http\.Status(?:Created|OK|NoContent)|WriteHeader\s*\(\s*http\.Status")
OUTBOX_CALL = re.compile(
    r"(?i)\b(?P<name>\w*(?:outbox|eventstore|saveevent)\w*)\b"
    r"(?:\s*\.\s*\w+)?\s*\((?P<args>[^()]*)\)"
)
SUCCESS = re.compile(
    r"return\s+(?:true|True)\b|return\s+2\d\d\b|return\s+\{[^}]*\bok\b[^}]*[Tt]rue|"
    r"ResponseEntity\s*\.\s*ok|status\s*\(\s*2\d\d\s*\)|HttpStatus\s*\.\s*OK|"
    r"sendStatus\s*\(\s*2\d\d\s*\)|return\s+Ok\s*\("
)
THROW = re.compile(
    r"\bthrow\b|\braise\b|return\s+Err\s*\(|return\b[^\n;]*\berr\b|fmt\.Errorf|"
    r"\bpanic\s*\(|\blog\.Fatal|\bos\.Exit"
)
PY_SUCCESS = (
    "return True",
    "return 200",
    "return 201",
    "return 204",
    'return {"ok": True}',
)
FUNCTION_START = {
    "java": re.compile(
        r"(?m)^\s*(?:@\w+(?:\([^)]*\))?\s*)*"
        r"(?:(?:public|private|protected|static|final|synchronized|abstract)\s+)*"
        r"[\w<>\[\], .?]+\s+\w+\s*\([^;{}]*\)\s*(?:throws [\w., ]+)?\{"
    ),
    "typescript": re.compile(
        r"(?m)^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+\w+\s*\([^)]*\)[^{]*\{"
        r"|^\s*(?!(?:if|for|while|switch|catch|return|new|throw|else|do|try)\b)"
        r"(?:(?:public|private|protected|static|readonly|async|get|set)\s+)*"
        r"\w+\s*\([^)]*\)\s*(?::\s*[^{]+)?\{"
        r"|^\s*(?:export\s+)?(?:const|let|var)\s+\w+\s*=\s*(?:async\s*)?"
        r"(?:\([^)]*\)|\w+)\s*=>\s*\{"
    ),
    "go": re.compile(r"(?m)^func\s+(?:\([^)]*\)\s*)?\w+\s*\("),
    "rust": re.compile(r"(?m)^\s*(?:pub\s+)?fn\s+\w+\s*[<(]"),
}
TEST_CALL = re.compile(
    r"(?:it|test)\s*\(\s*[\"'`][^\"'`]*[\"'`]\s*,\s*(?:async\s*)?"
    r"(?:\([^)]*\)|\w+)\s*=>\s*\{"
)
TEST_FUNCTION = re.compile(
    r"(?m)^\s*(?:export\s+)?(?:async\s+)?function\s+(test\w*)\s*\([^)]*\)[^{]*\{"
)
TEST_METHOD = re.compile(r"@Test\b[^{;]*\{")


@dataclass(frozen=True)
class Finding:
    """Hallazgo de revisión con la evidencia del caso concreto."""

    rule: str
    line: int
    message: str
    evidence: tuple[tuple[str, str], ...]
    blocking: bool = True


def _line(text: str, position: int) -> int:
    """Linea 1-based de una posicion."""
    return text.count("\n", 0, position) + 1


def _block_span(text: str, open_at: int) -> tuple[str, int]:
    """Contenido entre llaves y posicion siguiente al cierre."""
    depth = 0
    for index in range(open_at, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return text[open_at + 1 : index], index + 1
    return text[open_at + 1 :], len(text)


def _tokens(expression: str) -> set[str]:
    """Identificadores de una expresion, sin palabras vacias."""
    ignored = {"new", "this", "self", "await", "return"}
    return {token for token in re.findall(r"[A-Za-z_]\w*", expression) if token not in ignored}


def _violation(relative: str, finding: Finding) -> quality.Violation:
    """Convierte un hallazgo en la violacion del reporte."""
    return quality.Violation(
        relative,
        finding.line,
        1,
        "calidad",
        finding.rule,
        finding.message,
        "review",
        False,
        evidence=finding.evidence,
        blocking=finding.blocking,
    )


def _files(root: Path, language: str) -> list[Path]:
    """Fuentes del lenguaje, con tests incluidos."""
    suffixes = SOURCES.get(language, ())
    found: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if set(path.relative_to(root).parts) & SKIP:
            continue
        found.append(path)
    return sorted(found)


def _python_body(node: ast.FunctionDef | ast.AsyncFunctionDef, lines: list[str]) -> str:
    """Cuerpo de una funcion Python, desde su primera sentencia."""
    start = node.body[0].lineno - 1 if node.body else node.lineno - 1
    end = node.body[-1].end_lineno or node.lineno if node.body else node.lineno
    return "\n".join(lines[start:end])


def _python_bodies(text: str) -> list[tuple[int, str]]:
    """Cuerpos de funciones Python con su linea inicial."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    lines = text.splitlines()
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = node.body[0].lineno if node.body else node.lineno
            out.append((start, _python_body(node, lines)))
    return out


def _brace_bodies(text: str, language: str) -> list[tuple[int, str, int]]:
    """Cuerpos de funciones con llaves: linea inicial, cuerpo y offset."""
    pattern = FUNCTION_START.get(language)
    if pattern is None:
        return []
    out: list[tuple[int, str, int]] = []
    for match in pattern.finditer(text):
        brace = text.find("{", match.start())
        if brace < 0:
            continue
        body, _ = _block_span(text, brace)
        out.append((_line(text, match.start()), body, brace + 1))
    return out


def _bodies(text: str, language: str) -> list[tuple[int, str, int | None]]:
    """Cuerpos de funciones con su linea y offset en el archivo."""
    if language == "python":
        return [(line, body, None) for line, body in _python_bodies(text)]
    return [(line, body, offset) for line, body, offset in _brace_bodies(text, language)]


def _position_line(text: str, body_info: tuple[int, str, int | None], position: int) -> int:
    """Linea absoluta de una posicion dentro de un cuerpo."""
    start_line, body, offset = body_info
    if offset is None:
        return start_line + body.count("\n", 0, position)
    return _line(text, offset + position)


def _code(body: str, language: str) -> str:
    """Cuerpo sin comentarios ni literales, con las mismas posiciones."""
    return test_quality._code_only(body, language)


def _walk_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ast.AST]:
    """Nodos de una funcion sin entrar en funciones anidadas."""
    out: list[ast.AST] = []
    stack: list[ast.AST] = list(node.body)
    while stack:
        current = stack.pop()
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        out.append(current)
        stack.extend(ast.iter_child_nodes(current))
    return out


def _python_success(value: ast.AST | None) -> bool:
    """True si el valor es el exito del camino feliz."""
    if isinstance(value, ast.Constant):
        literal = value.value
        if literal is True:
            return True
        if isinstance(literal, int) and 200 <= literal < 300:
            return True
        return bool(isinstance(literal, str) and literal.lower() == "ok")
    if isinstance(value, ast.Dict):
        return any(
            isinstance(key, ast.Constant)
            and str(key.value).lower() == "ok"
            and isinstance(item, ast.Constant)
            and bool(item.value)
            for key, item in zip(value.keys, value.values, strict=False)
        )
    return False


def _python_terminating_stmt(stmt: ast.stmt) -> bool:
    """True si una sentencia corta por si sola el camino feliz."""
    if isinstance(stmt, (ast.Raise, ast.Return)):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        return ast.unparse(stmt.value.func) in {"sys.exit", "os._exit"}
    if isinstance(stmt, ast.If):
        return bool(
            stmt.orelse and _python_terminates(stmt.body) and _python_terminates(stmt.orelse)
        )
    if isinstance(stmt, ast.With):
        return _python_terminates(stmt.body)
    if isinstance(stmt, ast.Try):
        return bool(stmt.finalbody and _python_terminates(stmt.finalbody))
    return False


def _python_terminates(stmts: list[ast.stmt]) -> bool:
    """True si todas las salidas de la rama cortan el camino feliz.

    Un ``if strict: raise`` no alcanza: con ``strict=False`` la rama sigue y
    puede llegar al ``return True``. Solo cuenta un ``if`` con ambas ramas
    terminantes.
    """
    return any(_python_terminating_stmt(stmt) for stmt in stmts)


def _python_call(node: ast.Try) -> str:
    """Nombre legible de la primera llamada del try."""
    for stmt in node.body:
        for child in ast.walk(stmt):
            if isinstance(child, ast.Call):
                return ast.unparse(child.func)
    return "la operacion"


def _python_handler(
    attempt: ast.Try,
    handler: ast.ExceptHandler,
    returns: list[ast.Return],
) -> Finding | None:
    """Hallazgo de un except que termina en exito."""
    inside = [item for item in ast.walk(handler) if isinstance(item, ast.Return)]
    success = next(
        (item for item in inside if _python_success(item.value)),
        None,
    )
    if success is not None:
        return _false_success_finding(
            success.lineno,
            attempt.lineno,
            _python_call(attempt),
            "dentro del except",
        )
    if _python_terminates(handler.body):
        return None
    after = next(
        (
            item
            for item in returns
            if item.lineno > (attempt.end_lineno or attempt.lineno) and _python_success(item.value)
        ),
        None,
    )
    if after is None:
        return None
    return _false_success_finding(
        after.lineno,
        attempt.lineno,
        _python_call(attempt),
        "despues del except",
    )


def _python_false(text: str, _language: str) -> list[Finding]:
    """Ramas except que terminan en exito, dentro o fuera del except."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = _walk_function(node)
        returns = [item for item in nodes if isinstance(item, ast.Return) and item.lineno]
        for attempt in (item for item in nodes if isinstance(item, ast.Try)):
            inside_try = {id(item) for item in ast.walk(attempt)}
            outside = [item for item in returns if id(item) not in inside_try]
            for handler in attempt.handlers:
                finding = _python_handler(attempt, handler, outside)
                if finding is not None:
                    out.append(finding)
    return out


def _false_success_finding(
    return_line: int,
    try_line: int,
    call: str,
    where: str,
) -> Finding:
    """Hallazgo de exito falso con evidencia completa."""
    return Finding(
        "exito-falso",
        return_line,
        f"la rama de error registra el fallo y termina en exito {where}; "
        "propaga el error o completa la operacion",
        (
            ("entrada", f"fallo de {call} en la linea {try_line}"),
            ("condicion", "la excepcion se captura y no se propaga"),
            ("actual", f"la funcion devuelve exito en la linea {return_line}"),
            ("esperado", "propagar el error o devolver un resultado fallido"),
            ("impacto", "la persona ve exito aunque la operacion no se completo"),
            ("prueba", f"hace fallar {call} y afirma que la funcion devuelve error"),
        ),
    )


def _brace_false(text: str, language: str) -> list[Finding]:
    """Catch de Java/TS que registra y deja seguir hasta un exito."""
    out: list[Finding] = []
    for _, body, offset in _brace_bodies(text, language):
        code = _code(body, language)
        for attempt in re.finditer(r"\btry\s*\{", code):
            try_body, try_end = _block_span(code, attempt.end() - 1)
            if not re.search(r"\w+\s*\(", try_body):
                continue
            catch = re.search(r"\bcatch\s*(?:\([^)]*\))?\s*\{", code[try_end:])
            if catch is None:
                continue
            catch_start = try_end + catch.start()
            catch_body, catch_end = _block_span(code, try_end + catch.end() - 1)
            success = SUCCESS.search(catch_body)
            if success is not None and not THROW.search(catch_body):
                out.append(
                    _false_success_finding(
                        _line(text, offset + catch_start + success.start()),
                        _line(text, offset + attempt.start()),
                        "la operacion del try",
                        "dentro del catch",
                    )
                )
                continue
            if THROW.search(catch_body) or re.search(r"\breturn\b", catch_body):
                continue
            after = SUCCESS.search(code[catch_end:])
            if after is None:
                continue
            out.append(
                _false_success_finding(
                    _line(text, offset + catch_end + after.start()),
                    _line(text, offset + attempt.start()),
                    "la operacion del try",
                    "despues del catch",
                )
            )
    return out


GO_FUNC = re.compile(
    r"func\s+(?:\([^)]*\)\s*)?\w+\s*\([^)]*\)\s*"
    r"(?:\(([^)]*)\)|(\w+))\s*\{"
)


def _go_single_error(text: str, offset: int) -> bool:
    """True si la funcion devuelve solo error, no una tupla con estado."""
    matches = list(GO_FUNC.finditer(text[:offset]))
    if not matches:
        return False
    returns = (matches[-1].group(1) or matches[-1].group(2) or "").strip()
    if "," in returns:
        return False
    return returns == "error" or returns.endswith(" error")


def _go_false(text: str, _language: str) -> list[Finding]:
    """If err != nil que no propaga y termina en exito."""
    out: list[Finding] = []
    for _, body, offset in _brace_bodies(text, "go"):
        code = _code(body, "go")
        single_error = _go_single_error(text, offset)
        for match in re.finditer(r"if\s+(?:[^;{]*;\s*)?err\s*!=\s*nil\s*\{", code):
            error_body, error_end = _block_span(code, match.end() - 1)
            if not single_error or not error_body.strip() or THROW.search(error_body):
                continue
            success = re.search(r"\breturn\s+nil\b", error_body)
            if success is not None:
                out.append(
                    _false_success_finding(
                        _line(text, offset + match.end() + success.start()),
                        _line(text, offset + match.start()),
                        "la operacion que devolvio err",
                        "dentro del if err",
                    )
                )
                continue
            after = re.search(r"\breturn\s+nil\b", code[error_end:])
            if after is None:
                continue
            out.append(
                _false_success_finding(
                    _line(text, offset + error_end + after.start()),
                    _line(text, offset + match.start()),
                    "la operacion que devolvio err",
                    "despues del if err",
                )
            )
    return out


def _rust_false(text: str, _language: str) -> list[Finding]:
    """Err convertido en Ok."""
    out: list[Finding] = []
    for match in re.finditer(r"Err\s*\([^)]*\)\s*=>\s*\{", text):
        body, _ = _block_span(text, match.end() - 1)
        if not re.search(r"\bOk\s*\(", body) or THROW.search(body):
            continue
        out.append(
            _false_success_finding(
                _line(text, match.start()),
                _line(text, match.start()),
                "la operacion que devolvio Err",
                "en la rama Err",
            )
        )
    return out


FALSE_SUCCESS = {
    "python": _python_false,
    "go": _go_false,
    "rust": _rust_false,
    "java": _brace_false,
    "typescript": _brace_false,
}


def _false_success(text: str, language: str) -> list[Finding]:
    """Ramas de error que terminan en el exito del camino feliz."""
    checker = FALSE_SUCCESS.get(language)
    if checker is None:
        return []
    return checker(text, language)


def _brace_depth(code: str, position: int) -> int:
    """Profundidad de llaves en una posicion."""
    depth = 0
    for char in code[:position]:
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
    return depth


def _outbox_status(code: str, publish_start: int, event: str) -> str:
    """covered, conditional o missing: alcance del registro durable."""
    tokens = _tokens(event)
    if not tokens:
        return "missing"
    depth = _brace_depth(code, publish_start)
    conditional = False
    for record in OUTBOX_CALL.finditer(code[:publish_start]):
        if not tokens & _tokens(record.group("args")):
            continue
        if _brace_depth(code, record.start()) <= depth:
            return "covered"
        conditional = True
    return "conditional" if conditional else "missing"


@dataclass
class _EffectState:
    """Efectos posibles y garantizados en un punto del flujo."""

    writes: bool = False
    outbox: frozenset[frozenset[str]] = frozenset()

    def copy(self) -> _EffectState:
        """Copia independiente para una rama."""
        return _EffectState(self.writes, self.outbox)

    def merge(self, other: _EffectState) -> _EffectState:
        """Une dos ramas: escritura posible, outbox garantizado."""
        return _EffectState(
            self.writes or other.writes,
            self.outbox & other.outbox,
        )


def _call_name(call: ast.Call) -> str:
    """Nombre de la funcion invocada."""
    return ast.unparse(call.func)


def _call_tokens(call: ast.Call) -> frozenset[str]:
    """Identificadores del primer argumento de una llamada."""
    if not call.args:
        return frozenset()
    return frozenset(_tokens(ast.unparse(call.args[0])))


def _effect_call(call: ast.Call, state: _EffectState, out: list[tuple[int, str]]) -> None:
    """Actualiza el estado con una llamada o registra un publish sin outbox."""
    name = _call_name(call)
    tokens = _call_tokens(call)
    if re.search(r"(?i)outbox|eventstore|saveevent", name):
        if tokens:
            state.outbox = state.outbox | {tokens}
        return
    if re.search(
        r"(?:\b(?:repository|repo|dao|db|session|entityManager|tx|prisma|knex)\s*\.\s*"
        r"(?:save|saveAll|persist|insert|update|delete|add|commit|exec|execContext|query))"
        r"|\bsave(?:All)?\s*$",
        name,
    ):
        state.writes = True
        return
    if (
        re.search(r"\.(?:publish|emit|produce|dispatch)$", name)
        and state.writes
        and not any(tokens & recorded for recorded in state.outbox)
    ):
        event = ast.unparse(call.args[0]) if call.args else ""
        out.append((call.lineno, event))


def _scan_if(stmt: ast.If, state: _EffectState, out: list[tuple[int, str]]) -> None:
    """Ramifica el estado y lo une al final del if."""
    body = state.copy()
    _scan_effects(stmt.body, body, out)
    other = state.copy()
    _scan_effects(stmt.orelse, other, out)
    state.writes = body.writes or other.writes
    state.outbox = body.outbox & other.outbox


def _merge_paths(states: list[_EffectState]) -> _EffectState:
    """Une caminos que continuan: escritura posible, outbox garantizado."""
    if not states:
        return _EffectState()
    return _EffectState(
        any(item.writes for item in states),
        frozenset.intersection(*(item.outbox for item in states)),
    )


def _scan_try(stmt: ast.Try, state: _EffectState, out: list[tuple[int, str]]) -> None:
    """Sigue cada rama del try y el finally que siempre corre."""
    body = state.copy()
    _scan_effects(stmt.body, body, out)
    normal = body.copy()
    _scan_effects(stmt.orelse, normal, out)
    paths: list[_EffectState] = []
    if not _python_terminates(stmt.body):
        paths.append(normal)
    for handler in stmt.handlers:
        branch = state.copy()
        _scan_effects(handler.body, branch, out)
        if not _python_terminates(handler.body):
            paths.append(branch)
    merged = _merge_paths(paths)
    final = merged.copy()
    _scan_effects(stmt.finalbody, final, out)
    state.writes = final.writes
    state.outbox = final.outbox


def _scan_loop(stmt: ast.stmt, state: _EffectState, out: list[tuple[int, str]]) -> None:
    """Un loop puede no ejecutarse: escritura posible, outbox no garantizado."""
    body = state.copy()
    _scan_effects(getattr(stmt, "body", []), body, out)
    _scan_effects(getattr(stmt, "orelse", []), state.copy(), out)
    state.writes = state.writes or body.writes


def _scan_stmt(stmt: ast.stmt, state: _EffectState, out: list[tuple[int, str]]) -> None:
    """Procesa una sentencia y actualiza el estado de efectos."""
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return
    if isinstance(stmt, ast.If):
        _scan_if(stmt, state, out)
    elif isinstance(stmt, ast.Try):
        _scan_try(stmt, state, out)
    elif isinstance(stmt, ast.With):
        body = state.copy()
        _scan_effects(stmt.body, body, out)
        state.writes = body.writes
        state.outbox = body.outbox
    elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        _scan_loop(stmt, state, out)
    else:
        for child in ast.walk(stmt):
            if isinstance(child, ast.Call):
                _effect_call(child, state, out)


def _scan_effects(stmts: list[ast.stmt], state: _EffectState, out: list[tuple[int, str]]) -> None:
    """Recorre sentencias y conserva el estado que garantiza cada efecto."""
    for stmt in stmts:
        _scan_stmt(stmt, state, out)
        if isinstance(stmt, ast.Return):
            return


def _python_outbox_findings(text: str) -> list[Finding]:
    """Outbox por camino: cubre el evento en todos los caminos que publican."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        functions = [child for child in ast.walk(node) if isinstance(child, ast.Call)]
        if not any(
            re.search(
                r"(?:\b(?:repository|repo|dao|db|session|entityManager|tx|prisma|knex)\s*\.\s*"
                r"(?:save|saveAll|persist|insert|update|delete|add|commit|exec|execContext|query))"
                r"|\bsave(?:All)?\s*$",
                _call_name(call),
            )
            for call in functions
        ):
            continue
        _scan_effects(node.body, _EffectState(), out)
    return [
        Finding(
            "escritura-sin-outbox",
            line,
            "guarda y publica sin un registro durable del mismo evento; "
            "si la publicacion falla, el efecto se pierde",
            (
                ("entrada", f"escritura previa y evento {event or 'publicado'}"),
                ("condicion", "la publicacion falla o se reintenta"),
                (
                    "actual",
                    "no hay un registro durable que contenga el evento "
                    "en todos los caminos que publican",
                ),
                (
                    "esperado",
                    "guardar el evento en el outbox dentro de la "
                    "misma transaccion y publicarlo desde ahi",
                ),
                ("impacto", "la escritura queda aplicada y el evento se pierde"),
                (
                    "prueba",
                    "hace fallar la publicacion y afirma que el evento "
                    "queda pendiente en el outbox",
                ),
            ),
        )
        for line, event in dict.fromkeys(out)
    ]


def _write_without_outbox(text: str, language: str) -> list[Finding]:
    """Guardar y publicar sin registrar el mismo evento de forma durable."""
    if language == "python":
        return _python_outbox_findings(text)
    out: list[Finding] = []
    for start, body, offset in _bodies(text, language):
        code = _code(body, language)
        write = WRITE.search(code)
        if write is None:
            continue
        write_line = _position_line(text, (start, body, offset), write.start())
        for publish in PUBLISH.finditer(code):
            if publish.start() < write.start():
                continue
            event = publish.group(1).strip()
            status = _outbox_status(code, publish.start(), event)
            if status == "covered":
                continue
            conditional = status == "conditional"
            out.append(
                Finding(
                    "escritura-sin-outbox",
                    _position_line(text, (start, body, offset), publish.start()),
                    "revisa si el outbox cubre todos los caminos que publican; "
                    "no se puede demostrar el alcance transaccional"
                    if conditional
                    else "guarda y publica sin un registro durable del mismo evento; "
                    "si la publicacion falla, el efecto se pierde",
                    (
                        (
                            "entrada",
                            f"escritura en la linea {write_line} y evento {event or 'publicado'}",
                        ),
                        ("condicion", "la publicacion falla o se reintenta"),
                        (
                            "actual",
                            "el outbox aparece en una rama, no en todos los caminos que publican"
                            if conditional
                            else "no hay un registro durable que contenga "
                            "el evento antes de publicarlo",
                        ),
                        (
                            "esperado",
                            "guardar el evento en el outbox dentro de la "
                            "misma transaccion y publicarlo desde ahi",
                        ),
                        ("impacto", "la escritura queda aplicada y el evento se pierde"),
                        (
                            "prueba",
                            "hace fallar la publicacion y afirma que el "
                            "evento queda pendiente en el outbox",
                        ),
                    ),
                    blocking=not conditional,
                )
            )
    return out


SERIALIZE = {
    "python": (
        re.compile(r"(\w+)\s*=\s*json\s*\.\s*dumps\s*\("),
        re.compile(r"json\s*\.\s*loads\s*\(\s*(\w+)\s*\)"),
    ),
    "typescript": (
        re.compile(r"(?:const|let|var)\s+(\w+)\s*=\s*JSON\s*\.\s*stringify\s*\("),
        re.compile(r"JSON\s*\.\s*parse\s*\(\s*(\w+)\s*\)"),
    ),
    "java": (
        re.compile(r"(?:String|var)\s+(\w+)\s*=\s*[\w.]+\s*\.\s*writeValueAsString\s*\("),
        re.compile(r"\b\w+\s*\.\s*readValue\s*\(\s*(\w+)\s*,"),
    ),
    "go": (
        re.compile(r"(\w+)\s*,\s*\w*\s*:?=\s*json\s*\.\s*Marshal\s*\("),
        re.compile(r"json\s*\.\s*Unmarshal\s*\(\s*(\w+)\s*,"),
    ),
    "rust": (
        re.compile(r"let\s+(\w+)\s*=\s*serde_json\s*::\s*to_string\s*\("),
        re.compile(r"from_str\s*\(\s*&?\s*(\w+)\s*\)"),
    ),
}


def _roundtrip_variable(text: str, language: str) -> list[Finding]:
    """Serializar a variable y parsear la misma variable."""
    pair = SERIALIZE.get(language)
    if pair is None:
        return []
    serialize, parse = pair
    assigned = {match.group(1) for match in serialize.finditer(text)}
    return [
        Finding(
            "serializacion-variable",
            _line(text, match.start()),
            "serializa y vuelve a parsear el mismo valor via variable; usa la conversion directa",
            (
                ("entrada", f"variable {match.group(1)} serializada antes"),
                ("condicion", "el valor se vuelve a leer en la misma funcion"),
                ("actual", "una copia intermedia agrega trabajo y puede cambiar tipos"),
                ("esperado", "convertir directamente sin la ida y vuelta"),
                ("impacto", "mas trabajo y una diferencia silenciosa de tipos"),
                ("prueba", "afirma la conversion directa y que no se serializa dos veces"),
            ),
            blocking=False,
        )
        for match in parse.finditer(text)
        if match.group(1) in assigned
    ]


def _collection_assertion(scope: str, receiver: str) -> str:
    """exact, weak o none: qué afirma el test sobre la colección."""
    name = re.escape(receiver)
    exact = (
        rf"assertEquals\s*\(\s*(?:List|Set|Arrays)\.of\([^)]*\)\s*,\s*{name}\b",
        rf"assertEquals\s*\(\s*{name}\s*,\s*(?:List|Set|Arrays)\.of",
        rf"assertEquals\s*\(\s*[A-Za-z_]\w*\s*,\s*{name}\s*\)",
        rf"assertIterableEquals\s*\([^)]*,\s*{name}\b",
        rf"assertThat\s*\(\s*{name}\s*\)\s*\.\s*"
        rf"(?:hasSize|containsExactly|containsExactlyInAnyOrder|hasSameSizeAs)\s*\(",
        rf"assertEquals\s*\(\s*\d+\s*,\s*{name}\s*\.\s*size\s*\(\s*\)\s*\)",
        rf"assert\w*\s*\(\s*{name}\s*\.\s*size\s*\(\s*\)\s*,\s*\d+",
        rf"assert\s+len\s*\(\s*{name}\s*\)\s*==\s*\d+",
        rf"assert\s+{name}\s*\.\s*size\s*\(\s*\)\s*==\s*\d+",
        rf"assert\w*\s*\(\s*len\s*\(\s*{name}\s*\)\s*,\s*\d+",
        rf"expect\s*\(\s*{name}\s*\)\s*\.\s*toHaveLength\s*\(\s*\d+\s*\)",
    )
    if any(re.search(pattern, scope) for pattern in exact):
        return "exact"
    weak = (
        rf"assertThat\s*\(\s*{name}\s*\)\s*\.\s*isNotEmpty\b",
        rf"assertFalse\s*\(\s*{name}\s*\.\s*isEmpty\s*\(\s*\)\s*\)",
        rf"assertTrue\s*\(\s*!\s*{name}\s*\.\s*isEmpty\s*\(\s*\)\s*\)",
        rf"assert\w*\s*\(\s*{name}\s*\.\s*size\s*\(\s*\)\s*>\s*0",
        rf"assertTrue\s*\(\s*!\s*{name}\s*\.",
    )
    if any(re.search(pattern, scope) for pattern in weak):
        return "weak"
    return "none"


def _any_collection_assertion(scope: str) -> str:
    """exact, weak o none sin un receptor identificable."""
    if re.search(
        r"hasSize|containsExactly|toHaveLength|assertIterableEquals|"
        r"assertEquals\s*\(\s*\d+\s*,\s*\w+\s*\.\s*size\s*\(|"
        r"assert\s+len\s*\([^)]*\)\s*==\s*\d+",
        scope,
    ):
        return "exact"
    if re.search(r"isNotEmpty|isEmpty\s*\(\s*\)|size\s*\(\s*\)\s*>\s*0", scope):
        return "weak"
    return "none"


def _python_test_scopes(text: str) -> list[tuple[int, str]]:
    """Tests Python por separado."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [(1, text)]
    lines = text.splitlines()
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test"
        ):
            start = node.body[0].lineno if node.body else node.lineno
            out.append((start, _python_body(node, lines)))
    return out or [(1, text)]


def _block_test_scopes(text: str, patterns: tuple[re.Pattern[str], ...]) -> list[tuple[int, str]]:
    """Tests con llaves por separado."""
    out: list[tuple[int, str]] = []
    for pattern in patterns:
        for match in pattern.finditer(text):
            body, _ = _block_span(text, match.end() - 1)
            out.append((_line(text, match.start()), body))
    return out or [(1, text)]


def _test_scopes(text: str, language: str) -> list[tuple[int, str]]:
    """Cada test por separado: una asercion de otro test no cuenta."""
    if language == "python":
        return _python_test_scopes(text)
    if language == "typescript":
        return _block_test_scopes(text, (TEST_CALL, TEST_FUNCTION))
    if language == "java":
        return _block_test_scopes(text, (TEST_METHOD,))
    return [(1, text)]


def _substring_finding(start: int, scope: str, match: re.Match[str]) -> Finding:
    """Hallazgo de una comparacion numerica por subcadena."""
    return Finding(
        "assert-subcadena",
        start + scope.count("\n", 0, match.start()),
        "compara limites exactos, no una subcadena numerica",
        (
            ("entrada", "un mensaje con limites, por ejemplo 125-1400"),
            ("condicion", "el test busca 25 o 140 como subcadena"),
            ("actual", "125-1400 satisface ambas busquedas"),
            ("esperado", "afirmar el limite exacto o el rango completo"),
            ("impacto", "un valor incorrecto pasa el test"),
            ("prueba", "afirma el mensaje exacto y falla con 125-1400"),
        ),
    )


def _findfirst_finding(start: int, scope: str, match: re.Match[str]) -> Finding | None:
    """Hallazgo de findFirst sin cardinalidad en el mismo test."""
    receiver = match.group(1)
    assertion = _collection_assertion(scope, receiver)
    if assertion == "exact":
        return None
    return Finding(
        "assert-findfirst",
        start + scope.count("\n", 0, match.start()),
        "el test solo afirma que la coleccion no esta vacia; si el contrato "
        "exige un unico elemento, afirma la cardinalidad exacta"
        if assertion == "weak"
        else "findFirst puede aceptar un duplicado; afirma la cardinalidad "
        "de la misma coleccion en este test",
        (
            ("entrada", f"la coleccion {receiver}"),
            ("condicion", "findFirst devuelve el primero aunque existan el nuevo y el legacy"),
            ("actual", f"el test no afirma el tamano exacto de {receiver}"),
            ("esperado", f"afirmar que {receiver} tiene exactamente un elemento"),
            ("impacto", "un duplicado pasa el test y el comportamiento queda ambiguo"),
            ("prueba", f"agrega un duplicado y afirma {receiver}.size() == 1"),
        ),
        blocking=assertion == "none",
    )


def _weak_asserts(text: str, language: str) -> list[Finding]:
    """Tests con subcadenas numericas o findFirst sin cardinalidad."""
    out: list[Finding] = []
    for start, scope in _test_scopes(text, language):
        code = _code(scope, language)
        patterns = (
            r"assert[^\n]*[\"']\d+[\"'][^\n]*\bin\b|"
            r"assertIn\s*\(\s*[\"']\d+[\"']|"
            r"contains\s*\(\s*[\"']\d+[\"']\s*\)|"
            r"toContain\s*\(\s*[\"']\d+[\"']\s*\)"
        )
        if language == "go":
            patterns += (
                r"|(?:assert|require)\.Contains\s*\([^)]*[\"']\d+[\"']"
                r"|strings\.Contains\s*\([^)]*[\"']\d+[\"']"
            )
        if language == "rust":
            patterns += r"|\.contains\s*\(\s*[\"']\d+[\"']\s*\)"
        out.extend(
            _substring_finding(start, scope, match) for match in re.finditer(patterns, scope)
        )
        matches = list(re.finditer(r"(\w+)\s*\.\s*findFirst\s*\(", code))
        out.extend(
            finding
            for match in matches
            if (finding := _findfirst_finding(start, code, match)) is not None
        )
        if not matches and ".findFirst(" in code:
            assertion = _any_collection_assertion(code)
            if assertion == "exact":
                continue
            position = code.index(".findFirst(")
            out.append(
                Finding(
                    "assert-findfirst",
                    start + code.count("\n", 0, position),
                    "el test solo afirma que la coleccion no esta vacia; si el "
                    "contrato exige un unico elemento, afirma la cardinalidad exacta"
                    if assertion == "weak"
                    else "findFirst puede aceptar un duplicado; afirma la "
                    "cardinalidad de la misma coleccion en este test",
                    (
                        ("entrada", "una coleccion encadenada antes de findFirst"),
                        (
                            "condicion",
                            "findFirst devuelve el primero aunque existan el nuevo y el legacy",
                        ),
                        ("actual", "el test no afirma la cardinalidad"),
                        ("esperado", "afirmar que la coleccion tiene exactamente un elemento"),
                        ("impacto", "un duplicado pasa el test"),
                        ("prueba", "agrega un duplicado y afirma el tamano exacto"),
                    ),
                    blocking=assertion == "none",
                )
            )
    return out


def _cache_order(text: str, language: str) -> list[Finding]:
    """Respuesta async que escribe estado sin guarda de version."""
    if language not in {"java", "typescript"}:
        return []
    out: list[Finding] = []
    for match in re.finditer(r"(?:\.then\s*\(|\.subscribe\s*\(|onSuccess\s*\()", text):
        brace = text.find("{", match.end())
        if brace < 0:
            continue
        body, _ = _block_span(text, brace)
        writes = re.search(r"\b(?:cache|state)\s*\.\s*(?:put|set)\s*\(|\bstate\s*=", body)
        guarded = re.search(
            r"\b(?:version|sequence|compareAndSet|isLatest|requestId|token)\b",
            body,
            re.IGNORECASE,
        )
        if writes and not guarded:
            out.append(
                Finding(
                    "cache-sin-orden",
                    _line(text, match.start()),
                    "una respuesta async escribe estado sin guarda de version; "
                    "una respuesta vieja puede ganar",
                    (
                        ("senal", "la respuesta escribe cache o estado"),
                        ("falta", "version, secuencia o comparacion antes de escribir"),
                        (
                            "prueba",
                            "pausa la respuesta vieja, publica la nueva y "
                            "libera la vieja; afirma el valor nuevo",
                        ),
                    ),
                    blocking=False,
                )
            )
    return out


def _ambiguous_site(text: str, language: str) -> list[Finding]:
    """Site del request y del persistido sin site efectivo."""
    if language not in {"java", "typescript"}:
        return []
    reads_request = re.search(r"(?:request|req)\s*\.\s*getSiteId\s*\(", text)
    reads_persisted = re.search(r"(?:persisted|stored|saved)\s*\.\s*getSiteId\s*\(", text)
    if not reads_request or not reads_persisted:
        return []
    if re.search(r"\beffectiveSite\w*\b", text, re.IGNORECASE):
        return []
    return [
        Finding(
            "fuente-ambigua",
            1,
            "lee site del request y del persistido sin resolver un site efectivo; "
            "usa effectiveSiteId y pasalo a los consumidores",
            (
                ("senal", "dos fuentes de site en el mismo flujo"),
                ("falta", "una unica resolucion de effectiveSiteId"),
                (
                    "prueba",
                    "request site A y persistido B; afirma el site que "
                    "usa el rechazo y el que se guarda",
                ),
            ),
            blocking=False,
        )
    ]


def _idempotency_findings(text: str, language: str) -> list[Finding]:
    """Sugiere clave idempotente en handlers de escritura, solo con --review."""
    endpoint = ENDPOINTS.get(language)
    if endpoint is None or IDEMPOTENCY.search(text) or not endpoint.search(text):
        return []
    success = GO_SUCCESS if language == "go" else SUCCESS
    if language == "typescript":
        for route in endpoint.finditer(text):
            brace = text.find("{", route.end())
            if brace < 0:
                continue
            body, _ = _block_span(text, brace)
            code = _code(body, language)
            write = WRITE.search(code)
            if write is None or not success.search(code):
                continue
            return [
                Finding(
                    "idempotencia-sin-clave",
                    _line(text, brace + 1 + write.start()),
                    "handler de escritura sin clave idempotente; un reintento "
                    "puede duplicar el efecto",
                    (
                        ("senal", "endpoint de escritura que guarda y responde 2xx"),
                        ("actual", "no lee Idempotency-Key ni reutiliza la respuesta"),
                        (
                            "esperado",
                            "misma clave y misma intencion: replay; "
                            "misma clave y otra intencion: 409",
                        ),
                        (
                            "prueba",
                            "repite la clave y afirma un solo efecto; "
                            "cambia la intencion y afirma 409",
                        ),
                    ),
                    blocking=False,
                )
            ]
        return []
    for start, body, offset in _bodies(text, language):
        code = _code(body, language)
        write = WRITE.search(code)
        if write is None or not success.search(code):
            continue
        return [
            Finding(
                "idempotencia-sin-clave",
                _position_line(text, (start, body, offset), write.start()),
                "handler de escritura sin clave idempotente; un reintento puede duplicar el efecto",
                (
                    ("senal", "endpoint de escritura que guarda y responde 2xx"),
                    ("actual", "no lee Idempotency-Key ni reutiliza la respuesta"),
                    (
                        "esperado",
                        "misma clave y misma intencion: replay; misma clave y otra intencion: 409",
                    ),
                    (
                        "prueba",
                        "repite la clave y afirma un solo efecto; cambia la intencion y afirma 409",
                    ),
                ),
                blocking=False,
            )
        ]
    return []


def _deep_findings(text: str, language: str) -> list[Finding]:
    """Heuristicas de estado y fuentes, solo con --review."""
    return [
        *_cache_order(text, language),
        *_ambiguous_site(text, language),
        *_idempotency_findings(text, language),
    ]


def _production_findings(text: str, language: str) -> list[Finding]:
    """Reglas de produccion de un archivo."""
    return [
        *_false_success(text, language),
        *_write_without_outbox(text, language),
        *_roundtrip_variable(text, language),
    ]


def _test_findings(text: str, language: str) -> list[Finding]:
    """Reglas de tests de un archivo."""
    if language not in {"python", "typescript", "java", "go", "rust"}:
        return []
    return _weak_asserts(text, language)


def _is_test(relative: str, language: str, text: str) -> bool:
    """True si la ruta o el contenido indican un test del lenguaje."""
    if language == "java":
        return "/src/test/java/" in relative or relative.endswith("Test.java")
    if language == "rust":
        return "tests" in Path(relative).parts or "#[test]" in text
    return test_quality._is_test(language, Path(relative))


def _file_violations(
    relative: str, text: str, language: str, deep: bool
) -> list[quality.Violation]:
    """Hallazgos de un archivo según su tipo."""
    findings = (
        _test_findings(text, language)
        if _is_test(relative, language, text)
        else _production_findings(text, language)
    )
    if deep:
        findings = [*findings, *_deep_findings(text, language)]
    return [_violation(relative, finding) for finding in findings]


def analyze(root: Path, language: str, deep: bool = False) -> list[quality.Violation]:
    """Aplica las reglas de revisión a un proyecto."""
    if language == "node":
        language = "typescript"
    out: list[quality.Violation] = []
    for path in _files(root, language):
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        out.extend(_file_violations(relative, text, language, deep))
    return quality.dedupe(out)
