# Contrato de calidad (obligatorio para agentes)

Todo código que escribas en este repo tiene que pasar el linter **antes** de
considerar la tarea terminada. No hay excepciones y no se ignoran warnings.

## Comando

```powershell
python tools/lint.py             # revisa todo el repo
python tools/lint.py --fix       # aplica arreglos automáticos y vuelve a revisar
python tools/lint.py --fix --unsafe  # incluye arreglos que cambian comportamiento
python tools/lint.py --audit     # vulnerabilidades en dependencias (requiere red)
python tools/lint.py --security  # secretos, patrones inseguros y dependencias
python tools/lint.py --project "ruta"  # audita un proyecto externo
python tools/lint.py --json      # resumen estructurado
python tools/lint.py <ruta> --validate  # violaciones por archivo y aspecto
python tools/lint.py <ruta> --validate --json  # el mismo reporte, JSON
python tools/lint.py <ruta> --validate --fix   # arregla lo determinista y reporta
python tools/lint.py --base develop --validate  # solo el diff contra develop
python tools/lint.py --project <ruta> --base develop --validate  # externo, diff
python tools/lint.py --project <ruta> --base develop --validate --json
python tools/lint.py --mutation  # mutation testing (Stryker)
python tools/lint.py --fast <archivo>  # un archivo, sin tests ni capas
python tools/lint.py --skip "motivo"  # permite el commit y omite build/tests
python tools/lint.py <carpeta>   # revisa una carpeta (ej. React-teacher)
python tools/lint.py <archivos>  # revisa solo esos archivos
```

Sale con código 1 si quedan problemas. El hook de git corre `--hook --staged`:
**informa el veredicto y permite el commit**, porque el hook es consultivo. La
validación manual y CI (`.github/workflows/ci.yml`) conservan los códigos 1 y 2.
El gate también pasa `ruff` sobre `tools/` y `actionlint` sobre
`.github/workflows/`; si falta `actionlint`, devuelve `2`.

## Reporte por archivo

Antes de corregir, corre `python tools/lint.py <ruta> --validate`. Agrupa las
violaciones por archivo y las clasifica en `calidad`, `capas`, `nombres`,
`acoplamiento`, `srp`, `complejidad`, `imports`, `formato`, `tests` y
`cobertura`. Cada línea dice archivo, línea, regla, herramienta y si es `auto`
(la arregla `--fix`) o `manual`.

La clasificación es determinista: sale de la regla y la herramienta, no de una
heurística de IA. Ejemplos: `N802`/`naming-convention`/`TypeName` → `nombres`;
`depcruise`/`depguard`/`lint-imports`/ArchUnit → `capas`; `C901`/`cyclop` →
`complejidad`; `max-lines`/`filelength` → `srp`; `simple-import-sort`/`gci`/
`CustomImportOrder` → `imports`. Si una herramienta no da archivo y línea, la
violación se reporta a nivel de carpeta; nunca se inventa una ubicación.

`--validate --json` devuelve `total`, `summary` y una lista de `violations` con
`path`, `line`, `column`, `category`, `rule`, `message`, `tool` y `fixable`.
`--validate --fix` aplica primero los arreglos deterministas y luego reporta lo
que quede. Nombres, complejidad, capas y SRP quedan como `manual`: cambiarlos
automáticamente podría romper el diseño.

`--base <rama>` compara contra el merge-base y limita el reporte al diff de la
rama actual; `--changed` es alias. **El análisis corre sobre el commit `HEAD`,
no sobre la copia de trabajo**: si el commit rompe algo, falla aunque el archivo
local esté corregido, borrado o intacto. Las rutas salen de Git y se comprueban
dentro del árbol materializado de `HEAD`, así que la copia local no altera la
selección. El diff incluye borrados y renombres: un archivo borrado que otro
módulo sigue importando se reporta como `import-roto` (en Python los imports
salen del AST, así que un docstring o un comentario no bloquean; para tests se
mapea `FooTest.java`, `foo_test.go`, `foo.test.ts` y `test_foo.py` a su archivo
de producción). Un borrado en un módulo suma ese proyecto al análisis aunque el
diff solo edite otro. Si el diff toca un manifiesto o configuración, se audita
el proyecto completo; si no hay cambios, sale 0 con reporte vacío.

Todo modo de validación devuelve el mismo veredicto en texto, JSON y exit code:
`ok` solo es `true` cuando la evaluación fue completa y sin hallazgos; `verdict`
es `aprobado`, `bloqueado` o `incompleto`; `checks` dice qué se ejecutó por
proyecto y `unverified` qué quedó sin verificar (proyecto no reconocido, git o
herramienta ausente). Una herramienta ausente no se cuenta como hallazgo: deja
el estado en `incompleto` con exit 2.

`--ignore <regla>[:motivo]` (repetible) destraba una regla puntual: el resto del
gate sigue igual y el JSON conserva el hallazgo original en `ignored` con su
`reason`. `comando-falla` y `sin-tests-ejecutados` **no** se pueden ignorar: un
test rojo no es una excepción de política. En proyectos externos, `--staged`
audita el **contenido del índice** (no el working tree) y suma los borrados: si
el cambio elimina el último test, `sin-tests` bloquea igual. El gate del
monorepo hace lo mismo con `--staged` y `--base`: materializa el índice o `HEAD`
y no enlaza artefactos generados (`build`, `target`, `dist`).

### Verificación nativa (`--verify`)

El baseline externo es estático por defecto y lo deja dicho: `checks` incluye
`verificacion: omitida`. Con `--verify` ejecuta los comandos que el proyecto
declara, con timeout propio y sin shell: `pytest` y `mypy` (si hay config) en
Python; `tsc`, `npm test` y `npm run build` en Node; `go build` y
`go test -race` en Go; `cargo build` y `cargo test` en Rust; `mvn test` y
`./gradlew test` en Java. Reporta cada comando por separado
(`verificacion: ejecutada`). Un test rojo o un build roto bloquea como
`comando-falla`; un comando ausente deja el proyecto en `incompleto` con el
detalle en `unverified`.

Cada lenguaje tiene un control de tests obligatorio: si el proyecto no declara
un comando de tests, el resultado es `incompleto`, no `aprobado`. Cero tests
ejecutados también bloquea (`sin-tests-ejecutados`): `pytest` con exit 5 o
`no tests ran`, una suite completa de `skipped`, `go test` sin `=== RUN`, y los
conteos equivalentes de `cargo test`, `npm test` y Maven/Gradle. Las aserciones
se evalúan por caso en Python, Java, Go, TypeScript/React y Rust: un comentario,
un string o un helper que nadie llama no cuentan como evidencia.

Para proyectos externos usa `python tools/lint.py --project <ruta> --validate`
(o pasa la carpeta directo). El baseline portable no ejecuta tests ni cobertura;
los revisa de forma estática (existencia, tamaño, casos y aserciones). En Rust
aplica clippy de diseño con umbrales de 40 líneas, complejidad 8 y 4 parámetros
(`tools/rust/clippy.toml`), `missing_docs` y formato. En Java aplica Checkstyle,
PMD y un analizador de arquitectura: dominio sin JPA/Spring/Lombok, capas hacia
dentro, DTOs sin tipos del dominio, `@RestController`/`@Service`, inyección por
constructor, mappers y tests unitarios. En Python, Go y TypeScript aplica el
mismo analizador de capas, el dominio sin frameworks y tests con aserciones;
TypeScript además exige JSDoc en exports.

En TypeScript y React los alias de `tsconfig.json` (`paths`) se resuelven antes
de validar capas: `@/view/render` y `../view/render` producen el mismo hallazgo.

El chequeo de cobertura compara el reporte contra el inventario de producción
del árbol evaluado, por ruta canónica completa: dos archivos con el mismo nombre
en carpetas distintas no se confunden, y un fuente elegible ausente impide
aprobar.

### Formato y rutinas

Cada adaptador declara su formatter y lo ejecuta en modo comprobación:
Ruff Format (Python), `gofmt` (Go), Prettier (Node, si está en el proyecto),
`cargo fmt` (Rust) y Spotless (Java, cuando el `pom.xml` lo declara). Si el
formatter de Python, Go, Node o Rust no está declarado, el resultado es
`incompleto`; `--fix` lo aplica y una segunda corrida no debe generar diff.
En Java, un proyecto Maven sin `spotless-maven-plugin` y un proyecto Gradle no
quedan incompletos por formato: Maven sin Spotless conserva Checkstyle/PMD y el
analizador, y Gradle se valida con el analizador Java y Semgrep (sin
Checkstyle/PMD ni Spotless Maven).

El análisis estructural suma métricas por rutina, no solo por archivo: una
función, constructor, callback o componente de más de 40 líneas bloquea como
`rutina-larga` y más de 8 ramas como `rutina-compleja`, con el nombre de la
rutina y la métrica en el mensaje. Aplica a Python, Go, Java y TypeScript/React.

En Java, un serializador o cliente HTTP se detecta por tipo aunque el
constructor use el nombre completamente calificado. Construirlo en un método
`@Bean` es legítimo; hacerlo dentro de un bucle se reporta como
`cliente-en-loop`. Los objetos de valor (`new Money(...)`) no se marcan.

En todos los lenguajes, los puertos (`*Port`, `*UseCase`, `*Gateway`,
`*Repository`, `*Service`, `*Controller`, `*View`, `*ViewModel`, `*Presenter`,
`*Handler`) deben tener 1..4 métodos-verbo y no pueden extender interfaces de
framework. La capa de aplicación debe depender de la abstracción, no de una
clase concreta de `infrastructure`/`adapters`/`repo`.

### Contratos entre archivos

El baseline portable suma cinco chequeos deterministas que cruzan archivos. No
los ve ningún linter de un archivo solo:

| Regla | Qué detecta |
|---|---|
| `construccion-inconsistente` | el mismo builder/literal se arma en dos lugares con campos distintos y el campo que falta se lee en el proyecto |
| `roundtrip-serializacion` | serializar y volver a parsear el mismo valor (`toObject(toJsonString(...))`, `JSON.parse(JSON.stringify(...))`, `json.loads(json.dumps(...))`, etc.) |
| `enum-sin-cobertura` | un enum que los tests usan tiene valores sin mención |
| `coleccion-mutable` | un `@Value`/`record` Java expone `List`/`Map`/`Set` sin copia defensiva |
| `interfaz-funcional-rota` | una interfaz funcional (`Function`, `BiFunction`, ...) gana otro método abstracto |

Son deterministas: el mismo código da el mismo reporte, sin IA ni umbrales
mágicos. En una revisión de rama, corré
`python tools/lint.py --project <ruta> --base <rama> --validate` para ver solo
lo que introduce el cambio; el reporte completo lista la deuda previa.

### Exigencia (strictness)

Además de los contratos, el baseline marca:

- `catch` vacíos o que descartan el error en silencio.
- comparaciones `== null`/`!= null` en Java: la convención usa `Objects.isNull`/
  `Objects.nonNull` con import estático (los strings y comentarios no cuentan).
- `Collectors.toMap` sin función de merge (clave duplicada = excepción).
- `toLowerCase`/`toUpperCase` sin `Locale` explícito.
- estado estático mutable (campos, colecciones y `export let`).
- dinero en `double`/`float` (Java).
- bloques de código comentado.
- antipatrones de test: `@Disabled` sin motivo, `assertTrue(true)`,
  `Thread.sleep`, `.only`, `System.out`/`print`.
- aserciones por caso: cada test verifica por sí mismo; comentarios y strings no
  cuentan (Python, Java y Go por caso; el resto por archivo).
- seguridad: `cripto-debil`, `tls-inseguro`, `deserializacion-insegura` y
  `shell-injection` (estas cuatro son **bloqueantes**).

## Lint en cada edición

El plugin `.opencode/plugins/lint-on-edit.ts` corre `--fast` sobre el archivo que
acabas de escribir y pega el reporte en el resultado de la herramienta. Cubre
Python, TypeScript, React, Go, Java y Rust. Si el reporte aparece, corrígelo
antes de seguir; el commit volverá a verificar todo.

El análisis estructural (capas, contratos, exigencia y reglas Java) corre también
en el gate del monorepo, incluido `--fast`; una herramienta ausente ya no tapa un
hallazgo real: si hay algo que corregir, el gate bloquea igual.

Con `--staged` o `--base`, el monorepo ejecuta **todos** los controles sobre el
árbol del índice o del commit, no sobre la copia de trabajo: formatear o borrar
un archivo local no cambia el diagnóstico del mismo SHA.

## Revisión de código

Antes de revisar un PR, leé `resources/review/criteria.md`. Es el contrato de
revisión:

- Seguí **un caso concreto de punta a punta** antes de recomendar una abstracción.
- Un hallazgo **bloqueante** necesita entrada, estado, contrato, archivo:línea,
  causa, arreglo mínimo y un test que distinga el defecto del arreglo.
- Si el argumento es "queda más limpio" o no hay test que distinga, es una
  **sugerencia**, no un bloqueo.
- Tratá ausencia, dato inválido y desactivación explícita como casos distintos;
  no asumas que el fallback conserva la intención.
- Los tests afirman valores, límites o efectos exactos; una subcadena o un
  resultado fabricado no prueban el contrato.
- El contrato también se ejecuta: `review_quality` detecta éxito falso aunque el
  `return` esté fuera del `catch`, exige que el outbox contenga el evento
  publicado y afirma la cardinalidad de `findFirst` en el mismo test.
- En Java, si el archivo ya importa `isNull`/`nonNull` **o el proyecto lo usa
  en al menos dos archivos**, una comparación directa con `null` es bloqueante.
  `Objects.isNull(x)` también se cambia por el import estático.
- `--hook` es consultivo: informa el veredicto y permite el commit. La
  validación manual y CI conservan sus códigos de salida.

## Patrones y ADR

Los patrones que usa el repo están en `resources/patterns/README.md`. Si cambias
una config de arquitectura (`eslint.config.js`, `.golangci.yml`,
`checkstyle.xml`, `.dependency-cruiser.js`, `stryker.conf.json`,
`pyproject.toml`, `pom.xml`), agrega un ADR en `docs/adr/` o el PR falla.

## Proyectos externos

`--project <ruta>` detecta proyectos por manifiesto y extensión
(`package.json`, `go.mod`, `pyproject.toml`, `requirements.txt`, `pom.xml`,
`build.gradle`, `Cargo.toml`, `project.godot`) y aplica el baseline portable.
Un proyecto Java puede declarar convenciones en `.teacher.json`; por ejemplo,
`{"java": {"nullConvention": true}}` exige `isNull`/`nonNull` en todo el
proyecto.
Un root políglota se separa por lenguaje y un workspace Rust se audita una sola
vez. Además del linter, reporta fuentes de más de 400 líneas y avisa si faltan
tests, CI o README (los avisos no bloquean). Si el reporte dice que un proyecto
no se pudo verificar, **no lo reportes como limpio**: dilo.

## Skip de emergencia (solo con permiso humano)

Si un commit es urgente y el linter está bloqueando por algo que no puedes
arreglar en ese momento:

1. **Pide confirmación al humano antes de hacerlo.** Explícale qué checks vas a
   omitir, qué archivos entran y por qué no puedes corregirlos ahora.
2. Solo con su aprobación explícita:

```powershell
python tools/lint.py --skip "motivo concreto del skip"
git commit -m "..."        # el hook muestra los hallazgos y deja pasar ESTE commit
```

El análisis estático se ejecuta igual: el skip solo omite build y tests. El
permiso es de **un solo uso**, caduca en 10 minutos, está ligado al árbol staged
y queda registrado en el `lint-skip.log` del directorio git efectivo. Si el
árbol cambió o el permiso venció, corre la revisión normal.

Para el push hay dos niveles, y no son equivalentes:

```bash
TEACHER_ALLOW_PUSH=1 git push   # omite solo Teacher; prguard sigue activo
git push --no-verify            # omite todos los pre-push, incluido prguard
```

Preferí siempre el primero. El segundo también saltea la protección que evita
cerrar una PR o perder commits. El aviso que imprime
el hook es no bloqueante y dice: *"Pide confirmación del skip al humano, dile lo
que vas a permitir y el porqué antes de hacerlo."* No es una autorización
retroactiva: si el agente lo usó sin preguntar, el commit se revisa y se corrige
igual.

## TDD: primero el test

1. Escribe el test que falla (nombre en español, una intención por test).
2. Escribe el mínimo código que lo hace pasar.
3. Refactoriza; el test sigue verde.

Un cambio sin test no está terminado. El runner ejecuta las pruebas de las
seis carpetas y **falla si la cobertura baja del mínimo**. Además,
`missing_tests()` falla si una carpeta se queda sin al menos un archivo de test:

| Carpeta | Runner | Mínimo |
|---|---|---|
| `python-teacher` | pytest + pytest-cov | 60% líneas (`app/`) |
| `typescript-teacher` | vitest + v8 | 80% líneas (`model`, `controller`) |
| `React-teacher` | vitest + v8 + jsdom | 80% líneas (`model`, `viewmodel`) |
| `go-teacher` | `go test` + `go tool cover` | 50% total |
| `Java-teacher` | JUnit 5 + JaCoCo | 60% líneas |
| `Rust-teacher` | `cargo llvm-cov` | 60% líneas |

Nombres de archivo: `test_*.py`, `*.test.ts`, `*.test.tsx`, `*_test.go`,
`*Test.java`, `tests/*.rs` (y `#[cfg(test)]` en el modulo).

En PR, `diff-cover` exige 80% de cobertura en las líneas nuevas de Python,
Java, TypeScript, React y Rust; Go aún no exporta lcov.

`tools/coverage_gate.py` exige además un mínimo por archivo: 80% TS/React, 60%
Python/Java/Rust y 50% Go, sin contar composition roots ni tests.

## Límites duros por lenguaje

| Regla | Python | TypeScript | React | Go | Java | Rust |
|---|---|---|---|---|---|---|
| Línea máxima | 100 | 100 | 100 | 100 | formatter | 100 |
| Parámetros por función | 4 | 4 | 4 | 4 | 4 | 4 |
| Líneas por función | 40 stmts | 40 | 40 | 40 | 40 | 40 |
| Complejidad ciclomática | 8 | 8 | 8 | 8 | 8 | 8 |
| Doc obligatoria en API pública | sí | sí | sí | sí | sí | sí |
| Imports sin usar | error | error | error | error | error | error |
| Variables/parámetros sin usar | error | error | error | error | error | error |
| Tipos | mypy | tsc | tsc | compilador | compilador | compilador + clippy |
| Indentación | ruff format | prettier | prettier | gofmt | spotless | rustfmt |
| Orden de imports | ruff (I) | simple-import-sort | simple-import-sort | gci | google-java-format | rustfmt |
| Orden de miembros en clase | — | member-ordering | member-ordering | — | DeclarationOrder | — |
| Nombres | ruff (N, A) | naming-convention | naming-convention | revive, predeclared | checkstyle | clippy |
| Doc con descripción real | D + Google | jsdoc/require-description | jsdoc/require-description | revive exported | SummaryJavadoc | `missing_docs` |
| Sin reasignar parámetros | — | no-param-reassign | no-param-reassign | — | ParameterAssignment | — |
| Sin `init`/globales | — | — | — | gochecknoinits, gochecknoglobals | StaticVariableName | — |
| Duplicación | — | jscpd | jscpd + stylelint | dupl | — | — |
| Accesibilidad | — | — | `jsx-a11y` | — | — | — |
| Archivo/Clase grande | 400 líneas | 400 | 400 | 500 | FileLength 500, ClassFanOutComplexity | 400 líneas |
| Dependencias | — | — | knip | — | — | OSV (`Cargo.lock`) |

Configs donde viven las reglas:

- `python-teacher/pyproject.toml` (ruff + mypy + import-linter + pytest)
- `typescript-teacher/eslint.config.js` + `tsconfig.json` + `vitest.config.ts`
- `React-teacher/eslint.config.js` + `stylelint.config.js` + `knip.json`
- `go-teacher/.golangci.yml`
- `Java-teacher/config/checkstyle/checkstyle.xml` + `pom.xml`
- `Rust-teacher/Cargo.toml` + `clippy.toml` + `rustfmt.toml`

## Arquitectura: las capas no se rompen

Cada carpeta tiene una arquitectura declarada y **el linter la verifica**. Si el
import va hacia el lado equivocado, el commit falla.

`go-teacher` es el recorrido de referencia: HTTP + SQLite + paginación +
idempotencia. Los demás teachers mantienen ejemplos mínimos para no duplicar
infraestructura seis veces.

| Carpeta | Capas permitidas | Verifica |
|---|---|---|
| `python-teacher` | `domain` ← `application` ← `infrastructure` | `lint-imports` |
| `go-teacher` | `internal/domain` ← `internal/app` ← (`internal/web`, `internal/adapters`) | `depguard` |
| `Java-teacher` | `domain` ← `application` ← `infrastructure` | ArchUnit |
| `Rust-teacher` | `domain` ← `application` ← `infrastructure` | `tests/layers.rs` |
| `typescript-teacher` | `model` aislado; `controller` → `model` y `view`; `view` → `model` | `depcruise` |
| `React-teacher` | `model` ← `viewmodel` ← `view` (la vista no importa el modelo) | `depcruise` |

Reglas de dependencia:

- El dominio **no** conoce casos de uso, adaptadores, frameworks ni bases de
  datos. Habla con el exterior solo por puertos (interfaces/Protocols).
- La infraestructura implementa los puertos del dominio; no llama casos de uso.
- El composition root (`main.go`, `Main.java`, `main.ts`, `main.tsx`,
  `main.rs`) es la única pieza que conoce todas las capas.
- Prohibido crear ciclos entre módulos.

## Reglas propias de React

- **Estilos solo en `.scss`.** Un archivo `.css` en `React-teacher` es error.
  El estilo inline (`style={{ ... }}`) también.
- **Sin duplicados**: `declaration-block-no-duplicate-properties`,
  `no-duplicate-selectors`, `shorthand-property-no-redundant-values`.
- **`@use`, nunca `@import`** en SCSS.
- **Tokens**: colores, espacios y radios salen de `src/styles/_tokens.scss`.
- **Sin tipos vagos**: `{}`, `Object` y `Function` están prohibidos; define la
  forma real. `any` también es error.
- **Dependencias**: `knip` falla con dependencias sin usar o imports que no
  están declarados en `package.json`.
- **Funciones duplicadas**: `jscpd` falla con clones de 70+ tokens.
- **Accesibilidad**: `jsx-a11y` (alt, labels, roles, tabindex).
- **Sin APIs deprecadas**: `no-deprecated` (con tipos), `staticcheck` en Go y
  `-D warnings` en Rust.
- **DTOs en la API**: un controller nunca devuelve entidades de dominio (Java, Rust).
- **Puertos con nombre**: interfaces/traits de dominio terminan en `Port`; adaptadores en `Repository`.
- **Docs**: markdownlint y enlaces locales se validan en cada commit.
- **Nombres**: `ls-lint` (py/go/rs snake_case, java/tsx PascalCase).
- **Java**: PMD caza metodos/campos privados sin usar (`UnusedPrivate*`).
- **Rust**: `rustfmt` + `clippy` (`missing_docs`, `unwrap_used`, `expect_used`, `panic`, `unsafe` prohibidos) y `cargo-llvm-cov` al 60%.
- **Property tests**: una propiedad por funcion pura (Hypothesis, fast-check, quick, jqwik, proptest).
- **E2E**: `npm run e2e` en React y TypeScript (Playwright + axe) antes de tocar la vista.
- **Politica propia**: `.semgrep/rules.yml` detecta patrones concretos (fetch/axios en la vista, storage fuera de capa, env filtrado, prints y `println!`); un alias o API equivalente puede escapar.
- **Java**: compila a bytecode 21 (JDK 25) para que PIT y SpotBugs funcionen.
- **Dependencias**: `--audit` usa npm/govulncheck/pip-audit y OSV para Maven y crates.io; Dependabot es el complemento cuando el token puede leer alertas.
- **Null-safety**: `Objects.requireNonNull` (Java), errores (Go), Pydantic (Python), `no-unsafe-*` (TS), `Result` sin `unwrap` (Rust).
- **Validación**: Bean Validation en el controller Java, Pydantic en la frontera Python, Zod en TypeScript/React, `validator` en Go, serde + validator en Rust; el dominio mantiene invariantes.
- **Títulos**: 1..200 code points, sin recortar y no blancos (incluido NBSP), en dominio y frontera; Python, Java, Go y Rust devuelven DTO.
- **IDs**: los asigna el repositorio (`AtomicInteger`, lock, mutex o `AtomicU64`) y nunca el caso de uso; en producción los asigna la base de datos.

## Cómo leer el reporte

Cada línea es `archivo:línea:columna  regla  mensaje`. Corrige la causa, no
silencies la regla. Si `--fix` ya puede resolverlo (formato, imports, comillas)
no lo toques a mano: corre `--fix` primero y revisa el diff.

## Prohibido

- `# noqa`, `// eslint-disable`, `//nolint`, `@SuppressWarnings` sin justificar
  por escrito en el mismo archivo el motivo técnico.
- Bajar límites del linter o de cobertura para que pase el código.
- `style={{ ... }}` o archivos `.css` en React.
- Commits con `--no-verify`.
- Tests apagados (`.only`, `.skip`, `@Disabled`, `pytest.mark.skip`).
- Supresiones (`noqa`, `eslint-disable`, `nolint`) sin un motivo tras ` - ` o `--`.
- Mensajes de commit fuera de `tipo(scope): resumen` (los valida commitlint).
