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
import tokenize
from collections.abc import Callable
from io import StringIO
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
PY_DEF = re.compile(r"(?m)^\s*(?:async\s+)?def\s+\w+\s*\(([^)]*)\)")
PY_MUTABLE_DEFAULT = re.compile(r"=\s*(?:\[\s*\]|\{\s*\}|(?:list|dict|set)\s*\(\s*\))")
PY_BARE_EXCEPT = re.compile(r"(?m)^\s*except\s*:")
PY_UTCNOW = re.compile(r"\.\s*(?:utcnow|utcfromtimestamp)\s*\(")
PY_HTTP_CALL = re.compile(
    r"\brequests\s*\.\s*(?:get|post|put|patch|delete|head|options|request)\s*\("
)
GO_HTTP_FUNC = re.compile(r"\bhttp\s*\.\s*(?:Get|Post|Head|PostForm)\s*\(")
GO_HTTP_CLIENT = re.compile(r"&?\s*http\s*\.\s*Client\s*\{")
GO_DEFAULT_CLIENT = re.compile(r"\bhttp\s*\.\s*DefaultClient\b")
GO_DEFER = re.compile(r"(?m)^\s*defer\s+")
GO_LOG_FATAL = re.compile(r"\blog\s*\.\s*Fatalf?\s*\(")
JAVA_PRINT_STACK = re.compile(r"\.\s*printStackTrace\s*\(")
JAVA_SYSTEM_OUT = re.compile(r"\bSystem\s*\.\s*(?:out|err)\s*\.")
JAVA_SPRING = re.compile(
    r"@(?:Service|Component|Repository|RestController|Controller|Configuration)\b"
)
JAVA_CATCH_THROWABLE = re.compile(r"catch\s*\(\s*(?:final\s+)?Throwable\b")
JAVA_SIMPLE_DATE = re.compile(r"new\s+SimpleDateFormat\s*\(")
JAVA_STRING_EQUALITY = re.compile(r'(?:"[^"\n]*"\s*==|==\s*"[^"\n]*")')
PY_OPEN_ASSIGN = re.compile(r"(?m)^\s*\w+\s*=\s*open\s*\(")
PY_VERIFY_FALSE = re.compile(r"[,()]\s*verify\s*=\s*False")
GO_OPEN = re.compile(r"\b(\w+)\s*,\s*err\s*:?=\s*os\s*\.\s*(?:Open|Create)\s*\(")
JAVA_OPTIONAL_DECL = re.compile(r"\bOptional\s*<[^>]+>\s+(\w+)\s*[;=,)]")
PY_SHELL_TRUE = re.compile(r"subprocess\s*\.\s*[A-Za-z_]+\s*\([^)]*shell\s*=\s*True", re.S)
PY_BOOL_COMPARE = re.compile(r"[=!]=\s*(?:True|False)\b")
PY_LEN_VACIO = re.compile(
    r"\blen\s*\([^)]*\)\s*(?:==|!=|>|<|>=|<=)\s*0\b"
    r"|\b0\s*(?:==|!=|<|>|<=|>=)\s*len\s*\("
)
PY_OPEN = re.compile(r"\bopen\s*\(")
GO_FMT_PRINT = re.compile(r"\bfmt\s*\.\s*Print(?:f|ln)?\s*\(")
GO_STRUCT = re.compile(r"(?m)^\s*type\s+\w+\s+struct\s*\{")
GO_CONTEXT_FIELD = re.compile(r"(?m)^\s*\w+\s+context\s*\.\s*Context\b")
JAVA_NEW_DATE = re.compile(r"new\s+Date\s*\(\s*\)")
JAVA_FINALIZE = re.compile(r"\bvoid\s+finalize\s*\(\s*\)")
PY_ASSERT_PAREN = re.compile(r"(?m)^\s*assert\s*\(")
PY_GET_NONE = re.compile(r"\.\s*get\s*\(\s*[^,()]+,\s*None\s*\)")
GO_TYPE_ASSERT = re.compile(r"\.\s*\(\s*(\*?[A-Za-z_]\w*(?:\[\])?)\s*\)")
JAVA_EQUALS = re.compile(r"\bboolean\s+equals\s*\(")
JAVA_HASHCODE = re.compile(r"\bint\s+hashCode\s*\(")
PY_EXCEPT_BROAD = re.compile(r"(?m)^(\s*)except\s+(?:Exception|BaseException)\b[^\n]*:")
PY_LOGGER_FSTRING = re.compile(
    r"\b(?:logger|logging|log|self\s*\.\s*_log)\s*\.\s*"
    r"(?:debug|info|warning|warn|error|exception|critical)\s*\(\s*f[\"']"
)
GO_ERRORF = re.compile(r"fmt\s*\.\s*Errorf\s*\(\s*\"([^\"]*)\"\s*([^)]*)\)")
GO_CONTEXT_TODO = re.compile(r"\bcontext\s*\.\s*TODO\s*\(\s*\)")
GO_OS_EXIT = re.compile(r"\bos\s*\.\s*Exit\s*\(")
TS_CONSOLE = re.compile(r"\bconsole\s*\.\s*(?:log|debug|info)\s*\(")
TS_DEBUGGER = re.compile(r"(?m)^\s*debugger\s*;?\s*$")
RUST_DBG = re.compile(r"\bdbg!\s*\(")
RUST_TODO = re.compile(r"\b(?:todo|unimplemented)!\s*\(")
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


def _blank_strings(text: str) -> str:
    """Reemplaza strings y comentarios por espacios, conservando posiciones.

    Asi una regla no matchea su propio patron cuando aparece en una cadena o
    en la documentacion.
    """
    lines = [list(line) for line in text.splitlines(keepends=True)]
    try:
        for token in tokenize.generate_tokens(StringIO(text).readline):
            if token.type not in (tokenize.STRING, tokenize.COMMENT):
                continue
            (start_row, start_col), (end_row, end_col) = token.start, token.end
            for row in range(start_row, end_row + 1):
                chars = lines[row - 1]
                begin = start_col if row == start_row else 0
                finish = end_col if row == end_row else len(chars)
                for index in range(begin, min(finish, len(chars))):
                    if chars[index] not in "\r\n":
                        chars[index] = " "
    except (tokenize.TokenError, IndentationError, IndexError):
        return text
    return "".join("".join(chars) for chars in lines)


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


def _finally_jump(text: str) -> int | None:
    """Linea de un return/break/continue dentro de un bloque finally."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(\s*)finally\s*:\s*$", line)
        if not match:
            continue
        indent = len(match.group(1))
        for offset in range(index + 1, len(lines)):
            body = lines[offset]
            if not body.strip():
                continue
            current = len(body) - len(body.lstrip())
            if current <= indent:
                break
            if re.match(r"^\s*(?:return|break|continue)\b", body):
                return offset + 1
    return None


def _go_defer_in_loop(text: str) -> int | None:
    """Linea de un defer dentro de un for: se ejecuta al final de la funcion."""
    depth = 0
    loops: list[int] = []
    for index, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        opens = stripped.count("{")
        closes = stripped.count("}")
        if re.match(r"^for\b", stripped):
            loops.append(depth + opens)
        elif loops and re.match(r"^defer\s+", stripped):
            return index
        depth += opens - closes
        while loops and depth < loops[-1]:
            loops.pop()
    return None


def _python_default_mutable(source: SourceFile) -> quality.Violation | None:
    """Default mutable en la firma: se comparte entre llamadas."""
    for match in PY_DEF.finditer(source.text):
        if PY_MUTABLE_DEFAULT.search(match.group(1)):
            return _violation(
                source,
                _line(source.text, match.start()),
                "python-default-mutable",
                "el default mutable se comparte entre llamadas; crea el valor adentro",
            )
    return None


def _python_bare_except(source: SourceFile) -> quality.Violation | None:
    """Un except sin tipo atrapa KeyboardInterrupt y SystemExit."""
    match = PY_BARE_EXCEPT.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "python-except-desnudo",
        "except desnudo atrapa KeyboardInterrupt y SystemExit; nombra la excepcion",
    )


def _python_finally(source: SourceFile) -> quality.Violation | None:
    """Salir desde finally se come la excepcion."""
    line = _finally_jump(source.text)
    if not line:
        return None
    return _violation(
        source,
        line,
        "python-retorno-en-finally",
        "salir desde finally se come la excepcion; mueve el salto afuera",
    )


def _python_utcnow(source: SourceFile) -> quality.Violation | None:
    """La funcion utcnow devuelve naive y esta deprecada."""
    match = PY_UTCNOW.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "python-utcnow",
        "utcnow devuelve naive y esta deprecado; usa datetime.now(timezone.utc)",
    )


def _python_http_timeout(source: SourceFile) -> quality.Violation | None:
    """Llamada HTTP sin timeout explicito."""
    for call in PY_HTTP_CALL.finditer(source.text):
        if "timeout" in _paren_args(source.text, call.end() - 1):
            continue
        return _violation(
            source,
            _line(source.text, call.start()),
            "python-http-sin-timeout",
            "una llamada HTTP sin timeout puede colgar el proceso; pasa timeout=",
        )
    return None


def _collect(
    files: list[SourceFile],
    checks: tuple[Callable[[SourceFile], quality.Violation | None], ...],
) -> list[quality.Violation]:
    """Corre cada chequeo sobre cada archivo y junta las violaciones."""
    out: list[quality.Violation] = []
    for source in files:
        for check in checks:
            violation = check(source)
            if violation is not None:
                out.append(violation)
    return out


def _python_open(source: SourceFile) -> quality.Violation | None:
    """open() guardado en una variable: sin with no se cierra."""
    match = PY_OPEN_ASSIGN.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "python-open-sin-with",
        "abre el archivo con 'with' para que se cierre aunque falle",
    )


def _python_verify(source: SourceFile) -> quality.Violation | None:
    """verify=False apaga la validacion del certificado."""
    code = _blank_strings(source.text)
    match = PY_VERIFY_FALSE.search(code)
    if not match:
        return None
    return _violation(
        source,
        _line(code, match.start()),
        "python-verify-false",
        "verify=False desactiva TLS; usa el certificado del entorno",
    )


def _python_shell(source: SourceFile) -> quality.Violation | None:
    """Un subprocess con shell=True interpreta la entrada como comandos."""
    match = PY_SHELL_TRUE.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "python-shell-true",
        "shell=True permite inyeccion de comandos; pasa la lista de argumentos",
    )


def _python_bool_compare(source: SourceFile) -> quality.Violation | None:
    """Comparar con True o False es redundante."""
    code = _blank_strings(source.text)
    match = PY_BOOL_COMPARE.search(code)
    if not match:
        return None
    return _violation(
        source,
        _line(code, match.start()),
        "python-bool-comparison",
        "compara la verdad del valor directo; == True o == False sobran",
    )


def _python_len_vacio(source: SourceFile) -> quality.Violation | None:
    """len(x) contra cero para saber si esta vacio."""
    code = _blank_strings(source.text)
    match = PY_LEN_VACIO.search(code)
    if not match:
        return None
    return _violation(
        source,
        _line(code, match.start()),
        "python-len-vacio",
        "para saber si una coleccion esta vacia, usa el valor directo",
    )


def _python_open_encoding(source: SourceFile) -> quality.Violation | None:
    """open() de texto sin encoding explicito."""
    code = _blank_strings(source.text)
    for match in PY_OPEN.finditer(code):
        args = _paren_args(source.text, match.end() - 1)
        if "encoding" in args:
            continue
        if any(mode in args for mode in ('"rb"', "'rb'", '"wb"', "'wb'", '"ab"', "'ab'")):
            continue
        return _violation(
            source,
            _line(code, match.start()),
            "python-open-sin-encoding",
            "sin encoding el archivo se lee con el locale del sistema; pasa encoding=",
        )
    return None


def _top_level_comma(text: str) -> bool:
    """True si hay una coma fuera de parentesis y corchetes."""
    depth = 0
    for char in text:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            return True
    return False


def _python_assert_tuple(source: SourceFile) -> quality.Violation | None:
    """Assert con una tupla: siempre es verdadero."""
    code = _blank_strings(source.text)
    for match in PY_ASSERT_PAREN.finditer(code):
        open_at = match.end() - 1
        args = _paren_args(code, open_at)
        end = open_at + len(args) + 2
        after = code[end:].split("\n", 1)[0].strip()
        if after and not after.startswith("#"):
            continue
        if _top_level_comma(args):
            return _violation(
                source,
                _line(code, match.start()),
                "python-assert-tuple",
                "assert con una tupla nunca falla; separa el mensaje con coma afuera",
            )
    return None


def _python_get_none(source: SourceFile) -> quality.Violation | None:
    """dict.get con None explicito: el default ya es None."""
    code = _blank_strings(source.text)
    match = PY_GET_NONE.search(code)
    if not match:
        return None
    return _violation(
        source,
        _line(code, match.start()),
        "python-get-none",
        "el default de get ya es None; quita el segundo argumento",
    )


def _python_handler_body(text: str, match: re.Match[str]) -> str:
    """Cuerpo de un handler de Python por indentacion."""
    indent = len(match.group(1))
    body: list[str] = []
    for line in text[match.end() :].splitlines()[1:]:
        if not line.strip():
            body.append(line)
            continue
        if len(line) - len(line.lstrip()) <= indent:
            break
        body.append(line)
    return "\n".join(body)


def _python_broad_except(source: SourceFile) -> quality.Violation | None:
    """Un except Exception que ni loguea ni propaga deja el error en el aire."""
    code = _blank_strings(source.text)
    for match in PY_EXCEPT_BROAD.finditer(code):
        if re.search(
            r"\b(?:raise|logging)\b|\blog(?:ger)?\b|_log\b",
            _python_handler_body(code, match),
        ):
            continue
        return _violation(
            source,
            _line(code, match.start()),
            "python-except-broad",
            "except Exception sin log ni raise: nombra la excepcion o propaga",
        )
    return None


def _python_log_fstring(source: SourceFile) -> quality.Violation | None:
    """f-string en un log: se formatea aunque el log no se emita."""
    match = PY_LOGGER_FSTRING.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "python-log-fstring",
        "el f-string se arma siempre; pasa %s y los argumentos al logger",
    )


def python_hygiene_violations(files: list[SourceFile]) -> list[quality.Violation]:
    """Defaults mutables, except desnudo, finally, utcnow, HTTP, open y shell."""
    checks = (
        _python_default_mutable,
        _python_bare_except,
        _python_finally,
        _python_utcnow,
        _python_http_timeout,
        _python_open,
        _python_verify,
        _python_shell,
        _python_broad_except,
        _python_log_fstring,
        _python_bool_compare,
        _python_len_vacio,
        _python_open_encoding,
        _python_assert_tuple,
        _python_get_none,
    )
    return _collect(files, checks)


def _go_http_timeout(source: SourceFile) -> quality.Violation | None:
    """Cliente HTTP sin Timeout o uso del cliente por defecto."""
    text = source.text
    candidates: list[int] = []
    for match in GO_HTTP_CLIENT.finditer(text):
        open_at = text.find("{", match.start())
        if open_at < 0 or "Timeout" in _block(text, open_at):
            continue
        candidates.append(match.start())
        break
    for pattern in (GO_HTTP_FUNC, GO_DEFAULT_CLIENT):
        found = pattern.search(text)
        if found:
            candidates.append(found.start())
    if not candidates:
        return None
    return _violation(
        source,
        _line(text, min(candidates)),
        "go-http-sin-timeout",
        "el cliente HTTP no define Timeout y la llamada puede colgar; define Timeout",
    )


def _go_defer(source: SourceFile) -> quality.Violation | None:
    """Un defer dentro de un for se acumula hasta salir de la funcion."""
    line = _go_defer_in_loop(source.text)
    if not line:
        return None
    return _violation(
        source,
        line,
        "go-defer-en-loop",
        "el defer dentro del for se acumula hasta salir de la funcion",
    )


def _go_log_fatal(source: SourceFile) -> quality.Violation | None:
    """log.Fatal fuera de main corta el proceso sin correr los defer."""
    match = GO_LOG_FATAL.search(source.text)
    if not match or re.search(r"(?m)^package\s+main\b", source.text):
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "go-log-fatal",
        "log.Fatal corta el proceso sin correr los defer; devuelve el error",
    )


def _go_context_todo(source: SourceFile) -> quality.Violation | None:
    """context.TODO() es un marcador; en produccion va el contexto real."""
    match = GO_CONTEXT_TODO.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "go-context-todo",
        "context.TODO() nunca se cancela; recibe el contexto de la operacion",
    )


def _go_os_exit(source: SourceFile) -> quality.Violation | None:
    """os.Exit fuera de main corta el proceso sin correr los defer."""
    match = GO_OS_EXIT.search(source.text)
    if not match or re.search(r"(?m)^package\s+main\b", source.text):
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "go-os-exit",
        "os.Exit corta el proceso sin correr los defer; devuelve el error",
    )


def _go_open(source: SourceFile) -> quality.Violation | None:
    """Un archivo abierto con os.Open/Create que nunca se cierra."""
    text = source.text
    match = GO_OPEN.search(text)
    if not match:
        return None
    name = match.group(1)
    if re.search(rf"\b{re.escape(name)}\s*\.\s*Close\s*\(", text):
        return None
    return _violation(
        source,
        _line(text, match.start()),
        "go-open-sin-close",
        "el archivo abierto no se cierra en este archivo; agrega defer f.Close()",
    )


def _go_type_assert(source: SourceFile) -> quality.Violation | None:
    """Asercion de tipo sin la forma de dos valores: panic si no coincide."""
    if "mocks" in Path(source.relative).parts:
        return None
    for match in GO_TYPE_ASSERT.finditer(source.text):
        if match.group(1) == "type":
            continue
        line_start = source.text.rfind("\n", 0, match.start()) + 1
        line_end = source.text.find("\n", match.end())
        line = source.text[line_start : len(source.text) if line_end < 0 else line_end]
        if ", ok" in line or ",ok" in line or ", _" in line or ",_" in line:
            continue
        return _violation(
            source,
            _line(source.text, match.start()),
            "go-type-assert",
            "la asercion sin 'ok' hace panic si el tipo no coincide; usa la forma de dos valores",
        )
    return None


def _go_fmt_print(source: SourceFile) -> quality.Violation | None:
    """fmt.Print en un servicio: la salida va por el logger."""
    if "cmd" in Path(source.relative).parts or re.search(r"(?m)^package\s+main\b", source.text):
        return None
    match = GO_FMT_PRINT.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "go-fmt-print",
        "fmt.Print no es logging; usa el logger del servicio",
    )


def _go_context_en_struct(source: SourceFile) -> quality.Violation | None:
    """context.Context guardado en un struct: no se puede cancelar."""
    text = source.text
    for block in GO_STRUCT.finditer(text):
        open_at = text.find("{", block.start())
        if open_at < 0:
            continue
        body = _block(text, open_at)
        field = GO_CONTEXT_FIELD.search(body)
        if field:
            offset = open_at + 1 + field.start()
            return _violation(
                source,
                _line(text, offset),
                "go-context-en-struct",
                "el contexto va como parametro; guardado en el struct no se cancela",
            )
    return None


def _go_errorf(source: SourceFile) -> quality.Violation | None:
    """fmt.Errorf con el error en %v/%s: errors.Is no lo encuentra."""
    for match in GO_ERRORF.finditer(source.text):
        pattern, args = match.group(1), match.group(2)
        if "%w" in pattern or not re.search(r"\berr\b", args):
            continue
        if "%v" not in pattern and "%s" not in pattern:
            continue
        return _violation(
            source,
            _line(source.text, match.start()),
            "go-error-wrap",
            "envuelve el error con %w para que errors.Is lo encuentre",
        )
    return None


def go_hygiene_violations(files: list[SourceFile]) -> list[quality.Violation]:
    """HTTP sin timeout, defer en loop, log.Fatal, context.TODO y os.Exit."""
    checks = (
        _go_http_timeout,
        _go_defer,
        _go_log_fatal,
        _go_context_todo,
        _go_os_exit,
        _go_open,
        _go_errorf,
        _go_fmt_print,
        _go_context_en_struct,
        _go_type_assert,
    )
    return _collect(files, checks)


def _java_string_equality(source: SourceFile) -> quality.Violation | None:
    """Comparar un String con == compara referencias, no contenido."""
    match = JAVA_STRING_EQUALITY.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "java-string-igualdad",
        "== compara referencias; para texto usa equals o Objects.equals",
    )


def _java_hashcode(source: SourceFile) -> quality.Violation | None:
    """Equals sin hashCode rompe HashMap y HashSet."""
    match = JAVA_EQUALS.search(source.text)
    if not match or JAVA_HASHCODE.search(source.text):
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "java-equals-sin-hashcode",
        "si defines equals, define hashCode o el objeto no sirve como clave",
    )


def _java_new_date(source: SourceFile) -> quality.Violation | None:
    """New Date() es mutable y sin zona horaria."""
    match = JAVA_NEW_DATE.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "java-new-date",
        "new Date es mutable y sin zona; usa Instant o LocalDate",
    )


def _java_finalize(source: SourceFile) -> quality.Violation | None:
    """finalize() esta deprecado y no garantiza liberar recursos."""
    match = JAVA_FINALIZE.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "java-finalize",
        "finalize no garantiza nada; usa try-with-resources o un close explicito",
    )


def _java_optional(source: SourceFile) -> quality.Violation | None:
    """Optional.get() sin ninguna comprobacion del mismo Optional."""
    text = source.text
    for decl in JAVA_OPTIONAL_DECL.finditer(text):
        name = re.escape(decl.group(1))
        if not re.search(rf"\b{name}\s*\.\s*get\s*\(", text):
            continue
        safe = re.search(
            rf"\b{name}\s*\.\s*(?:isPresent|isEmpty|ifPresent|orElse|orElseThrow|map|flatMap)\b",
            text,
        )
        if safe:
            continue
        return _violation(
            source,
            _line(text, decl.start()),
            "java-optional-get",
            "Optional.get sin chequeo lanza si esta vacio; usa orElse u orElseThrow",
        )
    return None


def java_hygiene_violations(files: list[SourceFile]) -> list[quality.Violation]:
    """printStackTrace, System.out en un bean, catch Throwable, SimpleDateFormat y == de String."""
    reglas = (
        (
            JAVA_PRINT_STACK,
            "java-print-stack-trace",
            "printStackTrace no va a produccion; loguea con el logger",
        ),
        (
            JAVA_CATCH_THROWABLE,
            "java-catch-throwable",
            "catch (Throwable) atrapa Error; atrapa la excepcion concreta",
        ),
        (
            JAVA_SIMPLE_DATE,
            "java-simple-date-format",
            "SimpleDateFormat no es thread-safe; usa DateTimeFormatter",
        ),
    )
    out: list[quality.Violation] = []
    for source in files:
        for pattern, rule, message in reglas:
            match = pattern.search(source.text)
            if match:
                out.append(_violation(source, _line(source.text, match.start()), rule, message))
        # En una CLI imprimir es la salida; en un bean de Spring es un error.
        printed = JAVA_SYSTEM_OUT.search(source.text)
        if printed and JAVA_SPRING.search(source.text):
            out.append(
                _violation(
                    source,
                    _line(source.text, printed.start()),
                    "java-system-out",
                    "System.out/err no va en un bean; usa el logger",
                )
            )
    out.extend(
        _collect(
            files,
            (
                _java_string_equality,
                _java_optional,
                _java_new_date,
                _java_finalize,
                _java_hashcode,
            ),
        )
    )
    return out


def _ts_console(source: SourceFile) -> quality.Violation | None:
    """console.log en produccion: ruido que queda en los logs."""
    match = TS_CONSOLE.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "ts-console-produccion",
        "console.log en produccion ensucia la salida; usa el logger",
    )


def _ts_debugger(source: SourceFile) -> quality.Violation | None:
    """Un debugger deja el proceso colgado."""
    match = TS_DEBUGGER.search(source.text)
    if not match:
        return None
    return _violation(
        source,
        _line(source.text, match.start()),
        "ts-debugger",
        "el debugger corta la ejecucion; quitalo antes de mergear",
    )


def typescript_hygiene_violations(files: list[SourceFile]) -> list[quality.Violation]:
    """console.log y debugger olvidados en produccion."""
    return _collect(files, (_ts_console, _ts_debugger))


def _rust_production(source: SourceFile) -> str:
    """Texto hasta el modulo de tests: lo de adentro no es produccion."""
    match = re.search(r"(?m)^\s*#\[cfg\(test\)\]", source.text)
    return source.text[: match.start()] if match else source.text


def _rust_dbg(source: SourceFile) -> quality.Violation | None:
    """Un dbg! imprime y devuelve el valor: es un resto de depuracion."""
    text = _rust_production(source)
    match = RUST_DBG.search(text)
    if not match:
        return None
    return _violation(
        source,
        _line(text, match.start()),
        "rust-dbg",
        "dbg! es un resto de depuracion; usa tracing o quitalo",
    )


def _rust_todo(source: SourceFile) -> quality.Violation | None:
    """todo!/unimplemented! en produccion panic cuando se ejecuta."""
    text = _rust_production(source)
    match = RUST_TODO.search(text)
    if not match:
        return None
    return _violation(
        source,
        _line(text, match.start()),
        "rust-todo",
        "todo! y unimplemented! hacen panic en produccion; devuelve un error",
    )


def rust_hygiene_violations(files: list[SourceFile]) -> list[quality.Violation]:
    """Los dbg! y todo! olvidados en produccion."""
    return _collect(files, (_rust_dbg, _rust_todo))


def _language_rules(main: list[SourceFile], language: str) -> list[quality.Violation]:
    """Reglas de higiene propias de cada lenguaje."""
    if language == "python":
        return identity_violations(main, language) + python_hygiene_violations(main)
    if language == "go":
        return go_hygiene_violations(main)
    if language == "java":
        return java_hygiene_violations(main)
    if language == "typescript":
        return typescript_hygiene_violations(main)
    if language == "rust":
        return rust_hygiene_violations(main)
    return []


def analyze(root: Path, language: str) -> list[quality.Violation]:
    """Corre las reglas de exigencia de un lenguaje dentro del proyecto."""
    files = discover(root, language)
    if not files:
        return []
    main = [source for source in files if not source.is_test]
    out: list[quality.Violation] = []
    out.extend(empty_catch_violations(main, language))
    out.extend(_language_rules(main, language))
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
