"""Reglas de exigencia que ningun linter de un solo archivo cubre.

Cada regla es determinista: busca un patron concreto y reporta la linea. No
usa IA ni umbrales magicos; el mismo codigo da el mismo reporte.

Reglas:

- ``catch-vacio``: el error se descarta en silencio.
- ``tomap-sin-merge``: ``Collectors.toMap`` sin merge para claves duplicadas.
- ``igualdad-identidad``: comparacion debil en TS o ``is`` con literal en Python.
- ``case-sin-locale``: mayusculas/minusculas con el locale del sistema.
- ``estatico-mutable``: estado compartido mutable a nivel modulo o clase.
- ``dinero-en-float``: importes en ``double``/``float``.
- ``codigo-comentado``: bloques de codigo comentado.
- ``test-antipatron``: tests lentos, apagados o sin senal.
- ``cripto-debil``, ``tls-inseguro``, ``deserializacion-insegura``,
  ``shell-injection``: patrones de seguridad.
"""

from __future__ import annotations

import re
from pathlib import Path

from lintlib import quality
from lintlib.contracts import SourceFile, discover

COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
JAVA_CATCH = re.compile(r"catch\s*\([^)]*\)\s*\{", re.S)
TS_CATCH = re.compile(r"catch\s*(?:\([^)]*\))?\s*\{", re.S)
PY_EXCEPT = re.compile(r"(?m)^\s*except[^\n:]*:\s*(?:pass|\.\.\.)\s*$")
PY_EXCEPT_NEXT = re.compile(r"(?m)^\s*except[^\n:]*:\s*$\n\s*(?:pass|\.\.\.)\s*$")
GO_EMPTY_ERR = re.compile(r"if\s+err\s*!=\s*nil\s*\{\s*\}")
RUST_EMPTY_ERR = re.compile(
    r"Err\s*\(\s*_\s*\)\s*=>\s*\{\s*\}|if\s+let\s+Err\s*\(\s*_\s*\)\s*=\s*[^{]+\{\s*\}"
)
TO_MAP = re.compile(r"(?:Collectors\s*\.\s*)?toMap\s*\(")
TS_EQUALITY = re.compile(r"(?<![=!<>])(==|!=)(?!=)")
PY_IDENTITY = re.compile(r"\bis\s+(?:not\s+)?(?=[\"'\d])")
LOCALE_CASE = re.compile(r"\.\s*(?:toLowerCase|toUpperCase)\s*\(\s*\)")
JAVA_STATIC = re.compile(
    r"(?m)^\s*(?:(?:public|protected|private)\s+)?static\s+(?!final\b)"
    r"(?:[\w<>\[\],.]+\s+)+(\w+)\s*[;=]"
)
JAVA_STATIC_COLLECTION = re.compile(
    r"(?m)^\s*(?:(?:public|protected|private)\s+)?static\s+final\s+"
    r"(?:List|Map|Set|Collection)<[^>]*>\s+(\w+)\s*=\s*(.+)$"
)
PY_GLOBAL_COLLECTION = re.compile(
    r"(?m)^([A-Za-z_]\w*)\s*=\s*(?:\[\s*\]|\{\s*\}|set\(\)|dict\(\)|list\(\))\s*$"
)
TS_EXPORT_LET = re.compile(r"(?m)^\s*export\s+let\s+(\w+)")
TS_EXPORT_MUTABLE = re.compile(
    r"(?m)^\s*export\s+const\s+(\w+)\s*=\s*new\s+(?:Map|Set|WeakMap|WeakSet)\s*\("
)
GO_MUTABLE = re.compile(r"(?m)^var\s+(\w+)\s*=\s*(?:\[\]|map\[|make\()")
JAVA_MONEY = re.compile(
    r"(?m)^\s*(?:(?:private|protected|public)\s+)?(?:final\s+)?"
    r"(?:double|float|Double|Float)\s+(\w+)\s*[;=]"
)
MONEY_NAME = re.compile(
    r"(?i)(?:price|amount|money|total|cost|fee|discount|salary|balance|"
    r"precio|monto|costo|importe|tarifa)"
)
TEST_PATTERNS: dict[str, tuple[tuple[re.Pattern[str], str], ...]] = {
    "java": (
        (re.compile(r"@Disabled(?:\s*$|\s*\(\s*\))"), "@Disabled sin motivo"),
        (re.compile(r"assertTrue\s*\(\s*true\s*\)"), "assertTrue(true) no verifica nada"),
        (re.compile(r"assertFalse\s*\(\s*false\s*\)"), "assertFalse(false) no verifica nada"),
        (re.compile(r"System\s*\.\s*out\s*\."), "System.out en un test"),
    ),
    "python": (
        (re.compile(r"\btime\s*\.\s*sleep\s*\("), "time.sleep en un test"),
        (re.compile(r"@pytest\s*\.\s*mark\s*\.\s*skip\s*(?:$|\(\s*\))"), "skip sin motivo"),
        (re.compile(r"\bassert\s+True\b"), "assert True no verifica nada"),
    ),
    "typescript": (
        (re.compile(r"\bsetTimeout\s*\("), "setTimeout en un test"),
        (re.compile(r"\b(?:it|test|describe)\s*\.\s*only\s*\("), ".only deja el resto sin correr"),
        (re.compile(r"\bconsole\s*\.\s*log\s*\("), "console.log en un test"),
    ),
    "go": (
        (re.compile(r"\btime\s*\.\s*Sleep\s*\("), "time.Sleep en un test"),
        (re.compile(r"\bt\s*\.\s*Skip(?:Now)?\s*\(\s*\)"), "Skip sin motivo"),
        (re.compile(r"\bfmt\s*\.\s*Print"), "fmt.Print en un test"),
    ),
    "rust": (
        (re.compile(r"\bthread\s*::\s*sleep\s*\("), "thread::sleep en un test"),
        (re.compile(r"#\[ignore\]"), "#[ignore] sin motivo"),
        (re.compile(r"\bprintln!\s*\("), "println! en un test"),
    ),
}
SECURITY: dict[str, tuple[tuple[re.Pattern[str], str, str], ...]] = {
    "java": (
        (
            re.compile(r"MessageDigest\s*\.\s*getInstance\s*\(\s*[\"'](?:MD5|SHA-?1)[\"']"),
            "cripto-debil",
            "MD5/SHA-1 no sirven para seguridad",
        ),
        (
            re.compile(r"Cipher\s*\.\s*getInstance\s*\(\s*[\"'][^\"']*(?:DES|RC4|ECB)"),
            "cripto-debil",
            "cifrado debil (DES/RC4/ECB); usa AES-GCM",
        ),
        (
            re.compile(r"\bX509TrustManager\b|\bHostnameVerifier\b"),
            "tls-inseguro",
            "verifica que no sea un trust-all; valida cadena y hostname",
        ),
        (
            re.compile(r"new\s+(?:ObjectInputStream|XMLDecoder)\s*\("),
            "deserializacion-insegura",
            "deserializacion de datos no confiables; usa un formato seguro",
        ),
        (
            re.compile(r"Runtime\s*\.\s*getRuntime\s*\(\s*\)\s*\.\s*exec\s*\("),
            "shell-injection",
            "exec con datos de entrada permite inyeccion de comandos",
        ),
    ),
    "python": (
        (
            re.compile(r"\bhashlib\s*\.\s*(?:md5|sha1)\s*\("),
            "cripto-debil",
            "MD5/SHA-1 no sirven para seguridad",
        ),
        (
            re.compile(r"\bverify\s*=\s*False\b"),
            "tls-inseguro",
            "verify=False desactiva la validacion TLS",
        ),
        (
            re.compile(r"\bpickle\s*\.\s*loads?\s*\("),
            "deserializacion-insegura",
            "pickle ejecuta codigo; usa JSON o un formato seguro",
        ),
        (
            re.compile(r"subprocess\.[a-z_]+\([^)]*shell\s*=\s*True"),
            "shell-injection",
            "shell=True con datos de entrada permite inyeccion",
        ),
        (
            re.compile(r"\bos\s*\.\s*system\s*\("),
            "shell-injection",
            "os.system no escapa argumentos; usa subprocess sin shell",
        ),
        (
            re.compile(
                r"(?i)\b(?:execute|executemany)\s*\(\s*"
                r"(?:f[\"'][^\"']*\b(?:select|insert|update|delete)\b[^\"']*\{|"
                r"[\"'][^\"']*\b(?:select|insert|update|delete)\b[^\"']*[\"']\s*\+)"
            ),
            "sql-concatenacion",
            "la consulta se arma por concatenacion o interpolacion; parametriza",
        ),
    ),
    "typescript": (
        (
            re.compile(r"createHash\s*\(\s*[\"'](?:md5|sha1)[\"']"),
            "cripto-debil",
            "MD5/SHA-1 no sirven para seguridad",
        ),
        (
            re.compile(r"rejectUnauthorized\s*:\s*false"),
            "tls-inseguro",
            "rejectUnauthorized=false desactiva la validacion TLS",
        ),
        (
            re.compile(
                r"(?i)\b(?:query|execute)\s*\(\s*"
                r"(?:`[^`]*\b(?:select|insert|update|delete)\b[^`]*\$\{|"
                r"[\"'][^\"']*\b(?:select|insert|update|delete)\b[^\"']*[\"']\s*\+)"
            ),
            "sql-concatenacion",
            "la consulta se arma por concatenacion o interpolacion; parametriza",
        ),
    ),
    "go": (
        (
            re.compile(r"crypto/(?:md5|sha1)\""),
            "cripto-debil",
            "MD5/SHA-1 no sirven para seguridad",
        ),
        (
            re.compile(r"InsecureSkipVerify\s*:\s*true"),
            "tls-inseguro",
            "InsecureSkipVerify desactiva la validacion TLS",
        ),
        (
            re.compile(
                r"(?i)\b(?:Query|QueryRow|Exec)\s*\(\s*"
                r"(?:fmt\.Sprintf\s*\(\s*)?\"[^\"]*\b"
                r"(?:select|insert|update|delete)\b[^\"]*\"\s*\+"
            ),
            "sql-concatenacion",
            "la consulta se arma por concatenacion; parametriza",
        ),
    ),
    "rust": (
        (
            re.compile(r"\bMd5\s*::|\bSha1\s*::"),
            "cripto-debil",
            "MD5/SHA-1 no sirven para seguridad",
        ),
        (
            re.compile(r"danger_accept_invalid_certs\s*\(\s*true\s*\)"),
            "tls-inseguro",
            "danger_accept_invalid_certs desactiva la validacion TLS",
        ),
        (
            re.compile(
                r"(?i)\b(?:query|execute)\s*\(\s*&?format!\s*\(\s*"
                r"\"[^\"]*\b(?:select|insert|update|delete)\b"
            ),
            "sql-concatenacion",
            "la consulta se arma con format!; parametriza",
        ),
        (
            re.compile(
                r"Command\s*::\s*new\s*\(\s*\"(?:sh|bash)\"\s*\)"
                r"\s*\.\s*arg\s*\(\s*\"-c\""
            ),
            "shell-injection",
            "sh -c con datos de entrada permite inyeccion",
        ),
    ),
}


SECRET_PATTERNS = {
    "python": re.compile(
        r"(?i)\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)\b"
        r"\s*[:=]\s*[\"']([^\"'\n]{6,})[\"']"
    ),
    "go": re.compile(
        r"(?i)\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)\b"
        r"\s*:?=\s*[\"`]([^\"`\n]{6,})[\"`]"
    ),
    "typescript": re.compile(
        r"(?i)\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)\b"
        r"\s*[:=]\s*[\"']([^\"'\n]{6,})[\"']"
    ),
    "rust": re.compile(
        r"(?i)\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)\b"
        r"(?:\s*:\s*[^=]+)?\s*=\s*\"([^\"\n]{6,})\""
    ),
}
SECRET_MARKS = (
    "${",
    "#{",
    "example",
    "dummy",
    "fake",
    "placeholder",
    "test",
    "changeme",
    "redacted",
    "your-",
    "xxxx",
)


def _line(text: str, position: int) -> int:
    """Devuelve la linea (1-based) de una posicion del texto."""
    return text.count("\n", 0, position) + 1


def _violation(source: SourceFile, line: int, rule: str, message: str) -> quality.Violation:
    """Construye una violacion del teacher en una linea concreta."""
    return quality.Violation(
        path=source.relative,
        line=max(1, line),
        column=1,
        category="calidad",
        rule=rule,
        message=message,
        tool="teacher",
        fixable=False,
    )


def _test_violation(source: SourceFile, line: int, rule: str, message: str) -> quality.Violation:
    """Construye una violacion de la categoria de tests."""
    base = _violation(source, line, rule, message)
    return quality.Violation(
        base.path, base.line, base.column, "tests", base.rule, base.message, base.tool, False
    )


def _block(text: str, open_at: int) -> str:
    """Devuelve el contenido entre la llave de ``open_at`` y su cierre."""
    depth = 0
    for index in range(open_at, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return text[open_at + 1 : index]
    return text[open_at + 1 :]


def _without_comments(body: str) -> str:
    """Quita comentarios de linea y bloque para decidir si un cuerpo esta vacio."""
    return COMMENT.sub("", body).strip()


def _catch_violations(source: SourceFile, matches: list[re.Match[str]]) -> list[quality.Violation]:
    """Convierte coincidencias de catch vacio en violaciones."""
    message = "el error se descarta en silencio; loguealo o propagalo"
    return [
        _violation(source, _line(source.text, match.start()), "catch-vacio", message)
        for match in matches
    ]


def empty_catch_violations(files: list[SourceFile], language: str) -> list[quality.Violation]:
    """Reporta catch/except que descartan el error sin hacer nada."""
    out: list[quality.Violation] = []
    for source in files:
        if language in {"java", "typescript"}:
            pattern = JAVA_CATCH if language == "java" else TS_CATCH
            for match in pattern.finditer(source.text):
                open_at = source.text.find("{", match.start())
                if open_at < 0 or _without_comments(_block(source.text, open_at)):
                    continue
                out.extend(_catch_violations(source, [match]))
        elif language == "python":
            matches = [
                match
                for pattern in (PY_EXCEPT, PY_EXCEPT_NEXT)
                for match in pattern.finditer(source.text)
            ]
            out.extend(_catch_violations(source, matches))
        elif language == "go":
            out.extend(_catch_violations(source, list(GO_EMPTY_ERR.finditer(source.text))))
        elif language == "rust":
            out.extend(_catch_violations(source, list(RUST_EMPTY_ERR.finditer(source.text))))
    return out


def _paren_args(text: str, open_at: int) -> str:
    """Devuelve los argumentos entre parentesis balanceados."""
    depth = 0
    for index in range(open_at, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return text[open_at + 1 : index]
    return text[open_at + 1 :]


def _top_level_commas(args: str) -> int:
    """Cuenta las comas de nivel 0 de una lista de argumentos."""
    depth = 0
    total = 0
    for char in args:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            total += 1
    return total


def to_map_violations(files: list[SourceFile]) -> list[quality.Violation]:
    """Reporta ``Collectors.toMap`` sin funcion de merge."""
    out: list[quality.Violation] = []
    for source in files:
        for match in TO_MAP.finditer(source.text):
            args = _paren_args(source.text, source.text.find("(", match.start()))
            if _top_level_commas(args) >= 2:
                continue
            message = (
                "toMap sin merge: una clave duplicada lanza IllegalStateException; "
                "agrega el merge o usa groupingBy"
            )
            out.append(
                _violation(source, _line(source.text, match.start()), "tomap-sin-merge", message)
            )
    return out


def identity_violations(files: list[SourceFile], language: str) -> list[quality.Violation]:
    """Reporta comparaciones de identidad fragiles."""
    out: list[quality.Violation] = []
    pattern = TS_EQUALITY if language == "typescript" else PY_IDENTITY
    message = (
        "compara con === / !== (TS) o == (Python); la identidad con literales es fragil"
        if language == "typescript"
        else "usa == para comparar valores; `is` con literales es identidad de objeto"
    )
    for source in files:
        out.extend(
            _violation(source, _line(source.text, match.start()), "igualdad-identidad", message)
            for match in pattern.finditer(source.text)
        )
    return out


def locale_violations(files: list[SourceFile]) -> list[quality.Violation]:
    """Reporta toLowerCase/toUpperCase sin locale explicito."""
    out: list[quality.Violation] = []
    for source in files:
        for match in LOCALE_CASE.finditer(source.text):
            message = (
                "sin Locale explicito el resultado depende del locale del sistema; usa Locale.ROOT"
            )
            out.append(
                _violation(source, _line(source.text, match.start()), "case-sin-locale", message)
            )
    return out


def _java_static(source: SourceFile, out: list[quality.Violation]) -> None:
    """Reporta campos estaticos mutables en Java."""
    for match in JAVA_STATIC.finditer(source.text):
        message = "campo static mutable compartido; hacelo final/inmutable o encapsulalo"
        out.append(
            _violation(source, _line(source.text, match.start()), "estatico-mutable", message)
        )
    for match in JAVA_STATIC_COLLECTION.finditer(source.text):
        initializer = match.group(2)
        if re.search(
            r"List\.of|Map\.of|Set\.of|copyOf|unmodifiable|Immutable|Collections\.empty",
            initializer,
        ):
            continue
        message = "coleccion static final pero mutable; usa List.of/Map.of/Set.of o copyOf"
        out.append(
            _violation(source, _line(source.text, match.start()), "estatico-mutable", message)
        )


def _python_static(source: SourceFile) -> list[quality.Violation]:
    """Reporta colecciones mutables a nivel modulo en Python."""
    message = "coleccion mutable a nivel modulo; encapsulala o devolve una copia"
    return [
        _violation(source, _line(source.text, match.start()), "estatico-mutable", message)
        for match in PY_GLOBAL_COLLECTION.finditer(source.text)
    ]


def _ts_static(source: SourceFile) -> list[quality.Violation]:
    """Reporta estado exportado mutable en TypeScript."""
    message = "estado exportado mutable; expone una API que devuelva copias"
    return [
        _violation(source, _line(source.text, match.start()), "estatico-mutable", message)
        for pattern in (TS_EXPORT_LET, TS_EXPORT_MUTABLE)
        for match in pattern.finditer(source.text)
    ]


def _go_static(source: SourceFile) -> list[quality.Violation]:
    """Reporta estado mutable a nivel paquete en Go."""
    message = "estado mutable a nivel paquete; encapsulalo en un tipo"
    return [
        _violation(source, _line(source.text, match.start()), "estatico-mutable", message)
        for match in GO_MUTABLE.finditer(source.text)
    ]


def static_state_violations(files: list[SourceFile], language: str) -> list[quality.Violation]:
    """Reporta estado mutable compartido a nivel modulo o clase."""
    out: list[quality.Violation] = []
    for source in files:
        if language == "java":
            _java_static(source, out)
        elif language == "python":
            out.extend(_python_static(source))
        elif language == "typescript":
            out.extend(_ts_static(source))
        elif language == "go":
            out.extend(_go_static(source))
    return out


def money_violations(files: list[SourceFile]) -> list[quality.Violation]:
    """Reporta importes guardados en double/float en Java."""
    out: list[quality.Violation] = []
    for source in files:
        for match in JAVA_MONEY.finditer(source.text):
            if not MONEY_NAME.search(match.group(1)):
                continue
            message = (
                "el dinero en double/float pierde precision; usa BigDecimal o centavos en long"
            )
            out.append(
                _violation(source, _line(source.text, match.start()), "dinero-en-float", message)
            )
    return out


CODE_MARKERS = (
    ";",
    "{",
    "}",
    " = ",
    "return ",
    "if (",
    "if(",
    "for (",
    "while (",
    "System.",
    "console.",
    "print(",
    "func ",
    "fn ",
    "let ",
    "const ",
    "var ",
    "def ",
    "import ",
)


def _is_code_line(line: str, prefix: str) -> bool:
    """True si una linea de comentario parece codigo."""
    body = line.strip()[len(prefix) :].strip()
    if not body or body.startswith(("/", "*", "!", "#")):
        return False
    return sum(marker in body for marker in CODE_MARKERS) >= 1


def commented_code_violations(files: list[SourceFile], language: str) -> list[quality.Violation]:
    """Reporta bloques de tres o mas lineas de codigo comentado."""
    prefix = "#" if language == "python" else "//"
    out: list[quality.Violation] = []
    for source in files:
        lines = source.text.splitlines()
        index = 0
        while index < len(lines):
            stripped = lines[index].lstrip()
            if not stripped.startswith(prefix) or stripped.startswith(
                ("#!", "# -*-", "# type:", "# noqa")
            ):
                index += 1
                continue
            start = index
            code = 0
            while index < len(lines) and lines[index].lstrip().startswith(prefix):
                if _is_code_line(lines[index], prefix):
                    code += 1
                index += 1
            if index - start >= 3 and code >= 2:
                message = "bloque de codigo comentado; borralo (git conserva el historial)"
                out.append(_violation(source, start + 1, "codigo-comentado", message))
    return out


def test_violations(files: list[SourceFile], language: str) -> list[quality.Violation]:
    """Reporta tests lentos, apagados o sin senal."""
    patterns = TEST_PATTERNS.get(language, ())
    out: list[quality.Violation] = []
    for source in files:
        if not source.is_test:
            continue
        for pattern, reason in patterns:
            match = pattern.search(source.text)
            if match is None:
                continue
            out.append(
                _test_violation(
                    source, _line(source.text, match.start()), "test-antipatron", reason
                )
            )
    return out


def _security_violation(
    source: SourceFile, line: int, rule: str, message: str
) -> quality.Violation:
    """Violacion de seguridad, agrupada como tal en el reporte."""
    base = _violation(source, line, rule, message)
    return quality.Violation(
        base.path, base.line, base.column, "seguridad", base.rule, base.message, base.tool, False
    )


def security_violations(files: list[SourceFile], language: str) -> list[quality.Violation]:
    """Reporta patrones de seguridad inseguros y secretos literales."""
    out: list[quality.Violation] = []
    secret = SECRET_PATTERNS.get(language)
    for source in files:
        for pattern, rule, message in SECURITY.get(language, ()):
            match = pattern.search(source.text)
            if match is None:
                continue
            out.append(
                _security_violation(source, _line(source.text, match.start()), rule, message)
            )
        if secret is None:
            continue
        for match in secret.finditer(source.text):
            if any(mark in match.group(1).lower() for mark in SECRET_MARKS):
                continue
            out.append(
                _security_violation(
                    source,
                    _line(source.text, match.start()),
                    "secreto-hardcodeado",
                    "secreto literal en el codigo; va en configuracion o secreto del scope",
                )
            )
    return out


def analyze(root: Path, language: str) -> list[quality.Violation]:
    """Corre las reglas de exigencia de un lenguaje dentro del proyecto."""
    files = discover(root, language)
    if not files:
        return []
    main = [source for source in files if not source.is_test]
    out: list[quality.Violation] = []
    out.extend(empty_catch_violations(main, language))
    if language == "python":
        out.extend(identity_violations(main, language))
    out.extend(static_state_violations(main, language))
    if language != "python":
        out.extend(commented_code_violations(main, language))
    if language in {"java", "python", "typescript", "go", "rust"}:
        out.extend(security_violations(main, language))
    out.extend(test_violations(files, language))
    if language == "java":
        out.extend(to_map_violations(main))
        out.extend(locale_violations(main))
        out.extend(money_violations(main))
    return quality.dedupe(out)
