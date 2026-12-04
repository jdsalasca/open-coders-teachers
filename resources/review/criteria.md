# Criterios de revisión de Teacher

Estas instrucciones son para el agente que revisa PRs con Teacher. El objetivo no
es sumar observaciones: es que cada hallazgo sea **reproducible, entendible y
accionable**, y que las sugerencias de diseño nazcan de un caso concreto.

Antes de recomendar una abstracción, seguí **un caso de inicio a fin**: una
entrada real, el estado que la acompaña, el camino que recorre y el efecto que
produce. Si no podés contar ese caso, todavía no tenés un hallazgo: tenés una
impresión.

## Orden de trabajo

1. Elegí un caso concreto (site, modo, unidad, actor, payload).
2. Trazá el dato desde que entra hasta que se usa o se guarda.
3. Marcá el primer punto donde dos caminos pueden decidir distinto.
4. Escribí el test más chico que distingue el código correcto del defectuoso.
5. Recién entonces proponé el arreglo más pequeño.
6. Si el cambio solo mejora la lectura, marcalo como **sugerencia**, no como
   bloqueante.

## Criterios

### 1. Fuente de verdad

**Preguntá:** ¿de dónde sale cada dato que participa de la decisión? Si hay dos
caminos que toman la misma decisión, ¿pueden discrepar?

**Evidencia mínima:** una entrada concreta donde dos fuentes producen resultados
distintos. Mostrá el valor de cada fuente y el resultado que ve la persona.

**Ejemplo real:** el site del request y el site persistido podían elegir rangos
distintos para la misma guía. El arreglo fue resolver el **site efectivo una
vez** y pasarlo explícito a los consumidores que deben compartirlo.

**Bloquea si:** dos caminos pueden mostrar, guardar o rechazar valores distintos
para el mismo caso. **Sugerencia si:** solo hay duplicación de lectura sin
divergencia posible.

### 2. Precedencia, ausencia y fallback

**Preguntá:** ¿qué gana, cuándo se hereda y cuándo se corta la búsqueda? Tratá
como casos distintos una ausencia, un dato inválido y una desactivación
explícita.

**Evidencia mínima:** una tabla o test con `OFF` explícito, regla exacta sobre
base, colisión después de normalizar, `404`, documento inválido y fallo
transitorio. El test debe afirmar **qué regla ganó**, no solo que no explotó.

**Ejemplo real:** perder un `OFF` o un `enforce: false` hacía heredar una regla
más restrictiva. Un `200` con JSON `null` no es lo mismo que un `404`: cambia la
caché y la recuperación.

**Bloquea si:** un caso puede heredar una política más restrictiva o más
permisiva sin que el test lo note. **Sugerencia si:** el orden es correcto pero
difícil de leer.

### 3. Responsabilidad y simplicidad

**Preguntá:** ¿qué responsabilidad está mezclada, qué decisión está duplicada y
qué cambio futuro obliga a editar varios lugares? Proponé el arreglo **más
chico** que lo resuelva.

**Evidencia mínima:** el lugar exacto de la duplicación o mezcla y el diff mínimo
que la elimina. "Queda más limpio" no es evidencia.

**Ejemplo real:** convertir un mapa a `JsonNode` con el mapper existente eliminó
una serialización y deserialización intermedias.

**Bloquea si:** la duplicación ya produjo o puede producir una divergencia de
comportamiento. **Sugerencia si:** reduce trabajo futuro sin cambiar el contrato.

### 4. Nombres que explican decisiones

**Preguntá:** ¿el nombre oculta una distinción que importa? Si conviven varios
sitios, modos o límites, el nombre debe decir cuál es cuál.

**Evidencia mínima:** el nombre actual, las dos cosas que confunde y el nombre
propuesto. Aplicá la convención declarada por el repo; no inventes una nueva.

**Ejemplo real:** `siteId` obliga a adivinar. `requestSiteId`,
`persistedSiteId` y `effectiveSiteId` dejan leer el flujo sin reconstruirlo.
Lo mismo con `policyMode` y `legacyBounds`.

**Bloquea si:** el nombre permite confundir dos datos que producen decisiones
distintas. **Sugerencia si:** el nombre es correcto pero podría ser más claro.

### 5. Estado, errores y efectos

**Preguntá:** ¿cuál es el primer punto donde la operación puede fallar o
completarse fuera de orden? ¿Qué estado queda, qué ve el siguiente request y
puede un resultado viejo ganarle a uno nuevo?

**Evidencia mínima:** un test con reloj, ticker y barreras controlables; o una
secuencia explícita de requests. Afirmá el valor que recibe cada request, la
política publicada y **cuántos efectos** ocurrieron.

**Ejemplo real:** una recarga `ENFORCE` iniciada antes podía sobrescribir un
`OFF` publicado después. También importa si un fallo de la dependencia opcional
deja disponible la configuración legacy.

**Bloquea si:** un resultado viejo puede pisar uno nuevo, una escritura fallida
puede devolver éxito o un efecto puede duplicarse o perderse. **Sugerencia si:**
el orden es correcto pero no está cubierto por una prueba.

### 6. Tests que distinguen el código correcto del defectuoso

**Preguntá:** ¿qué implementación equivocada **todavía pasaría** con el test
actual? Describila y escribí el test más chico que falle por ese defecto.

**Evidencia mínima:** un test que falle con el defecto y pase con el arreglo.
Debe afirmar el resultado público o el efecto relevante, no una subcadena ni un
valor fabricado por el propio test.

**Ejemplos reales:**

- `findFirst()` aprobaba aunque el resultado incluyera el rango nuevo **y** el
  legacy. El test debe afirmar la cardinalidad exacta.
- Buscar `25` y `140` como subcadenas aceptaba `125–1400`. El test debe comparar
  los límites exactos.
- Un `ActionResponse` fabricado a mano no probaba el guardado. El test debe
  pasar por el endpoint y verificar el estado persistido.

**Bloquea si:** el test actual no distingue el defecto del contrato. **Sugerencia
si:** el test es correcto pero se puede simplificar.

## Reglas ejecutables

El contrato no queda solo en este documento. `tools/lintlib/review_quality.py`
y `tools/lintlib/java_quality.py` lo ejecutan, y cada hallazgo lleva la evidencia
del caso concreto.

| Regla | Bloquea | Qué comprueba |
|---|---|---|
| `exito-falso` | Sí | Sigue las salidas alcanzables de cada rama: un `raise` condicional no corta el camino que llega al éxito. |
| `escritura-sin-outbox` | Sí | El outbox contiene el mismo evento en todos los caminos que publican; si solo aparece en una rama, es una pregunta de revisión. |
| `assert-findfirst` | Sí | La cardinalidad se afirma en el mismo test y sobre la misma colección; una lista exacta también cubre. |
| `assert-subcadena` | Sí | Los límites numéricos se comparan exactos, no como subcadena. Cubre Python, Java, TypeScript, Go y Rust. |
| `comparacion-null` / `null-estatico` | Sí | En Java se usa `isNull(x)`/`nonNull(x)`; si el import estático ya existe, `Objects.isNull(x)` también se corrige. |
| `tipo-raw` | Sí | `List items` sin genérico; declara `List<T>`. |
| `tsconfig-strict` | No | Un `tsconfig.json` sin `strict` apaga el tipado. |
| `serializacion-variable` | No | Serializar y volver a parsear el mismo valor agrega una copia evitable. |
| `fuente-ambigua` | No, solo `--review` | Dos fuentes de site sin una resolución efectiva. |
| `cache-sin-orden` | No, solo `--review` | Una respuesta async escribe estado sin guarda de versión. |
| `idempotencia-sin-clave` | No, solo `--review` | Un handler de escritura no lee `Idempotency-Key` ni reutiliza la respuesta. |

Una señal sin caso reproducible se emite como **sugerencia** y no cambia el
veredicto. Un defecto probado se emite como **bloqueante** y trae entrada,
condición, resultado actual, resultado esperado, impacto y prueba mínima.

### Configuración del proyecto

En Java, `.teacher.json` declara la convención para todo el proyecto:

```json
{"java": {"nullConvention": true}}
```

Con esa configuración, una clase nueva sin imports estáticos también recibe
`comparacion-null` bloqueante. Sin configuración, Teacher detecta la convención
si al menos dos archivos del proyecto ya usan `isNull`/`nonNull`; en un proyecto
sin esa convención queda como sugerencia.

Godot separa **arranque headless** de **tests**. `--headless --quit` solo
confirma que el proyecto carga. Para dar por ejecutados los tests, el proyecto
debe declarar `tests/run_tests.gd`; si no existe, el reporte queda incompleto.

### Hook y `--skip`

- `--hook --staged` es consultivo: ejecuta el análisis, imprime el veredicto
  técnico y permite el commit. No reemplaza la validación manual ni la de CI.
- `--skip "motivo"` deja un permiso de un solo uso, ligado al árbol staged y
  con diez minutos de vigencia. El análisis estático se ejecuta igual; solo se
  omiten build y tests. El reporte lista los checks omitidos y el comando para
  completarlos.
- Un motivo vacío, un permiso vencido o un árbol staged distinto hacen que se
  ejecute la revisión normal.
- La validación manual conserva su código de salida: 1 si hay hallazgos, 2 si
  falta una herramienta o la verificación quedó incompleta.

### Cobertura por herramienta y modo

| Lenguaje | Análisis estático | Verificación nativa |
|---|---|---|
| Java | Checkstyle y PMD | Maven o Gradle: tests de contrato, persistencia y ramas de error |
| Go | Formato y `golangci-lint` | `go build` y `go test -race` |
| TypeScript y React | ESLint y formato | `tsc` cuando corresponde; tests y build declarados |
| Python | Ruff y mypy configurado | `pytest` |
| Rust | `rustfmt` y Clippy | `cargo build` y `cargo test` |
| Godot | `gdformat` y `gdlint` | Carga headless del proyecto; si falta el binario, «runtime sin verificar» |

Cada modo (`--staged`, `--base`, `--project`) reporta por separado formato,
análisis, build, tests, cobertura y verificación incompleta. Un comando que
ejecutó cero tests, un reporte ilegible y un timeout no cuentan como éxito.

## Formato obligatorio de un hallazgo bloqueante

```text
Con esta entrada y este estado: <caso concreto>.
El contrato exige: <comportamiento esperado>.
Ocurre en: <archivo:línea> porque <causa>.
El arreglo más chico es: <cambio mínimo>.
Este test distingue ambas versiones: <test que falla con el defecto y pasa con el arreglo>.
```

Sin los cinco campos no es bloqueante: es una observación.

## Formato de una sugerencia

```text
Sugerencia (no bloqueante): <cambio>.
Hace más fácil <entender|cambiar|probar> porque <motivo>.
No cambia el contrato.
```

## Antes de publicar

- [ ] Seguí un caso concreto de punta a punta; no revisé métodos aislados.
- [ ] El hallazgo tiene entrada, estado, contrato, línea y causa.
- [ ] El test propuesto falla con el defecto y pasa con el arreglo.
- [ ] El test afirma valores o efectos exactos, no subcadenas ni mocks.
- [ ] Separé bloqueantes de sugerencias; no inflé la severidad.
- [ ] No repetí lo que el owner ya declaró en el PR.
- [ ] El arreglo propuesto es el más chico que resuelve el caso.
- [ ] Los nombres propuestos respetan la convención del repo.
- [ ] Las convenciones declaradas se verifican también donde el linter externo no llega.
