"""Arquitectura, Spring, DTOs y tests de proyectos Java externos."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from lintlib import contracts, quality, solid, strictness, tickets
from lintlib.quality import Rule

PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)
IMPORT_RE = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)\s*;", re.MULTILINE)
TYPE_RE = re.compile(
    r"^\s*(?:public\s+)?(?:final\s+|abstract\s+)?(class|interface|enum|record)\s+(\w+)",
    re.MULTILINE,
)
TEST_RE = re.compile(r"^\s*@(?:Test|ParameterizedTest)\b", re.MULTILINE)
ASSERT_RE = re.compile(r"\b(assert\w*|verify|andExpect|assertThat|assertThrows|fail)\b")

FRAMEWORKS = (
    "jakarta.persistence",
    "javax.persistence",
    "org.springframework",
    "org.hibernate",
    "lombok",
)

LAYER_RULES = {
    "domain": {"web", "service", "repo", "config"},
    "service": {"web", "repo"},
    "web": {"repo"},
    "repo": {"web", "service"},
}


DOMAIN_FRAMEWORK = Rule("capas", "dominio-framework")
LAYER_DEPENDENCY = Rule("capas", "capa-dependencia")
SPRING_CONTROLLER = Rule("calidad", "spring-controller")
SPRING_SERVICE = Rule("calidad", "spring-service")
SPRING_REPO = Rule("capas", "spring-repo")
FIELD_INJECTION = Rule("calidad", "inyeccion-campo")
DTO_DOMAIN = Rule("capas", "dto-dominio")
MAPPER = Rule("srp", "mapper")
GOD_FILE = Rule("srp", "archivo-tipos")
ENTITY_EXPOSED = Rule("capas", "entidad-expuesta")
TEST_NO_ASSERT = Rule("tests", "test-sin-assert")
TEST_LARGE = Rule("tests", "test-largo")
TEST_GIANT = Rule("tests", "test-gigante")
TEST_MISSING = Rule("tests", "sin-test-unitario")
NO_TESTS = Rule("tests", "sin-tests")
TRANSACTIONAL_CONTROLLER = Rule("capas", "transaccional-en-controller")
STRING_FORMAT = Rule("calidad", "string-format")
OPTIONAL_PRESENT = Rule("calidad", "optional-is-present")
NULL_LAMBDA = Rule("calidad", "null-lambda")
NULL_COMPARISON = Rule("calidad", "comparacion-null")
NULL_STATIC = Rule("calidad", "null-estatico")
RAW_TYPE = Rule("calidad", "tipo-raw")
OBJECTMAPPER_MANUAL = Rule("calidad", "serializador-manual")
DOONNEXT_SIDE_EFFECT = Rule("calidad", "doonnext-side-effect")
CLIENT_IN_LOOP = Rule("calidad", "cliente-en-loop")
ROUTINE_LONG = Rule("complejidad", "rutina-larga")
ROUTINE_COMPLEX = Rule("complejidad", "rutina-compleja")
MOCK_WITHOUT_EXTENSION = Rule("tests", "mockito-sin-extendwith")
SQL_CONCATENATION = Rule("seguridad", "sql-concatenacion")
THROW_IN_FINALLY = Rule("calidad", "throw-en-finally")
HARDCODED_SECRET = Rule("seguridad", "secreto-hardcodeado")
INSECURE_RANDOM = Rule("seguridad", "random-inseguro")
SLEEP_IN_TEST = Rule("tests", "sleep-en-test")
ENTITY_LOCATION = Rule("capas", "entidad-fuera-de-infra")
PII_LOG = Rule("calidad", "pii-en-log")
SLEEP_PRODUCTION = Rule("calidad", "sleep-en-produccion")


@dataclass(frozen=True)
class JavaType:
    """Declaracion de tipo Java con sus anotaciones inmediatas."""

    name: str
    kind: str
    annotations: str
    line: int


@dataclass(frozen=True)
class JavaFile:
    """Fuente Java con paquete, imports y tipos declarados."""

    path: Path
    relative: str
    package: str
    imports: tuple[tuple[str, int], ...]
    types: tuple[JavaType, ...]
    text: str


def _line(text: str, position: int) -> int:
    """Linea 1-based de una posicion en el texto."""
    return text.count("\n", 0, position) + 1


def _types(text: str) -> tuple[JavaType, ...]:
    """Tipos declarados y sus anotaciones de la linea anterior."""
    lines = text.splitlines()
    out: list[JavaType] = []
    for match in TYPE_RE.finditer(text):
        line = _line(text, match.start())
        annotations: list[str] = []
        index = line - 2
        while index >= 0:
            stripped = lines[index].strip()
            if stripped.startswith("@"):
                annotations.append(stripped)
                index -= 1
                continue
            break
        out.append(
            JavaType(
                name=match.group(2),
                kind=match.group(1),
                annotations=" ".join(reversed(annotations)),
                line=line,
            )
        )
    return tuple(out)


def _parse(path: Path, root: Path) -> JavaFile:
    """Lee un archivo Java y extrae su estructura basica."""
    text = path.read_text(encoding="utf-8", errors="replace")
    package = PACKAGE_RE.search(text)
    imports = tuple(
        (match.group(1), _line(text, match.start())) for match in IMPORT_RE.finditer(text)
    )
    return JavaFile(
        path=path,
        relative=path.relative_to(root).as_posix(),
        package=package.group(1) if package else "",
        imports=imports,
        types=_types(text),
        text=text,
    )


def scan(root: Path) -> list[JavaFile]:
    """Fuentes de src/main/java, ordenadas por ruta."""
    base = root / "src" / "main" / "java"
    if not base.is_dir():
        return []
    return [_parse(path, root) for path in sorted(base.rglob("*.java"))]


def scan_tests(root: Path) -> list[JavaFile]:
    """Fuentes de src/test/java, ordenadas por ruta."""
    base = root / "src" / "test" / "java"
    if not base.is_dir():
        return []
    return [_parse(path, root) for path in sorted(base.rglob("*.java"))]


def package_kind(package: str) -> str:
    """Capa de un paquete por su nombre."""
    parts = package.split(".")
    for kind in ("domain", "service", "web", "repo", "config"):
        if kind in parts:
            return kind
    return "other"


def _violation(file: JavaFile, line: int, rule: Rule, message: str) -> quality.Violation:
    """Violacion Java relativa a la raiz del proyecto."""
    return quality.Violation(
        file.relative, line, 1, rule.category, rule.name, message, "java", False
    )


def _path_violation(relative: str, line: int, rule: Rule, message: str) -> quality.Violation:
    """Violacion Java a partir de una ruta relativa."""
    return quality.Violation(relative, line, 1, rule.category, rule.name, message, "java", False)


def layer_violations(file: JavaFile) -> list[quality.Violation]:
    """Direccion de dependencias entre capas y frameworks en dominio."""
    kind = package_kind(file.package)
    out: list[quality.Violation] = []
    for imported, line in file.imports:
        target = package_kind(imported)
        if kind == "domain" and imported.startswith(FRAMEWORKS):
            message = f"el dominio importa {imported}; el dominio no conoce frameworks"
            out.append(_violation(file, line, DOMAIN_FRAMEWORK, message))
        if target in LAYER_RULES.get(kind, set()):
            message = f"{kind} importa {imported}; depende hacia {target}"
            out.append(_violation(file, line, LAYER_DEPENDENCY, message))
    return out


def _has_annotation(java_type: JavaType, *names: str) -> bool:
    """True si el tipo lleva alguna de las anotaciones."""
    return any(
        annotation.startswith(name)
        for annotation in java_type.annotations.split()
        for name in names
    )


def spring_violations(file: JavaFile) -> list[quality.Violation]:
    """Anotaciones Spring e inyeccion por constructor."""
    kind = package_kind(file.package)
    uses_spring = any(
        imported.startswith("org.springframework") for imported, _line in file.imports
    )
    out: list[quality.Violation] = []
    for java_type in file.types:
        if (
            kind == "web"
            and uses_spring
            and java_type.name.endswith("Controller")
            and not _has_annotation(java_type, "@RestController", "@Controller")
        ):
            message = f"{java_type.name} debe llevar @RestController o @Controller"
            out.append(_violation(file, java_type.line, SPRING_CONTROLLER, message))
        if (
            kind == "service"
            and uses_spring
            and java_type.name.endswith("Service")
            and not _has_annotation(java_type, "@Service")
        ):
            message = f"{java_type.name} debe llevar @Service"
            out.append(_violation(file, java_type.line, SPRING_SERVICE, message))
        if (
            java_type.kind == "interface"
            and "extends JpaRepository" in file.text
            and kind not in {"repo", "repository", "persistence"}
        ):
            message = f"{java_type.name} extiende JpaRepository fuera de repo/"
            out.append(_violation(file, java_type.line, SPRING_REPO, message))
    for match in re.finditer(r"(?m)^\s*@Autowired\b", file.text):
        message = "@Autowired en campo; usa inyeccion por constructor"
        out.append(
            _violation(
                file,
                _line(file.text, match.start()),
                FIELD_INJECTION,
                message,
            )
        )
    return out


def dto_violations(file: JavaFile) -> list[quality.Violation]:
    """DTOs que exponen tipos del dominio."""
    if "web.dto" not in file.package:
        return []
    domain = [imported for imported, _ in file.imports if ".domain." in imported]
    if not domain:
        return []
    names = ", ".join(domain[:3])
    message = f"DTO importa {len(domain)} tipos del dominio ({names}); usa DTOs propios y mappers"
    return [_violation(file, 1, DTO_DOMAIN, message)]


def mapper_violations(file: JavaFile) -> list[quality.Violation]:
    """Servicios que construyen DTOs en vez de delegar en un mapper."""
    if package_kind(file.package) != "service" or not re.search(r"new\s+Dtos\.", file.text):
        return []
    message = "el servicio construye DTOs; extrae un mapper"
    return [_violation(file, 1, MAPPER, message)]


def god_file_violations(file: JavaFile) -> list[quality.Violation]:
    """Archivos con demasiados tipos declarados (DTOs gigantes)."""
    if len(file.types) <= 10:
        return []
    message = f"archivo con {len(file.types)} tipos; separa DTOs o clases"
    return [_violation(file, 1, GOD_FILE, message)]


def entity_boundary_violations(file: JavaFile, entities: set[str]) -> list[quality.Violation]:
    """Controladores que devuelven o reciben entidades en vez de DTOs."""
    if package_kind(file.package) != "web":
        return []
    out: list[quality.Violation] = []
    for entity in entities:
        returned = re.search(
            rf"^\s*public\s+(?:List<|Optional<)?\s*{entity}\b", file.text, re.MULTILINE
        )
        received = re.search(rf"@RequestBody\s+{entity}\b", file.text)
        if returned or received:
            message = f"el web usa la entidad {entity}; expone un DTO"
            match = returned or received
            if match is not None:
                out.append(
                    _violation(
                        file,
                        _line(file.text, match.start()),
                        ENTITY_EXPOSED,
                        message,
                    )
                )
    return out


def missing_assertions(relative: str, text: str) -> list[quality.Violation]:
    """Tests sin ninguna asercion."""
    blocks = TEST_RE.split(text)
    out: list[quality.Violation] = []
    position = 0
    for block in blocks[1:]:
        start = text.find(block, position)
        position = start + len(block)
        if ASSERT_RE.search(_java_code(block)):
            continue
        message = "test sin asercion; verifica el comportamiento"
        out.append(_path_violation(relative, _line(text, start), TEST_NO_ASSERT, message))
    return out


def test_file_violations(path: Path, root: Path) -> list[quality.Violation]:
    """Tamano, cantidad de casos y aserciones de un archivo de test."""
    text = path.read_text(encoding="utf-8", errors="replace")
    relative = path.relative_to(root).as_posix()
    out: list[quality.Violation] = []
    lines = text.count("\n") + 1
    if lines > 400:
        message = f"test de {lines} lineas; divide por caso"
        out.append(_path_violation(relative, 1, TEST_LARGE, message))
    tests = len(TEST_RE.findall(_java_code(text)))
    if tests > 15:
        message = f"test con {tests} casos; divide por responsabilidad"
        out.append(_path_violation(relative, 1, TEST_GIANT, message))
    out.extend(missing_assertions(relative, text))
    if "Thread.sleep" in _java_code(text):
        out.append(
            _path_violation(
                relative,
                1,
                SLEEP_IN_TEST,
                "Thread.sleep en un test lo vuelve lento y fragil; usa un reloj o un await",
            )
        )
    if "@Mock" in _java_code(text) and "MockitoExtension" not in text:
        out.append(
            _path_violation(
                relative,
                1,
                MOCK_WITHOUT_EXTENSION,
                "usa @Mock sin @ExtendWith(MockitoExtension.class); los mocks quedan nulos",
            )
        )
    return out


def missing_unit_tests(main_files: list[JavaFile], test_names: set[str]) -> list[quality.Violation]:
    """Servicios de produccion sin un test unitario con su nombre."""
    out: list[quality.Violation] = []
    for file in main_files:
        if package_kind(file.package) != "service":
            continue
        for java_type in file.types:
            if java_type.kind != "class" or not java_type.name.endswith("Service"):
                continue
            if f"{java_type.name}Test" in test_names:
                continue
            message = f"sin {java_type.name}Test; agrega un test unitario"
            out.append(_violation(file, java_type.line, TEST_MISSING, message))
    return out


def test_violations(root: Path, main_files: list[JavaFile]) -> list[quality.Violation]:
    """Tests ausentes, gigantes o sin aserciones."""
    test_root = root / "src" / "test" / "java"
    test_files = sorted(test_root.rglob("*.java")) if test_root.is_dir() else []
    out: list[quality.Violation] = []
    if not test_files:
        out.append(_path_violation("src/test/java", 1, NO_TESTS, "no encontre tests"))
    test_names = {path.stem for path in test_files}
    for path in test_files:
        out.extend(test_file_violations(path, root))
    out.extend(missing_unit_tests(main_files, test_names))
    return out


PII_LOG_RE = re.compile(
    r"log\s*\.\s*(?:info|warn|error|debug|trace)\s*\([^;]*"
    r"\b(?:email|e-mail|mail|phone|telefono|documento|cpf|dni|address|direccion)\b",
    re.IGNORECASE,
)
SLEEP_RE = re.compile(r"Thread\s*\.\s*sleep\s*\(")
STRING_FORMAT_RE = re.compile(r"\bString\s*\.\s*format\s*\(")
OPTIONAL_PRESENT_RE = re.compile(r"Optional\s*\.\s*ofNullable\s*\([^)]*\)\s*\.\s*isPresent\s*\(")
NULL_LAMBDA_RE = re.compile(r"->\s*\w+\s*[!=]=\s*null\b")
SERIALIZER_CTOR = re.compile(r"new\s+(?:[\w.]+\.)?(?:ObjectMapper|Gson|JsonMapper)\s*\(")
CLIENT_CTOR = re.compile(
    r"new\s+(?:[\w.]+\.)?"
    r"(?:HttpClient|OkHttpClient|RestTemplate|WebClient|CloseableHttpClient|HttpURLConnection)\s*\("
)
BEAN_METHOD = re.compile(r"@Bean\b")
LOOP_OPEN = re.compile(r"\b(?:for|while)\s*\(")
METHOD_OPEN = re.compile(
    r"(?m)^\s*(?:@\w+(?:\([^)]*\))?\s*)*"
    r"(?:(?:public|private|protected|static|final|abstract|synchronized|native)\s+)*"
    r"[\w<>\[\], .?]+\s+(\w+)\s*\([^;{}]*\)\s*(?:throws [\w., ]+)?\{"
)
SQL_CONCAT_RE = re.compile(r'"[^"\n]*\b(?:select|insert|update|delete)\b[^"\n]*"\s*\+', re.I)
THROW_FINALLY_RE = re.compile(r"finally\s*\{[^}]*\bthrow\b", re.S)
SECRET_RE = re.compile(
    r'(?i)\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)\b\s*=\s*"([^"\n]{6,})"'
)
RANDOM_RE = re.compile(r"\bMath\s*\.\s*random\s*\(")
NULL_COMPARISON_RE = re.compile(
    r"(?:==|!=)\s*(?:[\s()]|\([^()]*\))*null\s*\)*"
    r"|\bnull\s*\)*\s*(?:==|!=)"
)
NULL_STATIC_RE = re.compile(r"\bObjects\s*\.\s*(isNull|nonNull)\s*\(")
RAW_TYPE_RE = re.compile(
    r"\b(List|Map|Set|Collection|Optional|Iterable|Iterator|Comparator|Function|Supplier|Consumer|Predicate)"
    r"\s+(\w+)\s*[=;,()]"
)
SENSITIVE_NAME_RE = re.compile(r"(?i)(token|secret|password|session|nonce)")
DOONNEXT_RE = re.compile(
    r"\.\s*doOnNext\s*\(\s*\w+\s*->\s*[^)]*\.(?:add|set|put|remove|sort|clear)\s*\("
)
# Capas donde una @Entity de JPA no deberia aparecer.
NON_PERSISTENCE = {"web", "controller", "service", "application"}


SECRET_MARKS = ("${", "#{", "example", "dummy", "fake", "placeholder", "test")

HitRules = tuple[tuple[re.Pattern[str], Rule, str], ...]

# Reglas de una sola coincidencia por archivo, en el orden en que se reportan.
FIRST_HIT_RULES: HitRules = (
    (
        PII_LOG_RE,
        PII_LOG,
        "el log podria exponer datos personales; registra un identificador, no el dato",
    ),
    (
        SLEEP_RE,
        SLEEP_PRODUCTION,
        "Thread.sleep en produccion bloquea el hilo; usa un scheduler o un timeout",
    ),
    (
        SQL_CONCAT_RE,
        SQL_CONCATENATION,
        "la consulta se arma por concatenacion; parametriza la query",
    ),
    (
        THROW_FINALLY_RE,
        THROW_IN_FINALLY,
        "un throw en finally descarta la excepcion original",
    ),
)

STYLE_RULES: HitRules = (
    (
        STRING_FORMAT_RE,
        STRING_FORMAT,
        "String.format depende del locale; concatena o usa placeholders del logger",
    ),
    (
        OPTIONAL_PRESENT_RE,
        OPTIONAL_PRESENT,
        "Optional.ofNullable(x).isPresent() es Objects.nonNull(x)",
    ),
    (
        DOONNEXT_RE,
        DOONNEXT_SIDE_EFFECT,
        "doOnNext con efecto sobre estado compartido; mueve el efecto o usa map",
    ),
)


def _hit(
    file: JavaFile, pattern: re.Pattern[str], rule: Rule, message: str
) -> quality.Violation | None:
    """Primera coincidencia del patron como violacion, si la hay."""
    match = pattern.search(file.text)
    if match is None:
        return None
    return _path_violation(file.relative, _line(file.text, match.start()), rule, message)


def _first_hits(file: JavaFile, rules: HitRules) -> list[quality.Violation]:
    """Una violacion por regla de primera coincidencia."""
    hits = (_hit(file, pattern, rule, message) for pattern, rule, message in rules)
    return [hit for hit in hits if hit is not None]


def _annotation_violations(file: JavaFile) -> list[quality.Violation]:
    """Anotaciones que delatan la capa equivocada."""
    out: list[quality.Violation] = []
    if Path(file.relative).name.endswith("Controller.java") and "@Transactional" in file.text:
        out.append(
            _path_violation(
                file.relative,
                _line(file.text, file.text.index("@Transactional")),
                TRANSACTIONAL_CONTROLLER,
                "el controller declara @Transactional; la transaccion pertenece al servicio",
            )
        )
    kind = package_kind(file.package)
    if "@Entity" in file.text and kind in NON_PERSISTENCE:
        out.append(
            _path_violation(
                file.relative,
                _line(file.text, file.text.index("@Entity")),
                ENTITY_LOCATION,
                f"@Entity en la capa {kind}; la persistencia va en infraestructura",
            )
        )
    return out


def _secret_violations(file: JavaFile) -> list[quality.Violation]:
    """Primer secreto literal que no parece un marcador."""
    for secret in SECRET_RE.finditer(file.text):
        if any(mark in secret.group(1) for mark in SECRET_MARKS):
            continue
        return [
            _path_violation(
                file.relative,
                _line(file.text, secret.start()),
                HARDCODED_SECRET,
                "secreto literal en el codigo; va en configuracion o secreto del scope",
            )
        ]
    return []


def _sensitive_random_violations(file: JavaFile) -> list[quality.Violation]:
    """Math.random en un archivo cuyo nombre sugiere seguridad."""
    if not SENSITIVE_NAME_RE.search(Path(file.relative).name):
        return []
    return _first_hits(
        file,
        ((RANDOM_RE, INSECURE_RANDOM, "Math.random no es criptografico; usa SecureRandom"),),
    )


def _java_code(text: str) -> str:
    """Codigo Java sin comentarios ni literales, conservando los saltos de linea.

    Asi una comparacion dentro de un string o de un comentario no se reporta, y
    las lineas del hallazgo siguen siendo las del archivo original.
    """
    out: list[str] = []
    index = 0
    size = len(text)
    while index < size:
        if text.startswith('"""', index):
            end = text.find('"""', index + 3)
            end = size if end < 0 else end + 3
            out.append("".join("\n" if item == "\n" else " " for item in text[index:end]))
            index = end
            continue
        if text[index] in {'"', "'"}:
            quote = text[index]
            end = index + 1
            while end < size and text[end] != quote:
                end += 2 if text[end] == "\\" else 1
            out.append(" ")
            index = min(end, size - 1) + 1
            continue
        if text.startswith("//", index):
            end = text.find("\n", index)
            end = size if end < 0 else end
            out.append(" " * (end - index))
            index = end
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            end = size if end < 0 else end + 2
            out.append("".join("\n" if item == "\n" else " " for item in text[index:end]))
            index = end
            continue
        out.append(text[index])
        index += 1
    return "".join(out)


NULL_COMPARISON_MESSAGE = (
    "compara con isNull(x)/nonNull(x) e importa java.util.Objects de forma estatica"
)
NULL_COMPARISON_MESSAGE_STATIC = "usa el import estatico ya declarado: isNull(x) o nonNull(x)"
NULL_LAMBDA_MESSAGE = "en un predicado usa Objects::isNull o Objects::nonNull"
NULL_STATIC_MESSAGE = "usa {name}(x) del import estatico en vez de Objects.{name}(x)"


def _java_block(code: str, open_at: int) -> str:
    """Contenido entre llaves desde la apertura."""
    depth = 0
    for index in range(open_at, len(code)):
        if code[index] == "{":
            depth += 1
        elif code[index] == "}":
            depth -= 1
            if depth == 0:
                return code[open_at + 1 : index]
    return code[open_at + 1 :]


def _blocks(code: str, opener: re.Pattern[str]) -> list[tuple[int, int]]:
    """Rangos de los bloques que abren las coincidencias del patron."""
    out: list[tuple[int, int]] = []
    for match in opener.finditer(code):
        brace = code.find("{", match.end())
        if brace < 0:
            continue
        out.append((brace, brace + len(_java_block(code, brace)) + 2))
    return out


def _inside(position: int, ranges: list[tuple[int, int]]) -> bool:
    """True si la posicion cae dentro de alguno de los rangos."""
    return any(start < position < end for start, end in ranges)


def _construction_violations(file: JavaFile) -> list[quality.Violation]:
    """Serializadores y clientes: construccion en el borde, no por iteracion.

    Se resuelve por tipo conocido y contexto: el nombre corto o calificado da
    lo mismo, un ``@Bean`` es el punto de ensamblaje legitimo y un cliente
    creado dentro de un bucle se reporta.
    """
    code = _java_code(file.text)
    beans = _blocks(code, BEAN_METHOD)
    loops = _blocks(code, LOOP_OPEN)
    out: list[quality.Violation] = []
    for match in SERIALIZER_CTOR.finditer(code):
        if _inside(match.start(), beans):
            continue
        out.append(
            _path_violation(
                file.relative,
                _line(code, match.start()),
                OBJECTMAPPER_MANUAL,
                "no instancies un serializador propio; usa el cliente del framework",
            )
        )
    for match in CLIENT_CTOR.finditer(code):
        if _inside(match.start(), beans) or not _inside(match.start(), loops):
            continue
        out.append(
            _path_violation(
                file.relative,
                _line(code, match.start()),
                CLIENT_IN_LOOP,
                "cliente HTTP construido dentro de un bucle; reutiliza una instancia",
            )
        )
    return out


ROUTINE_MAX_LINES = 40
ROUTINE_MAX_BRANCHES = 8
JAVA_KEYWORDS = {"if", "for", "while", "switch", "catch", "try", "synchronized"}


def _routine_violations(file: JavaFile) -> list[quality.Violation]:
    """Metodos y constructores largos o complejos, con nombre y metrica."""
    code = _java_code(file.text)
    out: list[quality.Violation] = []
    for match in METHOD_OPEN.finditer(code):
        name = match.group(1)
        if name in JAVA_KEYWORDS:
            continue
        brace = code.find("{", match.end() - 1)
        if brace < 0:
            continue
        body = _java_block(code, brace)
        lines = sum(1 for item in body.splitlines() if item.strip())
        branches = len(re.findall(r"\b(?:if|for|while|case)\b|&&|\|\|", body))
        line = _line(code, match.start())
        if lines > ROUTINE_MAX_LINES:
            out.append(
                _path_violation(
                    file.relative,
                    line,
                    ROUTINE_LONG,
                    f"{name}: {lines} lineas (maximo {ROUTINE_MAX_LINES}); "
                    "divide por responsabilidad",
                )
            )
        if branches > ROUTINE_MAX_BRANCHES:
            out.append(
                _path_violation(
                    file.relative,
                    line,
                    ROUTINE_COMPLEX,
                    f"{name}: {branches} ramas (maximo {ROUTINE_MAX_BRANCHES}); extrae pasos",
                )
            )
    return out


def _project_strict_nulls(root: Path, files: list[JavaFile]) -> bool:
    """Convencion explicita o adoptada por al menos dos archivos del proyecto."""
    try:
        data = json.loads((root / ".teacher.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    java = data.get("java") if isinstance(data, dict) else None
    if isinstance(java, dict) and java.get("nullConvention"):
        return True
    convention = {"java.util.Objects.isNull", "java.util.Objects.nonNull"}
    adopted = sum(1 for file in files if any(path in convention for path, _ in file.imports))
    return adopted >= 2


def _null_violations(file: JavaFile, strict_nulls: bool = False) -> list[quality.Violation]:
    """Comparaciones directas con null, una por cada ocurrencia.

    En un predicado (``x -> x != null``) la regla es ``null-lambda``; fuera de
    el, ``comparacion-null``. Se mira el codigo sin comentarios ni literales.
    """
    code = _java_code(file.text)
    static_imports = {
        path.rsplit(".", 1)[-1]
        for path, _ in file.imports
        if path in {"java.util.Objects.isNull", "java.util.Objects.nonNull"}
    }
    out: list[quality.Violation] = []
    for match in NULL_COMPARISON_RE.finditer(code):
        before = code[max(0, match.start() - 40) : match.start()]
        rule = NULL_LAMBDA if re.search(r"->\s*\w+\s*$", before) else NULL_COMPARISON
        if rule is NULL_LAMBDA:
            message = NULL_LAMBDA_MESSAGE
        elif static_imports:
            message = NULL_COMPARISON_MESSAGE_STATIC
        else:
            message = NULL_COMPARISON_MESSAGE
        line = _line(code, match.start())
        column = match.start() - code.rfind("\n", 0, match.start())
        out.append(
            quality.Violation(
                file.relative,
                line,
                column,
                rule.category,
                rule.name,
                message,
                "java",
                False,
                blocking=bool(static_imports or strict_nulls),
            )
        )
    for match in NULL_STATIC_RE.finditer(code):
        name = match.group(1)
        if name not in static_imports:
            continue
        out.append(
            quality.Violation(
                file.relative,
                _line(code, match.start()),
                match.start() - code.rfind("\n", 0, match.start()),
                NULL_STATIC.category,
                NULL_STATIC.name,
                NULL_STATIC_MESSAGE.format(name=name),
                "java",
                False,
            )
        )
    return out


def _raw_type_violations(file: JavaFile) -> list[quality.Violation]:
    """Declaraciones con tipos crudos, sin genericos."""
    code = _java_code(file.text)
    return [
        _path_violation(
            file.relative,
            _line(code, match.start()),
            RAW_TYPE,
            f"{match.group(1)} crudo en {match.group(2)}; declara el generico",
        )
        for match in RAW_TYPE_RE.finditer(code)
    ]


def strict_violations(file: JavaFile, strict_nulls: bool = False) -> list[quality.Violation]:
    """Reglas de exigencia que no cubre ninguna herramienta externa."""
    out: list[quality.Violation] = _annotation_violations(file)
    out.extend(_construction_violations(file))
    out.extend(_routine_violations(file))
    out.extend(_null_violations(file, strict_nulls))
    out.extend(_raw_type_violations(file))
    out.extend(_first_hits(file, FIRST_HIT_RULES))
    out.extend(_secret_violations(file))
    out.extend(_sensitive_random_violations(file))
    out.extend(_first_hits(file, STYLE_RULES))
    return out


def analyze(root: Path) -> list[quality.Violation]:
    """Analiza un proyecto Java y devuelve violaciones deterministas."""
    main_files = scan(root)
    if not main_files:
        return []
    entities = {
        java_type.name
        for file in main_files
        for java_type in file.types
        if "@Entity" in java_type.annotations
    }
    strict_nulls = _project_strict_nulls(root, main_files)
    out: list[quality.Violation] = []
    for file in main_files:
        out.extend(layer_violations(file))
        out.extend(spring_violations(file))
        out.extend(dto_violations(file))
        out.extend(mapper_violations(file))
        out.extend(god_file_violations(file))
        out.extend(entity_boundary_violations(file, entities))
        out.extend(strict_violations(file, strict_nulls))
    for file in scan_tests(root):
        out.extend(_null_violations(file))
    out.extend(test_violations(root, main_files))
    units = [solid.Unit(file.relative, file.text, file.imports) for file in main_files]
    out.extend(solid.analyze(units, "java"))
    out.extend(tickets.analyze(units, "java"))
    out.extend(contracts.analyze(root, "java"))
    out.extend(strictness.analyze(root, "java"))
    return quality.dedupe(out)
