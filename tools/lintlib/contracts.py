"""Chequeos de contrato entre archivos que ningun linter de un archivo ve.

Cada regla es determinista: parsea el codigo fuente con expresiones regulares
acotadas y solo reporta cuando puede nombrar la construccion, el campo y la
evidencia. No usa heuristicas de IA ni modelos: dos corridas dan lo mismo.

Reglas:

- ``roundtrip-serializacion``: serializar y volver a parsear el mismo valor.
- ``construccion-inconsistente``: el mismo tipo se arma en varios lugares con
  campos distintos y el campo que falta se lee en el proyecto.
- ``enum-sin-cobertura``: un valor de enum no aparece en ningun test.
- ``coleccion-mutable``: un value object Java expone una coleccion sin copia.
- ``interfaz-funcional-rota``: una interfaz funcional gana otro metodo abstracto.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from lintlib import quality, test_quality

SOURCES: dict[str, tuple[str, ...]] = {
    "java": (".java",),
    "go": (".go",),
    "python": (".py",),
    "rust": (".rs",),
    "typescript": (".ts", ".tsx", ".js", ".jsx"),
}

SKIP_DIRS = frozenset(
    {
        ".git",
        ".gradle",
        ".idea",
        ".venv",
        "__pycache__",
        "build",
        "dist",
        "generated",
        "node_modules",
        "target",
        "vendor",
    }
)

TEST_RE = re.compile(
    r"(?i)(?:^|/)(?:tests?|__tests__|spec)(?:/|$)|(?:^|/)(?:test_[^/]+|[^/]+_test)"
    r"\.[a-z]+$|(?:^|/)[^/]+\.(?:test|spec)\.[a-z]+$|(?:Test|Tests|IT|Spec)\.java$"
)

FUNCTIONAL_BASES = (
    "BiFunction",
    "BinaryOperator",
    "Callable",
    "Consumer",
    "Function",
    "Predicate",
    "Supplier",
    "UnaryOperator",
)

IGNORED_TYPES = frozenset(
    {
        "ArrayList",
        "Exception",
        "HashMap",
        "HashSet",
        "IllegalArgumentException",
        "IllegalStateException",
        "LinkedHashMap",
        "RuntimeException",
        "StringBuilder",
    }
)

ROUNDTRIP: dict[str, tuple[tuple[re.Pattern[str], str], ...]] = {
    "java": (
        (
            re.compile(r"\b(\w+)\s*\.\s*toObject\s*\(\s*\1\s*\.\s*toJsonString\s*\("),
            "toObject(toJsonString(...))",
        ),
        (
            re.compile(r"\b(\w+)\s*\.\s*readValue\s*\(\s*\1\s*\.\s*writeValueAsString\s*\("),
            "readValue(writeValueAsString(...))",
        ),
    ),
    "python": (
        (
            re.compile(r"\bjson\s*\.\s*loads\s*\(\s*json\s*\.\s*dumps\s*\("),
            "json.loads(json.dumps(...))",
        ),
    ),
    "typescript": (
        (
            re.compile(r"\bJSON\s*\.\s*parse\s*\(\s*JSON\s*\.\s*stringify\s*\("),
            "JSON.parse(JSON.stringify(...))",
        ),
    ),
    "go": (
        (
            re.compile(r"\bjson\s*\.\s*Unmarshal\s*\(\s*json\s*\.\s*Marshal\s*\("),
            "json.Unmarshal(json.Marshal(...))",
        ),
    ),
    "rust": (
        (
            re.compile(
                r"\bserde_json\s*::\s*from_str\s*\(\s*&?\s*serde_json\s*::\s*to_string\s*\("
            ),
            "from_str(&to_string(...))",
        ),
    ),
}


@dataclass(frozen=True)
class SourceFile:
    """Un archivo fuente con su ruta relativa, su texto y si es test."""

    path: Path
    relative: str
    text: str
    is_test: bool


@dataclass(frozen=True)
class Construction:
    """Una construccion con campos nombrados: builder, literal u objeto."""

    type_name: str
    fields: frozenset[str]
    relative: str
    line: int


@dataclass(frozen=True)
class EnumDecl:
    """Una declaracion de enum con sus valores y su ubicacion."""

    name: str
    values: tuple[str, ...]
    relative: str
    line: int


@dataclass(frozen=True)
class ConstructionGroup:
    """Las construcciones del mismo tipo y el contexto para compararlas."""

    type_name: str
    items: tuple[Construction, ...]
    fields: frozenset[str]
    files: tuple[SourceFile, ...]
    language: str


def _line(text: str, position: int) -> int:
    """Devuelve la linea (1-based) de una posicion del texto."""
    return text.count("\n", 0, position) + 1


def _violation(relative: str, line: int, rule: str, message: str) -> quality.Violation:
    """Construye una violacion del teacher en una linea concreta."""
    return quality.Violation(
        path=relative,
        line=max(1, line),
        column=1,
        category="calidad",
        rule=rule,
        message=message,
        tool="teacher",
        fixable=False,
    )


def _test_violation(relative: str, line: int, rule: str, message: str) -> quality.Violation:
    """Construye una violacion de la categoria de tests."""
    base = _violation(relative, line, rule, message)
    return quality.Violation(
        path=base.path,
        line=base.line,
        column=base.column,
        category="tests",
        rule=base.rule,
        message=base.message,
        tool=base.tool,
        fixable=base.fixable,
    )


def _is_test(relative: str) -> bool:
    """True si la ruta corresponde a un test y no a codigo de produccion."""
    return bool(TEST_RE.search(relative.replace("\\", "/")))


def _wanted(path: Path, exts: tuple[str, ...]) -> bool:
    """True si el archivo tiene una extension del lenguaje y no es generado."""
    if path.suffix not in exts:
        return False
    return not any(part in SKIP_DIRS for part in path.parts)


def discover(root: Path, language: str) -> list[SourceFile]:
    """Lee los archivos fuente de un lenguaje dentro del proyecto."""
    exts = SOURCES.get(language)
    if not exts:
        return []
    found: list[SourceFile] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or not _wanted(path, exts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        relative = path.relative_to(root).as_posix()
        found.append(SourceFile(path, relative, text, _is_test(relative)))
    return found


def roundtrip_violations(files: list[SourceFile], language: str) -> list[quality.Violation]:
    """Reporta serializar y volver a parsear el mismo valor."""
    out: list[quality.Violation] = []
    for source in files:
        for pattern, label in ROUNDTRIP.get(language, ()):
            match = pattern.search(source.text)
            if match is None:
                continue
            message = (
                f"serializa y vuelve a parsear el mismo valor ({label}); "
                "usa la conversion directa del cliente y evita la copia"
            )
            line = _line(source.text, match.start())
            out.append(_violation(source.relative, line, "roundtrip-serializacion", message))
            break
    return out


def _split_blocks(text: str, start: int) -> str:
    """Devuelve el cuerpo entre la primera llave y la que la cierra."""
    open_at = text.find("{", start)
    if open_at < 0:
        return ""
    depth = 0
    for index in range(open_at, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[open_at + 1 : index]
    return text[open_at + 1 :]


JAVA_BUILDER = re.compile(
    r"\b((?:[A-Z]\w*\.)*[A-Z]\w*)\s*\.\s*(?:newBuilder|builder)\s*\(\s*\)"
    r"(.*?)\.\s*build\s*\(\s*\)",
    re.S,
)
GO_LITERAL = re.compile(r"\b([A-Z]\w*)\s*\{([^{}]*)\}", re.S)
GO_FIELD = re.compile(r"(?:^|,)\s*([A-Z]\w*)\s*:")
PY_CONSTRUCT = re.compile(r"\b([A-Z]\w*)\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)", re.S)
PY_FIELD = re.compile(r"(?:^|,)\s*([a-z_]\w*)\s*=(?!=)")
RUST_LITERAL = re.compile(r"\b([A-Z]\w*)\s*\{([^{}]*)\}", re.S)
RUST_FIELD = re.compile(r"(?:^|,)\s*([a-z_]\w*)\s*:")
TS_TYPED = re.compile(r":\s*([A-Z]\w*)\s*=\s*\{([^{}]*)\}", re.S)
TS_AS = re.compile(r"\b([A-Z]\w*)\s*=\s*\{([^{}]*)\}\s*(?:as|satisfies)\s+([A-Z]\w*)", re.S)
TS_FIELD = re.compile(r"(?:^|,)\s*([A-Za-z_]\w*)\s*:")


def _chain_fields(body: str) -> frozenset[str]:
    """Extrae los setters del nivel 0 de una cadena de builder.

    Los metodos que aparecen dentro de los argumentos (``.getX()``,
    ``.stream()``) estan a profundidad mayor y no son setters.
    """
    fields: set[str] = set()
    depth = 0
    index = 0
    while index < len(body):
        char = body[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif char == "." and depth == 0:
            match = re.match(r"\.\s*([a-z]\w*)\s*\(", body[index:])
            if match is not None:
                fields.add(match.group(1))
        index += 1
    return frozenset(fields - {"build", "toBuilder"})


def _java_constructions(source: SourceFile) -> list[Construction]:
    """Extrae cadenas Lombok ``X.builder()...build()`` con sus campos."""
    out: list[Construction] = []
    for match in JAVA_BUILDER.finditer(source.text):
        fields = _chain_fields(match.group(2))
        if not fields:
            continue
        out.append(
            Construction(match.group(1), fields, source.relative, _line(source.text, match.start()))
        )
    return out


def _go_constructions(source: SourceFile) -> list[Construction]:
    """Extrae literales de struct de Go con campos nombrados."""
    out: list[Construction] = []
    for match in GO_LITERAL.finditer(source.text):
        fields = frozenset(GO_FIELD.findall(match.group(2)))
        if not fields:
            continue
        out.append(
            Construction(match.group(1), fields, source.relative, _line(source.text, match.start()))
        )
    return out


def _python_constructions(source: SourceFile) -> list[Construction]:
    """Extrae llamadas a clases con argumentos nombrados."""
    out: list[Construction] = []
    for match in PY_CONSTRUCT.finditer(source.text):
        before = source.text[: match.start()].rstrip()
        if before.endswith(("class", "def", "@")):
            continue
        fields = frozenset(PY_FIELD.findall(match.group(2)))
        if not fields or match.group(1) in IGNORED_TYPES:
            continue
        out.append(
            Construction(match.group(1), fields, source.relative, _line(source.text, match.start()))
        )
    return out


def _rust_constructions(source: SourceFile) -> list[Construction]:
    """Extrae literales de struct de Rust sin definiciones ni patrones."""
    out: list[Construction] = []
    for match in RUST_LITERAL.finditer(source.text):
        before = source.text[: match.start()].rstrip()
        if before.endswith(("struct", "enum", "union")) or before.endswith("::"):
            continue
        if ".." in match.group(2):
            continue
        fields = frozenset(RUST_FIELD.findall(match.group(2)))
        if not fields:
            continue
        out.append(
            Construction(match.group(1), fields, source.relative, _line(source.text, match.start()))
        )
    return out


def _ts_constructions(source: SourceFile) -> list[Construction]:
    """Extrae objetos de TypeScript anotados con un tipo explicito."""
    out: list[Construction] = []
    for match in TS_TYPED.finditer(source.text):
        fields = frozenset(TS_FIELD.findall(match.group(2)))
        if not fields:
            continue
        out.append(
            Construction(match.group(1), fields, source.relative, _line(source.text, match.start()))
        )
    for match in TS_AS.finditer(source.text):
        fields = frozenset(TS_FIELD.findall(match.group(2)))
        if not fields:
            continue
        out.append(
            Construction(match.group(3), fields, source.relative, _line(source.text, match.start()))
        )
    return out


def constructions(files: list[SourceFile], language: str) -> list[Construction]:
    """Extrae las construcciones con campos nombrados de un lenguaje."""
    builders = {
        "java": _java_constructions,
        "go": _go_constructions,
        "python": _python_constructions,
        "rust": _rust_constructions,
        "typescript": _ts_constructions,
    }
    builder = builders.get(language)
    if builder is None:
        return []
    out: list[Construction] = []
    for source in files:
        if not source.is_test:
            out.extend(builder(source))
    return out


def _read_pattern(language: str, field: str) -> re.Pattern[str]:
    """Patron con el que se lee un campo fuera de su construccion."""
    if language == "java":
        cap = field[:1].upper() + field[1:]
        return re.compile(rf"\bget{cap}\s*\(")
    return re.compile(rf"\.\s*{re.escape(field)}\b")


def _read_location(files: list[SourceFile], language: str, field: str) -> tuple[str, int] | None:
    """Busca la primera lectura del campo en codigo de produccion."""
    pattern = _read_pattern(language, field)
    for source in files:
        if source.is_test:
            continue
        match = pattern.search(source.text)
        if match is not None:
            return source.relative, _line(source.text, match.start())
    return None


def construction_violations(files: list[SourceFile], language: str) -> list[quality.Violation]:
    """Reporta tipos armados en varios lugares con campos distintos."""
    by_type: dict[str, list[Construction]] = defaultdict(list)
    for item in constructions(files, language):
        if item.type_name not in IGNORED_TYPES:
            by_type[item.type_name].append(item)
    out: list[quality.Violation] = []
    for type_name, items in by_type.items():
        if len(items) != 2 or len({item.relative for item in items}) != 2:
            continue
        fields = frozenset(set().union(*(item.fields for item in items)))
        if len(fields) > 12:
            continue
        group = ConstructionGroup(type_name, tuple(items), fields, tuple(files), language)
        for item in items:
            out.extend(_missing_fields(item, group))
    return quality.dedupe(out)


def _missing_fields(item: Construction, group: ConstructionGroup) -> list[quality.Violation]:
    """Reporta los campos que esta construccion omite y el proyecto lee."""
    out: list[quality.Violation] = []
    other = next((candidate for candidate in group.items if candidate.fields >= group.fields), None)
    missing = group.fields - item.fields
    if other is None or not 1 <= len(missing) <= 2:
        return out
    for field in sorted(missing):
        read = _read_location(list(group.files), group.language, field)
        if read is None:
            continue
        message = (
            f"`{group.type_name}` se construye sin `{field}` en {item.relative}:{item.line}; "
            f"en {other.relative}:{other.line} si se setea y se lee en "
            f"{read[0]}:{read[1]}. Verifica si el default es intencional"
        )
        out.append(_violation(item.relative, item.line, "construccion-inconsistente", message))
    return out


ENUMS: dict[str, tuple[re.Pattern[str], re.Pattern[str]]] = {
    "java": (
        re.compile(r"\benum\s+([A-Z]\w*)\s*\{", re.S),
        re.compile(r"(?:^|,)\s*([A-Z][A-Z0-9_]*)(?=\s*(?:\(|,|;|$))", re.M),
    ),
    "typescript": (
        re.compile(r"\benum\s+([A-Z]\w*)\s*\{", re.S),
        re.compile(r"(?:^|,)\s*([A-Za-z_]\w*)\s*(?=[,=]|$)"),
    ),
    "python": (
        re.compile(r"class\s+([A-Z]\w*)\s*\(\s*(?:enum\.)?(?:Enum|IntEnum|StrEnum)\s*\)\s*:", re.S),
        re.compile(r"^\s{2,}([A-Z][A-Z0-9_]*)\s*=", re.M),
    ),
    "rust": (
        re.compile(r"\benum\s+([A-Z]\w*)\s*\{", re.S),
        re.compile(r"(?:^|,)\s*([A-Z]\w*)(?=\s*(?:[({,=]|$))", re.M),
    ),
    "go": (
        re.compile(r"\btype\s+([A-Z]\w*)\s+int\b", re.S),
        re.compile(r"(?:^|\n)\s*([A-Z]\w*)\s+\w+\s*=\s*iota", re.M),
    ),
}


def enum_declarations(files: list[SourceFile], language: str) -> list[EnumDecl]:
    """Extrae las declaraciones de enum con sus valores."""
    patterns = ENUMS.get(language)
    if patterns is None:
        return []
    declaration, constants = patterns
    out: list[EnumDecl] = []
    for source in files:
        if source.is_test:
            continue
        for match in declaration.finditer(source.text):
            body = _split_blocks(source.text, match.start())
            if language == "java":
                body = body.split(";", 1)[0]
            values = tuple(dict.fromkeys(constants.findall(body)))
            if 2 <= len(values) <= 20:
                out.append(
                    EnumDecl(
                        match.group(1),
                        values,
                        source.relative,
                        _line(source.text, match.start()),
                    )
                )
    return out


def _enum_reference(language: str, enum: str, value: str) -> re.Pattern[str]:
    """Patron con el que un test referencia un valor del enum."""
    if language == "rust":
        return re.compile(rf"\b{re.escape(enum)}\s*::\s*{re.escape(value)}\b")
    if language == "go":
        return re.compile(rf"\b{re.escape(value)}\b")
    return re.compile(rf"\b{re.escape(enum)}\s*\.\s*{re.escape(value)}\b")


JAVA_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)


def _test_text(source: SourceFile, language: str) -> str:
    """Texto del test sin comentarios ni strings: un comentario no cubre."""
    if language == "java":
        return JAVA_COMMENT.sub("", source.text)
    return test_quality._code_only(source.text, language)


def enum_coverage_violations(files: list[SourceFile], language: str) -> list[quality.Violation]:
    """Reporta valores de enum que ningun test menciona."""
    tests = [source for source in files if source.is_test]
    if not tests:
        return []
    test_text = "\n".join(_test_text(source, language) for source in tests)
    out: list[quality.Violation] = []
    for enum in enum_declarations(files, language):
        if not re.search(rf"\b{re.escape(enum.name)}\b", test_text):
            continue
        missing = [
            value
            for value in enum.values
            if not _enum_reference(language, enum.name, value).search(test_text)
        ]
        if not missing:
            continue
        listed = ", ".join(missing[:5])
        suffix = f" y {len(missing) - 5} mas" if len(missing) > 5 else ""
        message = (
            f"`{enum.name}` tiene valores sin mencion en tests: {listed}{suffix}; "
            "la rama queda sin cubrir"
        )
        out.append(_test_violation(enum.relative, enum.line, "enum-sin-cobertura", message))
    return out


JAVA_VALUE_CLASS = re.compile(
    r"@Value\s*(?:@[\w.]+(?:\([^)]*\))?\s*)*(?:public\s+|final\s+)*class\s+([A-Z]\w*)"
)
JAVA_RECORD = re.compile(r"\brecord\s+([A-Z]\w*)\s*\(([^)]*)\)", re.S)
JAVA_COLLECTION = re.compile(
    r"(?m)^\s*(?:(?:private|protected|public)\s+)?(?:final\s+)?"
    r"(?:List|Map|Set|Collection)<[^>]*>\s+\w+\s*[;=]"
)
JAVA_COPY = re.compile(
    r"copyOf\s*\(|unmodifiable|Immutable|new\s+(?:ArrayList|HashMap|HashSet|TreeMap|TreeSet)"
    r"|\.toList\s*\(\s*\)|toUnmodifiable"
)


def java_value_object_violations(files: list[SourceFile]) -> list[quality.Violation]:
    """Reporta value objects Java que exponen una coleccion mutable."""
    out: list[quality.Violation] = []
    for source in files:
        if source.is_test:
            continue
        out.extend(_value_class(source))
        out.extend(_record(source))
    return out


def _field_name(field_text: str) -> str:
    """Nombre del campo de una declaracion de coleccion."""
    match = re.search(r"(\w+)\s*[;=]", field_text)
    return match.group(1) if match else ""


def _value_class(source: SourceFile) -> list[quality.Violation]:
    """Revisa una clase anotada con ``@Value`` de Lombok, campo por campo."""
    out: list[quality.Violation] = []
    for match in JAVA_VALUE_CLASS.finditer(source.text):
        name = match.group(1)
        body = _split_blocks(source.text, match.start())
        constructor = re.search(rf"\b{name}\s*\([^)]*\)\s*\{{", body)
        ctor_body = _split_blocks(body, constructor.start()) if constructor else ""
        for field in JAVA_COLLECTION.finditer(body):
            field_name = _field_name(field.group(0))
            assignment = re.search(rf"this\.{re.escape(field_name)}\s*=\s*([^;]+);", ctor_body)
            if assignment and JAVA_SAFE_COPY.search(assignment.group(1)):
                continue
            message = (
                f"`{name}.{field_name}` expone una coleccion compartida; "
                "copiala en el constructor con List.copyOf/Map.copyOf/Set.copyOf"
            )
            out.append(
                _violation(
                    source.relative,
                    _line(source.text, match.start() + field.start()),
                    "coleccion-mutable",
                    message,
                )
            )
    return out


JAVA_SAFE_COPY = re.compile(
    r"\b(?:List|Set|Map)\.copyOf\s*\(|"
    r"\b(?:List|Set|Map)\.of\s*\(|"
    r"\bImmutable(?:List|Set|Map)\s*\.\s*copyOf\s*\(|"
    r"\.toList\s*\(\s*\)"
)


def _ternary_parts(expr: str) -> list[str]:
    """Ramas de un ternario de primer nivel; la expresion entera si no hay."""
    depth = 0
    question = -1
    for index, char in enumerate(expr):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "?" and depth == 0 and question < 0:
            question = index
        elif char == ":" and depth == 0 and question >= 0:
            return [expr[question + 1 : index], expr[index + 1 :]]
    return [expr]


def _copy_expression_safe(expr: str, field: str) -> bool:
    """Cada rama debe copiar y no devolver la coleccion original."""
    for part in _ternary_parts(expr):
        if not JAVA_SAFE_COPY.search(part):
            return False
        stripped = re.sub(
            r"(?:List|Set|Map)\.copyOf\([^)]*\)|"
            r"\.toList\(\s*\)",
            "",
            part,
        )
        if re.search(rf"\b{re.escape(field)}\b", stripped):
            return False
    return True


JAVA_COLLECTION_COMPONENT = re.compile(r"^(?:[a-z][\w.]*\.)?(?:List|Set|Map|Collection)<")


def _split_components(raw: str) -> list[tuple[str, str]]:
    """(tipo, nombre) de los componentes de un record, por coma de primer nivel."""
    out: list[tuple[str, str]] = []
    depth = 0
    current: list[str] = []
    for char in raw:
        if char == "<":
            depth += 1
        elif char == ">":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            out.append(("".join(current).strip(), ""))
            current = []
            continue
        current.append(char)
    if current:
        out.append(("".join(current).strip(), ""))
    parsed: list[tuple[str, str]] = []
    for component, _ in out:
        match = re.search(r"(\w+)\s*$", component)
        if match:
            parsed.append((component, match.group(1)))
    return parsed


def _constructor_body(text: str, name: str, start: int) -> str:
    """Cuerpo del constructor compacto o canonico del record."""
    match = re.search(rf"\b{re.escape(name)}\s*(?:\([^)]*\))?\s*\{{", text[start:])
    if not match:
        return ""
    return _split_blocks(text, start + match.start())


def _record(source: SourceFile) -> list[quality.Violation]:
    """Revisa los componentes de un ``record`` Java uno por uno."""
    out: list[quality.Violation] = []
    for match in JAVA_RECORD.finditer(source.text):
        name = match.group(1)
        collection = [
            field
            for component, field in _split_components(match.group(2))
            if JAVA_COLLECTION_COMPONENT.search(component)
        ]
        if not collection:
            continue
        body = _constructor_body(source.text, name, match.end())
        for field in collection:
            assignments = re.findall(
                rf"(?:this\.)?{re.escape(field)}\s*(?<![=!<>])=(?!=)\s*([^;]+);",
                body,
            )
            if assignments and all(_copy_expression_safe(item, field) for item in assignments):
                continue
            message = (
                f"`{name}.{field}` expone una coleccion compartida; "
                "copiala en el constructor compacto con List.copyOf/Set.copyOf/Map.copyOf"
            )
            out.append(
                _violation(
                    source.relative,
                    _line(source.text, match.start()),
                    "coleccion-mutable",
                    message,
                )
            )
    return out


def _top_level(body: str) -> str:
    """Devuelve solo el texto del cuerpo fuera de metodos y bloques anidados."""
    out: list[str] = []
    depth = 0
    for char in body:
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(char)
    return "".join(out)


JAVA_INTERFACE = re.compile(r"\binterface\s+([A-Z]\w*)\s+extends\s+([^{]+)\{", re.S)
JAVA_ABSTRACT = re.compile(
    r"(?m)^(?!\s*(?:default|static|private|record|class|interface|enum|throw|return|new)\b)"
    r"\s*(?:[\w<>\[\],.?\s]+\s+)(\w+)\s*\([^;{]*\)\s*(?:throws[^;{]+)?;"
)


def java_functional_interface_violations(files: list[SourceFile]) -> list[quality.Violation]:
    """Reporta interfaces funcionales que ganan otro metodo abstracto."""
    out: list[quality.Violation] = []
    for source in files:
        if source.is_test:
            continue
        for match in JAVA_INTERFACE.finditer(source.text):
            if "@FunctionalInterface" in source.text[max(0, match.start() - 400) : match.start()]:
                continue
            bases = match.group(2)
            if not any(re.search(rf"\b{base}\b", bases) for base in FUNCTIONAL_BASES):
                continue
            body = _split_blocks(source.text, match.start())
            methods = JAVA_ABSTRACT.findall(_top_level(body))
            if not methods:
                continue
            message = (
                f"`{match.group(1)}` extiende una interfaz funcional y declara "
                f"`{methods[0]}`: deja de ser funcional; separa el contrato o usa una clase"
            )
            out.append(
                _violation(
                    source.relative,
                    _line(source.text, match.start()),
                    "interfaz-funcional-rota",
                    message,
                )
            )
    return out


def analyze(root: Path, language: str) -> list[quality.Violation]:
    """Corre los chequeos de contrato de un lenguaje dentro del proyecto."""
    files = discover(root, language)
    if not files:
        return []
    out: list[quality.Violation] = []
    out.extend(roundtrip_violations(files, language))
    out.extend(construction_violations(files, language))
    out.extend(enum_coverage_violations(files, language))
    if language == "java":
        out.extend(java_value_object_violations(files))
        out.extend(java_functional_interface_violations(files))
    return quality.dedupe(out)
