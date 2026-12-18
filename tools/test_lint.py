"""Autochequeo del runner: deteccion, portable, skip y canarios por lenguaje."""

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import cast
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

import check_links
import coverage_gate
import lint
from lintlib import (
    abstractions,
    architecture,
    common,
    contracts,
    java_quality,
    nullsafety,
    portable_quality,
    quality,
    refcheck,
    review_quality,
    solid,
    strictness,
    test_quality,
    tickets,
    ts_quality,
)


def check(condition: bool, message: str = "") -> None:
    """Falla el autochequeo si la condicion no se cumple."""
    if not condition:
        raise AssertionError(message)


def has_tool(name: str) -> bool:
    """True si la herramienta esta en el PATH de esta maquina."""
    return shutil.which(name) is not None


def skip_test(motivo: str) -> None:
    """Omite el test actual: skip con pytest, aviso si se corre como script."""
    if "pytest" in sys.modules:
        import pytest

        pytest.skip(motivo)
    print(f"[aviso] {motivo}")


def run(argv: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Corre una herramienta y devuelve el resultado completo."""
    return subprocess.run(  # noqa: S603 - argv fijo de los tests
        argv,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_detecta_cada_lenguaje() -> None:
    """Extensiones validas en la carpeta correcta."""
    check(lint.lang_for("python-teacher/src/app.py") == "python")
    check(lint.lang_for("typescript-teacher/src/app.tsx") == "typescript")
    check(lint.lang_for("React-teacher/src/App.tsx") == "react")
    check(lint.lang_for("go-teacher/main.go") == "go")
    check(lint.lang_for("Java-teacher/src/main/java/App.java") == "java")
    check(lint.lang_for("Rust-teacher/src/domain/task.rs") == "rust")


def test_react() -> None:
    """React comparte TS y ademas acepta SCSS."""
    check(lint.lang_for("React-teacher/src/App.module.scss") == "react")
    check(lint.lang_for("React-teacher/src/App.css") is None)


def test_ignora_extension_y_carpeta_equivocadas() -> None:
    """No adivina lenguaje por extension suelta ni por mayusculas."""
    check(lint.lang_for("AGENTS.md") is None)
    check(lint.lang_for("python-teacher/notas.txt") is None)
    check(lint.lang_for("Go-teacher/main.go") is None)
    check(lint.lang_for("typescript-teacher/app.py") is None)


def test_clasifica_css_prohibido() -> None:
    """Un .css en React-teacher se reporta como prohibido."""
    by_lang, banned = lint.classify(["React-teacher/src/App.css", "React-teacher/src/App.tsx"])
    check(list(by_lang) == ["react"])
    check(len(banned) == 1)


def test_expand_ignora_generados() -> None:
    """Una carpeta se expande sin entrar en node_modules ni dist."""
    files = lint.expand(["React-teacher"])
    check(bool(files))
    check(not [f for f in files if "node_modules" in f or f.startswith("React-teacher/dist")])


def test_descubre_proyecto_por_manifiesto() -> None:
    """Un package.json delimita un proyecto node."""
    fixture = lint.ROOT / "tools" / "fixtures" / "bad-app"
    projects = lint.discover(fixture)
    check(len(projects) == 1, f"esperaba 1 proyecto, hay {len(projects)}")
    check(projects[0].kind == "node")
    check(any(f.endswith("bad.ts") for f in projects[0].files))


def test_portable_encuentra_hallazgos() -> None:
    """El baseline portable no puede devolver cero sobre el fixture malo."""
    fixture = lint.ROOT / "tools" / "fixtures" / "bad-app"
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = lint.portable(fixture, False)
    salida = buffer.getvalue()
    if code == 2:
        skip_test("faltan herramientas del baseline portable: corre tools/setup.ps1")
        return
    check(code == 1, f"esperaba hallazgos (1), obtuve {code}")
    check("max-params" in salida, "no reporto demasiados parametros")
    check("no-unused-vars" in salida, "no reporto variable sin usar")


def test_canario_python() -> None:
    """La config de ruff de python-teacher sigue cazando violaciones."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    fixture = lint.ROOT / "tools" / "fixtures" / "bad-py" / "bad.py"
    config = lint.ROOT / "python-teacher" / "pyproject.toml"
    proc = run(
        [
            "ruff",
            "check",
            "--config",
            str(config),
            "--output-format=concise",
            str(fixture),
        ]
    )
    salida = proc.stdout + proc.stderr
    check(proc.returncode != 0, "ruff no detecto el fixture malo")
    check("PLR0913" in salida, "no reporto demasiados parametros")
    check("F401" in salida, "no reporto import sin usar")


def test_canario_go() -> None:
    """La config portable de Go sigue cazando violaciones."""
    fixture = lint.ROOT / "tools" / "fixtures" / "bad-go"
    config = lint.ROOT / "tools" / "go" / ".golangci.yml"
    proc = run(
        [
            "golangci-lint",
            "run",
            "--config",
            str(config),
            "--output.text.print-issued-lines=false",
        ],
        cwd=fixture,
    )
    salida = proc.stdout + proc.stderr
    check(proc.returncode != 0, "golangci-lint no detecto el fixture malo")
    check("argument-limit" in salida, "no reporto demasiados parametros")


def _git_repo(base: Path) -> Path:
    """Repo temporal con un archivo staged."""
    repo = base / "repo"
    repo.mkdir()
    check(run(["git", "init", "-q"], cwd=repo).returncode == 0, "git init fallo")
    check(run(["git", "config", "user.email", "t@t.t"], cwd=repo).returncode == 0)
    check(run(["git", "config", "user.name", "t"], cwd=repo).returncode == 0)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    check(run(["git", "add", "-A"], cwd=repo).returncode == 0, "git add fallo")
    return repo


def test_skip_de_un_solo_uso() -> None:
    """El skip avisa, se consume una vez y queda en el log."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = _git_repo(Path(tmp))
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = lint.write_skip("prueba de skip", repo)
            reason = lint.consume_skip(repo)
        check(code == 0, "no se creo el permiso")
        check(reason == "prueba de skip", f"motivo inesperado: {reason}")
        check(lint.consume_skip(repo) is None, "el permiso se uso dos veces")
        check("Pide confirmacion" in buffer.getvalue(), "falto el aviso al humano")


def test_skip_caducado() -> None:
    """Un skip viejo no permite el commit."""
    original = lint.SKIP_TTL
    try:
        lint.SKIP_TTL = -1
        with tempfile.TemporaryDirectory() as tmp:
            repo = _git_repo(Path(tmp))
            with contextlib.redirect_stdout(io.StringIO()):
                lint.write_skip("viejo", repo)
                usado = lint.consume_skip(repo)
    finally:
        lint.SKIP_TTL = original
    check(usado is None, "un skip caducado no debe pasar")


def test_skip_ligado_al_arbol_staged() -> None:
    """Si el arbol staged cambia, el permiso no aplica."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = _git_repo(Path(tmp))
        with contextlib.redirect_stdout(io.StringIO()):
            lint.write_skip("ligado", repo)
        (repo / "b.txt").write_text("b\n", encoding="utf-8")
        check(run(["git", "add", "-A"], cwd=repo).returncode == 0, "git add fallo")
        with contextlib.redirect_stdout(io.StringIO()):
            usado = lint.consume_skip(repo)
    check(usado is None, "un arbol distinto no debe consumir el skip")


def test_skip_sin_motivo() -> None:
    """Un motivo vacio no crea el permiso."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = _git_repo(Path(tmp))
        with contextlib.redirect_stdout(io.StringIO()):
            code = lint.write_skip("   ", repo)
    check(code == 2, "un motivo vacio debe rechazarse")


def test_tamano_de_archivo() -> None:
    """Un archivo que excede el maximo se reporta."""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "big.py").write_text("x\n" * 10, encoding="utf-8")
        lang = lint.Lang("x", "python-teacher", (".py",), (), (), max_file_lines=5)
        code, lines = lint.size_check(lang, ["big.py"], base=base)
    check(code == 1, "no detecto el archivo largo")
    check(bool(lines), "no reporto el archivo largo")


def test_slop_detecta_tests_apagados() -> None:
    """Un test enfocado no debe pasar."""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "x.test.ts").write_text('it.only("corre solo", () => {});\n', encoding="utf-8")
        code, lines = lint.slop_check(["x.test.ts"], base=base)
    check(code == 1, "no detecto el test enfocado")
    check(any(".only" in line for line in lines), "no reporto .only")


def test_slop_exige_justificacion() -> None:
    """Una supresion con motivo no es violacion."""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "x.ts").write_text(
            "// eslint-disable-next-line no-console -- lo pide la CLI\n",
            encoding="utf-8",
        )
        (base / "y.py").write_text("import os  # noqa: S603 - motivo\n", encoding="utf-8")
        code, lines = lint.slop_check(["x.ts", "y.py"], base=base)
    check(code == 0, f"marco supresiones justificadas: {lines}")


def test_check_links_detecta_rotos() -> None:
    """Un enlace local inexistente se reporta."""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "a.md").write_text("[x](no-existe.md)\n", encoding="utf-8")
        problems = check_links.check_file(base / "a.md")
    check(bool(problems), "no detecto el enlace roto")


def test_check_links_acepta_validos() -> None:
    """Un enlace a un archivo existente no es problema."""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "b.md").write_text("# Hola\n", encoding="utf-8")
        (base / "a.md").write_text("[x](b.md#hola)\n", encoding="utf-8")
        problems = check_links.check_file(base / "a.md")
    check(not problems, f"marco un enlace valido: {problems}")


def test_cada_carpeta_configurada_existe() -> None:
    """Las carpetas de LANGS existen en disco."""
    for lang in lint.LANGS:
        check((lint.ROOT / lang.folder).is_dir(), lang.folder)


def test_todos_los_lenguajes_tienen_tests() -> None:
    """El gate falla si un lenguaje se queda sin tests."""
    missing = lint.missing_tests()

    check(not missing, str(missing))


def test_discover_separa_poliglota() -> None:
    """Un root con package.json y requirements.txt no mezcla lenguajes."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "package.json").write_text("{}", encoding="utf-8")
        (root / "requirements.txt").write_text("", encoding="utf-8")
        (root / "web.ts").write_text("", encoding="utf-8")
        (root / "app.py").write_text("", encoding="utf-8")

        projects = {project.kind: project for project in lint.discover(root)}

    check(set(projects) == {"node", "python"}, str(sorted(projects)))
    check(any(name.endswith("web.ts") for name in projects["node"].files))
    check(any(name.endswith("app.py") for name in projects["python"].files))


def test_discover_funde_workspace_rust() -> None:
    """Los crates miembros no se auditan dos veces."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "Cargo.toml").write_text("[workspace]\nmembers = ['crates/a']\n")
        member = root / "crates" / "a"
        member.mkdir(parents=True)
        (member / "Cargo.toml").write_text("[package]\nname = 'a'\n")
        (member / "src").mkdir()
        (member / "src" / "lib.rs").write_text("")

        projects = [project for project in lint.discover(root) if project.kind == "rust"]

    check(len(projects) == 1, str(projects))
    check(any(name.endswith("lib.rs") for name in projects[0].files))


def test_portable_size_detecta_archivo_grande() -> None:
    """El baseline portable reporta fuentes de mas de 400 lineas."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        big = root / "big.py"
        big.write_text("x = 1\n" * 401, encoding="utf-8")
        test = root / "test_big.py"
        test.write_text("x = 1\n" * 401, encoding="utf-8")
        project = lint.Project("python", root, [big.as_posix(), test.as_posix()])

        status, lines = lint.portable_size(project)

    check(status == 1, "no detecto el archivo grande")
    check(any("big.py" in line for line in lines), str(lines))


def test_project_warnings_sin_higiene() -> None:
    """Un proyecto vacio avisa de tests, CI y README."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        project = lint.Project("python", root, [])

        warnings = lint.project_warnings(project, root)

    check("no encontre tests" in warnings, str(warnings))
    check("sin CI" in warnings, str(warnings))
    check("sin README" in warnings, str(warnings))


def test_target_flags() -> None:
    """Solo se piden los targets que existen."""
    check(lint.target_flags({"lib"}) == ["--lib"])
    check(lint.target_flags({"cdylib"}) == ["--lib"])
    check(lint.target_flags({"bin"}) == ["--bins"])
    check(lint.target_flags({"example"}) == ["--examples"])
    check(lint.target_flags(set()) == ["--all-targets"])


def test_languages_of() -> None:
    """Una ruta se clasifica por carpeta y extension."""
    check(lint.languages_of(["python-teacher/app/domain/task.py"]) == {"python"})
    check(lint.languages_of(["README.md"]) == set())


def test_missing_tests_detecta_carpetas_sin_tests() -> None:
    """Con carpetas vacias, reporta todos los lenguajes."""
    original = lint.ROOT
    original_common = common.ROOT
    with tempfile.TemporaryDirectory() as tmp:
        lint.ROOT = Path(tmp)
        common.ROOT = lint.ROOT
        try:
            for lang in lint.LANGS:
                (lint.ROOT / lang.folder).mkdir()
            missing = lint.missing_tests()
        finally:
            lint.ROOT = original
            common.ROOT = original_common

    check(len(missing) == len(lint.LANGS), str(missing))


def test_expand_normaliza_separadores() -> None:
    """Una ruta con backslash se compara igual que una con slash."""
    files = lint.expand(["typescript-teacher\\tsconfig.json"])

    check(files == ["typescript-teacher/tsconfig.json"], str(files))


def test_config_con_codigo_expande_el_proyecto() -> None:
    """Un config staged junto a codigo no se salta el gate completo."""
    by_lang = {"typescript": ["typescript-teacher/src/model/counter.ts"]}

    changed = lint.add_config_langs(
        ["typescript-teacher/tsconfig.json", "typescript-teacher/src/model/counter.ts"],
        by_lang,
    )

    check(changed, "no detecto el cambio de configuracion")
    check(
        "typescript-teacher/src/controller/counter-controller.ts" in by_lang["typescript"],
        "no expandio al proyecto completo",
    )


def test_config_solo_expande_su_lenguaje() -> None:
    """Un config de Python no dispara los demas lenguajes."""
    by_lang: dict[str, list[str]] = {}

    lint.add_config_langs(["python-teacher/pyproject.toml"], by_lang)

    check(set(by_lang) == {"python"}, f"lenguajes: {sorted(by_lang)}")
    check(len(by_lang["python"]) > 1, "no expandio al proyecto python")


def test_config_global_expande_los_cinco_lenguajes() -> None:
    """Las reglas de semgrep y el runner afectan a todos."""
    by_lang: dict[str, list[str]] = {}

    lint.add_config_langs([".semgrep/rules.yml"], by_lang)

    check(
        set(by_lang) == {lang.name for lang in lint.LANGS},
        f"lenguajes: {sorted(by_lang)}",
    )


def test_config_de_lintlib_expande_todo() -> None:
    """Un modulo del runner dispara el gate completo."""
    by_lang: dict[str, list[str]] = {}

    changed = lint.add_config_langs(["tools/lintlib/portable.py"], by_lang)

    check(changed, "no detecto el modulo")
    check(
        set(by_lang) == {lang.name for lang in lint.LANGS},
        f"lenguajes: {sorted(by_lang)}",
    )


def test_parsea_dependencias_maven() -> None:
    """El listado de Maven se convierte en coordenadas para OSV."""
    text = (
        "The following files have been resolved:\n"
        "   jakarta.validation:jakarta.validation-api:jar:3.1.1:compile -- module x\n"
        "   org.hibernate.validator:hibernate-validator:jar:9.0.1.Final:runtime -- module y\n"
    )

    check(
        lint.parse_maven_dependencies(text)
        == [
            ("jakarta.validation:jakarta.validation-api", "3.1.1"),
            ("org.hibernate.validator:hibernate-validator", "9.0.1.Final"),
        ],
        "parseo incorrecto",
    )


def test_consulta_osv() -> None:
    """La consulta batch usa el ecosistema Maven y la version."""
    expected = {"queries": [{"package": {"name": "g:a", "ecosystem": "Maven"}, "version": "1.0"}]}

    check(lint.osv_queries([("g:a", "1.0")]) == expected, "consulta incorrecta")


def test_osv_falla_si_la_respuesta_esta_incompleta() -> None:
    """Una respuesta truncada no se puede reportar como limpia."""
    packages = [("a", "1"), ("b", "2")]

    check(lint.parse_osv_response(packages, {}) is None, "sin results")
    check(lint.parse_osv_response(packages, {"results": [{"vulns": []}]}) is None, "corto")
    check(lint.parse_osv_response(packages, {"results": "x"}) is None, "tipo")


def test_osv_parsea_vulnerabilidades() -> None:
    """Una respuesta completa se convierte en filas."""
    packages = [("a", "1"), ("b", "2")]
    data = {"results": [{"vulns": [{"id": "GHSA-1"}]}, {"vulns": []}]}

    check(lint.parse_osv_response(packages, data) == ["  a@1: GHSA-1"], "parseo")


def test_parsea_cargo_lock() -> None:
    """Cargo.lock se convierte en paquetes de crates.io, sin el crate local."""
    text = """
[[package]]
name = "rust-teacher"
version = "0.1.0"

[[package]]
name = "serde"
version = "1.0.229"
source = "registry+https://github.com/rust-lang/crates.io-index"
"""

    check(lint.parse_cargo_lock(text) == [("serde", "1.0.229")], "parseo incorrecto")


def test_lcov_por_archivo() -> None:
    """LCOV se convierte en line-rate por archivo."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "lcov.info"
        path.write_text("SF:src/a.ts\nLF:10\nLH:9\nend_of_record\n", encoding="utf-8")
        rates = coverage_gate.parse_lcov(path)

    check(rates == {"src/a.ts": 90.0}, str(rates))


def test_go_deduplica_bloques() -> None:
    """El mismo bloque en dos binarios de test no baja la cobertura."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "coverage.out"
        path.write_text(
            "mode: set\na.go:1.1,2.1 2 0\na.go:1.1,2.1 2 1\nb.go:1.1,3.1 3 0\n",
            encoding="utf-8",
        )
        rates = coverage_gate.parse_go(path)

    check(rates == {"a.go": 100.0, "b.go": 0.0}, str(rates))


def test_coverage_excluye_entrypoints() -> None:
    """Los composition roots y tests no entran en el minimo por archivo."""
    check(coverage_gate.excluded("python", "python-teacher/app/main.py"))
    check(coverage_gate.excluded("go", "teachers/goteacher/cmd/api/main.go"))
    check(coverage_gate.excluded("rust", "Rust-teacher/src/main.rs"))
    check(coverage_gate.excluded("react", "React-teacher/src/main.tsx"))
    check(not coverage_gate.excluded("java", "edu/teachers/domain/Task.java"))


def test_changed_usa_merge_base() -> None:
    """--changed lista lo que introduce el diff, no lo que gano la base despues."""
    original = common.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            hooks = repo / ".empty-hooks"
            hooks.mkdir()
            identidad = [
                "-c",
                "user.email=test@example.com",
                "-c",
                "user.name=test",
                "-c",
                f"core.hooksPath={hooks}",
            ]
            check(run(["git", "init", "-q"], cwd=repo).returncode == 0, "git init fallo")
            (repo / "viejo.py").write_text("x = 1\n", encoding="utf-8")
            check(run(["git", "add", "."], cwd=repo).returncode == 0, "git add fallo")
            check(
                run(["git", *identidad, "commit", "-qm", "base"], cwd=repo).returncode == 0,
                "git commit base fallo",
            )
            (repo / "nuevo.py").write_text("y = 2\n", encoding="utf-8")
            check(run(["git", "add", "."], cwd=repo).returncode == 0, "git add fallo")
            check(
                run(["git", *identidad, "commit", "-qm", "nuevo"], cwd=repo).returncode == 0,
                "git commit nuevo fallo",
            )
            common.ROOT = repo
            got = common.changed_files("HEAD~1")
            check(got == ["nuevo.py"], f"esperaba ['nuevo.py'], obtuve {got}")
            check(
                common.changed_files("rama-que-no-existe") is None,
                "una base inexistente debe devolver None, no una lista vacia",
            )
    finally:
        common.ROOT = original


def test_parsea_ruff() -> None:
    """Ruff JSON se convierte en archivo, linea y categoria."""
    text = (
        '[{"code":"N802","filename":"app/foo.py","location":{"row":3,"column":5},'
        '"message":"funcion mal nombrada","fix":null}]'
    )
    found = quality.parse_command(
        common.Command(["ruff"], report="ruff-json"), text, 1, "python-teacher"
    )

    check(len(found) == 1, str(found))
    check(found[0].path == "python-teacher/app/foo.py", found[0].path)
    check(found[0].category == "nombres", found[0].category)
    check(found[0].line == 3, str(found[0].line))


def test_parsea_eslint() -> None:
    """ESLint JSON conserva regla, archivo y autoarreglo."""
    text = (
        '[{"filePath":"C:/repo/typescript-teacher/src/foo.ts","messages":'
        '[{"ruleId":"simple-import-sort/imports","severity":2,"line":1,'
        '"column":0,"message":"Ordena los imports",'
        '"fix":{"range":[0,1],"text":""}}]}]'
    )
    found = quality.parse_command(
        common.Command(["eslint"], report="eslint-json"), text, 1, "typescript-teacher"
    )

    check(len(found) == 1, str(found))
    check(found[0].category == "imports", found[0].category)
    check(found[0].fixable)


def test_parsea_stylelint() -> None:
    """Stylelint JSON se normaliza como nombre de variable SCSS."""
    text = (
        '[{"source":"C:/repo/React-teacher/src/a.scss","warnings":'
        '[{"line":2,"column":1,"rule":"scss/dollar-variable-pattern","text":"nombre"}]}]'
    )
    found = quality.parse_command(
        common.Command(["stylelint"], report="stylelint-json"), text, 1, "React-teacher"
    )

    check(len(found) == 1, str(found))
    check(found[0].path == "React-teacher/src/a.scss", found[0].path)
    check(found[0].category == "nombres", found[0].category)


def test_parsea_golangci() -> None:
    """golangci-lint JSON separa nombres de calidad general."""
    text = (
        '{"Issues":[{"FromLinter":"revive","Text":"var-naming: usa camelCase",'
        '"Pos":{"Filename":"internal/foo.go","Line":10,"Column":2}}]}'
    )
    found = quality.parse_command(
        common.Command(["golangci-lint"], report="golangci-json"), text, 1, "go-teacher"
    )

    check(len(found) == 1, str(found))
    check(found[0].path == "go-teacher/internal/foo.go", found[0].path)
    check(found[0].category == "nombres", found[0].category)


def test_parsea_clippy() -> None:
    """Clippy JSON lee el span primario y la sugerencia."""
    text = (
        '{"reason":"compiler-message","message":{"level":"warning",'
        '"message":"nombre poco claro","code":{"code":"clippy::module_name_repetitions"},'
        '"spans":[{"file_name":"src/foo.rs","line_start":7,"column_start":3,'
        '"is_primary":true}],"children":[{"suggested_replacement":"x"}]}}'
    )
    found = quality.parse_command(
        common.Command(["cargo"], report="clippy-json"), text, 1, "Rust-teacher"
    )

    check(len(found) == 1, str(found))
    check(found[0].path == "Rust-teacher/src/foo.rs", found[0].path)
    check(found[0].category == "nombres", found[0].category)
    check(found[0].fixable)


def test_parsea_depcruise() -> None:
    """dependency-cruiser JSON reporta la capa que se rompe."""
    text = (
        '{"summary":{"violations":[{"from":"src/model/a.ts","to":"src/view/b.ts",'
        '"rule":{"name":"modelo-aislado"},"comment":"El modelo no conoce la vista"}]}}'
    )
    found = quality.parse_command(
        common.Command(["depcruise"], report="depcruise-json"),
        text,
        1,
        "typescript-teacher",
    )

    check(len(found) == 1, str(found))
    check(found[0].category == "capas", found[0].category)
    check(found[0].path == "typescript-teacher/src/model/a.ts", found[0].path)


def test_parsea_xml_java() -> None:
    """Checkstyle, PMD y SpotBugs se leen desde XML local."""
    checkstyle = (
        '<checkstyle><file name="src/main/java/Foo.java"><error line="5" column="9"'
        ' source="com.puppycrawl.tools.checkstyle.checks.naming.TypeNameCheck"'
        ' message="mal nombre"/></file></checkstyle>'
    )
    pmd = (
        '<pmd><file name="src/main/java/Foo.java"><violation beginline="7"'
        ' begincolumn="2" rule="CyclomaticComplexity">complejo</violation></file></pmd>'
    )
    spotbugs = (
        '<BugCollection><BugInstance type="NP_NULL_ON_SOME_PATH">'
        "<LongMessage>posible null</LongMessage>"
        '<SourceLine classname="edu.teachers.Task" start="12"'
        ' sourcepath="src/main/java/edu/teachers/Task.java"/></BugInstance></BugCollection>'
    )

    names = quality.parse_xml("checkstyle-xml", checkstyle)
    complexity = quality.parse_xml("pmd-xml", pmd)
    bugs = quality.parse_xml("spotbugs-xml", spotbugs)

    check(len(names) == 1 and names[0].rule == "TypeNameCheck", str(names))
    check(
        len(complexity) == 1 and complexity[0].rule == "CyclomaticComplexity",
        str(complexity),
    )
    check(len(bugs) == 1 and bugs[0].path.endswith("Task.java"), str(bugs))


def test_parsea_tsc_y_mypy() -> None:
    """TypeScript y mypy conservan codigo de error y ubicacion."""
    tsc = quality.parse_command(
        common.Command(["tsc"], report="tsc"),
        "src/foo.ts(3,7): error TS2322: tipo incompatible",
        2,
        "typescript-teacher",
    )
    mypy = quality.parse_command(
        common.Command(["mypy"], report="mypy"),
        "app/foo.py:4:2: error: tipo incompatible  [assignment]",
        1,
        "python-teacher",
    )

    check(len(tsc) == 1 and tsc[0].rule == "TS2322", str(tsc))
    check(len(mypy) == 1 and mypy[0].rule == "assignment", str(mypy))


def test_parsea_lista_y_generico() -> None:
    """Las herramientas sin JSON se leen por archivo o path:linea."""
    files = quality.parse_command(
        common.Command(["prettier"], report="file-list"),
        "src/a.ts\nsrc/b.ts\n",
        1,
        "typescript-teacher",
    )
    generic = quality.parse_command(
        common.Command(["golangci-lint"], report="generic"),
        "internal/foo.go:12:3: mensaje",
        1,
        "go-teacher",
    )

    check(
        len(files) == 2 and all(item.category == "formato" for item in files),
        str(files),
    )
    check(len(generic) == 1, str(generic))
    check(generic[0].path == "go-teacher/internal/foo.go", generic[0].path)


def test_fallback_si_no_hay_parseo() -> None:
    """Una salida rota no se pierde: queda una violacion del comando."""
    found = quality.parse_command(
        common.Command(["ruff"], report="ruff-json"), "sin json", 1, "python-teacher"
    )

    check(len(found) == 1, str(found))
    check(found[0].path == "python-teacher", found[0].path)
    check(found[0].category == "calidad", found[0].category)


def test_categoriza_reglas() -> None:
    """Cada aspecto tiene una categoria determinista."""
    check(quality.categorize("max-lines", "eslint", "") == "srp")
    check(quality.categorize("simple-import-sort/imports", "eslint", "") == "imports")
    check(quality.categorize("cyclop", "golangci-lint", "") == "complejidad")
    check(
        quality.categorize(
            "revive",
            "golangci-lint",
            "maximum number of arguments per function exceeded",
        )
        == "complejidad"
    )
    check(quality.categorize("depguard", "golangci-lint", "") == "capas")
    check(quality.categorize("raro", "desconocido", "") == "calidad")


def test_render_agrupa_por_archivo() -> None:
    """El texto agrupa por archivo, ordena por linea y resume categorias."""
    violations = [
        quality.Violation("a/b.ts", 2, 1, "calidad", "r1", "mensaje uno", "tool", False),
        quality.Violation("a/b.ts", 1, 1, "nombres", "r2", "mensaje dos", "tool", True),
    ]
    text = quality.render_text(violations)

    check("a/b.ts" in text, text)
    check(text.index("mensaje dos") < text.index("mensaje uno"), text)
    check("calidad 1" in text and "nombres 1" in text, text)


def test_render_json_estructurado() -> None:
    """El JSON incluye total, resumen y cada violacion."""
    violations = [quality.Violation("a/b.ts", 2, 1, "calidad", "r1", "mensaje", "tool", False)]
    data = json.loads(quality.render_json(quality.Report(violations, 1)))

    check(data["total"] == 1, str(data))
    check(data["summary"] == {"calidad": 1}, str(data))
    check(data["violations"][0]["path"] == "a/b.ts", str(data))
    check(data["ok"] is False and data["verdict"] == "bloqueado", str(data))
    check(data["exit_code"] == 1, str(data))


def test_parsea_ls_lint() -> None:
    """ls-lint reporta el archivo aunque no tenga linea."""
    text = "Java-teacher/src/main/java/Bad_name.java failed for `.java` rules: pascalcase"
    found = quality.parse_generic(text, "nombres (ls-lint)")

    check(len(found) == 1, str(found))
    check(found[0].path == "Java-teacher/src/main/java/Bad_name.java", found[0].path)
    check(quality.repo_path(found[0].path, "") == found[0].path)


def test_parsea_maven_test() -> None:
    """Maven separa un fallo de test de una violacion de capas."""
    test_failure = quality.parse_command(
        common.Command(["mvn"], report="maven-test"),
        "Tests run: 5, Failures: 1, Errors: 0, Skipped: 0",
        1,
        "Java-teacher",
    )
    archunit = quality.parse_command(
        common.Command(["mvn"], report="maven-test"),
        "Architecture Violation: Class <A> depends on <B> in (TaskController.java:10)",
        1,
        "Java-teacher",
    )

    check(
        len(test_failure) == 1 and test_failure[0].category == "tests",
        str(test_failure),
    )
    check(len(archunit) == 1 and archunit[0].category == "capas", str(archunit))


def test_portable_categoriza_diseno() -> None:
    """El baseline externo separa nombres, SRP y complejidad."""
    check(quality.categorize("clippy::many_single_char_names", "clippy", "") == "nombres")
    check(quality.categorize("clippy::too_many_lines", "clippy", "") == "srp")
    check(quality.categorize("clippy::cognitive_complexity", "clippy", "") == "complejidad")
    check(quality.categorize("clippy::type_complexity", "clippy", "") == "complejidad")
    check(quality.categorize("clippy::struct_excessive_bools", "clippy", "") == "srp")


def test_portable_rutas_relativas() -> None:
    """Una ruta absoluta externa se reporta relativa a la raiz."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        target = root / "src" / "main.rs"
        target.parent.mkdir()
        target.write_text("fn main() {}", encoding="utf-8")
        violation = quality.Violation(str(target), 1, 1, "calidad", "r", "m", "test", False)

        relative = portable_quality.external_path(violation, root)

    check(relative.path == "src/main.rs", relative.path)


def test_portable_clippy_enfocado() -> None:
    """El baseline externo prioriza diseno sobre casts ruidosos."""
    lints = portable_quality.RUST_LINTS

    check("clippy::many_single_char_names" in lints)
    check("clippy::too_many_lines" in lints)
    check("clippy::cognitive_complexity" in lints)
    check("missing_docs" in lints)
    check("clippy::pedantic" not in lints)


def test_java_arquitectura() -> None:
    """Java externo exige DTOs, capas, Spring y tests."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        main = root / "src" / "main" / "java" / "com" / "x"
        for folder in ("domain", "service", "repo", "web/dto"):
            (main / folder).mkdir(parents=True)
        (main / "domain" / "User.java").write_text(
            "package com.x.domain;\n"
            "import jakarta.persistence.Entity;\n"
            "@Entity\n"
            "public class User {}\n",
            encoding="utf-8",
        )
        (main / "repo" / "UserRepository.java").write_text(
            "package com.x.repo;\n"
            "public interface UserRepository extends JpaRepository<User, Long> {}\n",
            encoding="utf-8",
        )
        (main / "service" / "UserService.java").write_text(
            "package com.x.service;\n"
            "import org.springframework.stereotype.Service;\n"
            "import com.x.repo.UserRepository;\n"
            "import com.x.web.dto.Dtos;\n"
            "public class UserService {\n"
            "  public Object crear() { return new Dtos.UserDto(1L); }\n"
            "}\n",
            encoding="utf-8",
        )
        (main / "web" / "dto" / "Dtos.java").write_text(
            "package com.x.web.dto;\n"
            "import com.x.domain.User;\n"
            "public final class Dtos {\n"
            "  public record UserDto(Long id) {}\n"
            "}\n",
            encoding="utf-8",
        )
        (main / "web" / "UserController.java").write_text(
            "package com.x.web;\n"
            "import org.springframework.web.bind.annotation.RestController;\n"
            "public class UserController {}\n",
            encoding="utf-8",
        )

        rules = {violation.rule for violation in java_quality.analyze(root)}

    check("dominio-framework" in rules, str(rules))
    check("capa-dependencia" in rules, str(rules))
    check("dto-dominio" in rules, str(rules))
    check("spring-controller" in rules, str(rules))
    check("spring-service" in rules, str(rules))
    check("mapper" in rules, str(rules))
    check("sin-tests" in rules, str(rules))
    check("sin-test-unitario" in rules, str(rules))


def test_architecture_python() -> None:
    """Python externo no permite dominio -> infraestructura ni app -> web."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        domain = root / "app" / "domain"
        app = root / "app" / "application"
        domain.mkdir(parents=True)
        app.mkdir(parents=True)
        (domain / "task.py").write_text(
            "from app.infrastructure.db import Session\n", encoding="utf-8"
        )
        (app / "service.py").write_text("from app.web.api import router\n", encoding="utf-8")

        rules = {violation.rule for violation in architecture.analyze(root, "python")}

    check("capa-dependencia" in rules, str(rules))


def test_architecture_typescript() -> None:
    """TypeScript externo mantiene lib y model fuera de paginas/componentes."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        lib = root / "src" / "lib"
        model = root / "src" / "model"
        lib.mkdir(parents=True)
        model.mkdir(parents=True)
        (lib / "api.ts").write_text('import { Home } from "../pages/Home";\n', encoding="utf-8")
        (model / "user.ts").write_text(
            'import { Avatar } from "../components/Avatar";\n', encoding="utf-8"
        )

        rules = {violation.rule for violation in architecture.analyze(root, "typescript")}

    check("capa-dependencia" in rules, str(rules))


def test_architecture_go() -> None:
    """Go externo no permite dominio -> adapters ni app -> web."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        domain = root / "internal" / "domain"
        app = root / "internal" / "app"
        domain.mkdir(parents=True)
        app.mkdir(parents=True)
        (domain / "task.go").write_text(
            'package domain\n\nimport "mod/internal/adapters/db"\n', encoding="utf-8"
        )
        (app / "service.go").write_text(
            'package app\n\nimport "mod/internal/web"\n', encoding="utf-8"
        )

        rules = {violation.rule for violation in architecture.analyze(root, "go")}

    check("capa-dependencia" in rules, str(rules))


def test_architecture_rust() -> None:
    """Rust externo no permite dominio -> infraestructura ni serde en dominio."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        domain = root / "src" / "domain"
        domain.mkdir(parents=True)
        (domain / "task.rs").write_text(
            "use crate::infrastructure::db::Repo;\nuse serde::Serialize;\n",
            encoding="utf-8",
        )

        rules = {violation.rule for violation in architecture.analyze(root, "rust")}

    check("capa-dependencia" in rules, str(rules))
    check("dominio-framework" in rules, str(rules))


def test_rust_lifetime_no_false_assert() -> None:
    """Una etiqueta 'queries no borra el resto del test."""
    text = """#[test]
fn labels() {
    let mut count = 0;
    'queries: for q in 0..3 {
        for c in 0..3 {
            count += 1;
            if count == 2 { break 'queries; }
        }
    }
    assert_eq!(count, 2);
}
"""
    check(not test_quality._rust_tests_without_assert(text), "falso test-sin-assert")


def test_calidad_de_tests() -> None:
    """Sin tests o sin aserciones no se considera limpio."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "app.py").write_text("def sumar(a, b):\n    return a + b\n", encoding="utf-8")
        missing = test_quality.analyze(root, "python")

        tests = root / "tests"
        tests.mkdir()
        (tests / "test_app.py").write_text(
            "def test_suma():\n    assert 2 == 1 + 1\n", encoding="utf-8"
        )
        ok = test_quality.analyze(root, "python")

    check(any(item.rule == "sin-tests" for item in missing), str(missing))
    check(not ok, str(ok))


def test_jsdoc_typescript() -> None:
    """Un export publico sin JSDoc se reporta."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "src" / "lib" / "api.ts"
        source.parent.mkdir(parents=True)
        source.write_text("export function request(): void {}\n", encoding="utf-8")
        missing = ts_quality.analyze(root)

        source.write_text(
            "/** Hace una peticion. */\nexport function request(): void {}\n",
            encoding="utf-8",
        )
        ok = ts_quality.analyze(root)

    check(len(missing) == 1 and missing[0].rule == "jsdoc-export", str(missing))
    check(not ok, str(ok))


def test_tsconfig_sin_strict() -> None:
    """Un tsconfig sin strict se reporta como sugerencia."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        config = root / "tsconfig.json"
        config.write_text('{"compilerOptions": {"strict": false}}', encoding="utf-8")
        found = [v for v in ts_quality.analyze(root) if v.rule == "tsconfig-strict"]
        config.write_text('{"compilerOptions": {"strict": true}}', encoding="utf-8")
        clean = [v for v in ts_quality.analyze(root) if v.rule == "tsconfig-strict"]
    check(len(found) == 1 and not found[0].blocking, str(found))
    check(not clean, str(clean))


def test_java_tipo_raw() -> None:
    """Un tipo crudo se reporta; el generico no."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "src/main/java/app/A.java"
        path.parent.mkdir(parents=True)
        path.write_text(
            "package app;\nclass A { List items; Map<String, String> ok; List<String> fine; }\n",
            encoding="utf-8",
        )
        found = [v for v in java_quality.analyze(root) if v.rule == "tipo-raw"]
    check(len(found) == 1 and found[0].blocking, str([(v.line, v.blocking) for v in found]))


def test_puertos_operacionales() -> None:
    """Un puerto con un metodo que no es operacion se reporta."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "app" / "domain" / "ports.py"
        source.parent.mkdir(parents=True)
        source.write_text(
            "from typing import Protocol\n\n"
            "class TaskRepositoryPort(Protocol):\n"
            "    def all(self) -> list[str]: ...\n",
            encoding="utf-8",
        )
        bad = abstractions.analyze(root, "python")
        source.write_text(
            "from typing import Protocol\n\n"
            "class TaskRepositoryPort(Protocol):\n"
            "    def list(self) -> list[str]: ...\n",
            encoding="utf-8",
        )
        ok = abstractions.analyze(root, "python")

    check(any(item.rule == "metodo-no-operacional" for item in bad), str(bad))
    check(not ok, str(ok))


def test_java_dip_y_framework() -> None:
    """Un servicio Java no puede depender de un repositorio de framework."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "src" / "main" / "java" / "com" / "x" / "repo"
        service = root / "src" / "main" / "java" / "com" / "x" / "service"
        repo.mkdir(parents=True)
        service.mkdir(parents=True)
        (repo / "UserRepository.java").write_text(
            "package com.x.repo;\n"
            "import org.springframework.data.jpa.repository.JpaRepository;\n"
            "public interface UserRepository extends JpaRepository<Object, Long> {}\n",
            encoding="utf-8",
        )
        (service / "UserService.java").write_text(
            "package com.x.service;\n"
            "public class UserService {\n"
            "  private final UserRepository repository;\n"
            "  public UserService(UserRepository repository) { this.repository = repository; }\n"
            "}\n",
            encoding="utf-8",
        )

        rules = {item.rule for item in abstractions.analyze(root, "java")}

    check("abstraccion-framework" in rules, str(rules))
    check("dip-framework" in rules, str(rules))


def test_ts_dip() -> None:
    """Un controlador TypeScript no importa la clase concreta del servicio."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        service = root / "src" / "service"
        controller = root / "src" / "controller"
        service.mkdir(parents=True)
        controller.mkdir(parents=True)
        (service / "user-service.ts").write_text("export class UserService {}\n", encoding="utf-8")
        (controller / "user-controller.ts").write_text(
            'import { UserService } from "../service/user-service.js";\n'
            "export const controller = new UserService();\n",
            encoding="utf-8",
        )

        rules = {item.rule for item in abstractions.analyze(root, "typescript")}

    check("dip-concreta" in rules, str(rules))


def test_puertos_go_rust() -> None:
    """Go y Rust tambien exigen metodos-verbo en sus puertos."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        go = root / "internal" / "domain" / "port.go"
        go.parent.mkdir(parents=True)
        go.write_text(
            "package domain\n\ntype RepoPort interface {\n\tAll() []string\n}\n",
            encoding="utf-8",
        )
        rust = root / "src" / "domain" / "port.rs"
        rust.parent.mkdir(parents=True)
        rust.write_text(
            "pub trait RepoPort {\n    fn all(&self) -> Vec<String>;\n}\n",
            encoding="utf-8",
        )

        rules = {
            item.rule
            for language in ("go", "rust")
            for item in abstractions.analyze(root, language)
        }

    check("metodo-no-operacional" in rules, str(rules))


def test_base_ref_alias() -> None:
    """--base y --changed son el mismo punto de comparacion."""
    check(lint.base_ref(argparse.Namespace(base="develop", changed=None)) == "develop")
    check(lint.base_ref(argparse.Namespace(base=None, changed="main")) == "main")
    check(lint.base_ref(argparse.Namespace(base=None, changed=None)) is None)


def test_scoped_projects() -> None:
    """El diff deja solo los archivos cambiados del proyecto."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        backend = root / "backend"
        source = backend / "src"
        source.mkdir(parents=True)
        changed = source / "a.rs"
        changed.write_text("fn a() {}\n", encoding="utf-8")
        untouched = source / "b.rs"
        untouched.write_text("fn b() {}\n", encoding="utf-8")
        project = lint.Project("rust", backend, [changed.as_posix(), untouched.as_posix()])

        scoped = portable_quality.scoped_projects([project], root, {"backend/src/a.rs"})

    check(len(scoped) == 1, str(scoped))
    check(scoped[0].files == [changed.as_posix()], str(scoped[0].files))


def test_action_clasifica_hallazgos() -> None:
    """Cada regla cae en el grupo de accion que le corresponde."""

    def violation(rule: str, category: str = "calidad") -> quality.Violation:
        return quality.Violation("a.py", 1, 1, category, rule, "mensaje", "test", False)

    check(quality.action_of(violation("bodyclose")) == "bloqueante", "bodyclose es bloqueante")
    check(quality.action_of(violation("SA1012")) == "bloqueante", "SA1012 es bloqueante")
    check(quality.action_of(violation("UnusedImports")) == "accionable", "imports es accionable")
    check(quality.action_of(violation("MethodName", "nombres")) == "patron", "naming es patron")
    check(quality.action_of(violation("FileLength")) == "deuda", "file length es deuda")
    check(
        quality.action_of(violation("regla-sin-mapear")) == "accionable",
        "lo no clasificado cae en accionable, no se pierde",
    )
    counts = quality.summary_by_action(
        [violation("bodyclose"), violation("MethodName"), violation("MethodName")]
    )
    check(counts == {"bloqueante": 1, "patron": 2}, f"conteo inesperado: {counts}")


def test_solid_detecta_las_cinco_reglas() -> None:
    """TODO, LSP, SRP por dependencias, dominio->util y ciclos."""
    units = [
        solid.Unit(
            "src/domain/Order.java",
            "class Order {\n  // TODO: persistir el estado\n"
            "  void refund() { throw new UnsupportedOperationException(); }\n}",
            (("src.util.Dates", 2),),
        ),
        solid.Unit(
            "src/util/Dates.java",
            "class Dates {}",
            (("src.domain.Order", 1),),
        ),
        solid.Unit(
            "src/application/Checkout.java",
            "class Checkout {\n  public Checkout(PriceService a, StockService b, "
            "PayService c, MailService d, AuditService e) {}\n}",
            (),
        ),
    ]
    found = solid.analyze(units, "java")
    rules = {violation.rule for violation in found}
    for rule in ("todo-pendiente", "lsp-no-implementado", "srp-dependencias"):
        check(rule in rules, f"no detecto {rule}: {sorted(rules)}")
    check("dominio-util" in rules, f"no detecto dominio-util: {sorted(rules)}")
    check("capa-ciclo" in rules, f"no detecto capa-ciclo: {sorted(rules)}")
    ciclo = next(v for v in found if v.rule == "capa-ciclo")
    check(ciclo.category == "capas", "el ciclo es de capas, no de estilo")


def test_solid_no_reporta_base_abstracta() -> None:
    """Un puerto abstracto puede declarar el contrato sin implementarlo."""
    unit = solid.Unit(
        "src/domain/Port.java",
        "abstract class Port {\n  void x() { throw new UnsupportedOperationException(); }\n}",
        (),
    )
    found = solid.lsp_violations([unit], "java")
    check(not found, f"no deberia reportar una base abstracta: {[v.rule for v in found]}")


def test_solid_respeta_el_limite_de_dependencias() -> None:
    """Cuatro dependencias entran; cinco no."""
    cuatro = solid.Unit(
        "src/application/A.java",
        "class A { public A(AService a, BService b, CService c, DService d) {} }",
        (),
    )
    cinco = solid.Unit(
        "src/application/B.java",
        "class B { public B(AService a, BService b, CService c, DService d, EService e) {} }",
        (),
    )
    check(not solid.srp_violations([cuatro], "java"), "cuatro no deberia reportar")
    check(bool(solid.srp_violations([cinco], "java")), "cinco deberia reportar")


def test_solid_go_detecta_lsp_y_srp() -> None:
    """Go: panic de no implementado y constructor con demasiadas dependencias."""
    units = [
        solid.Unit(
            "internal/domain/order.go",
            "package domain\n// TODO: revisar\n"
            'func (o Order) Refund() { panic("not implemented") }',
            (("example/internal/util", 3),),
        ),
        solid.Unit(
            "internal/application/service.go",
            "package application\nfunc NewService(a AService, b BService, c CService, "
            "d DService, e EService) *Service { return nil }",
            (),
        ),
    ]
    found = solid.analyze(units, "go")
    rules = {violation.rule for violation in found}
    for rule in ("todo-pendiente", "lsp-no-implementado", "srp-dependencias"):
        check(rule in rules, f"no detecto {rule} en Go: {sorted(rules)}")
    check("dominio-util" in rules, f"no detecto dominio-util en Go: {sorted(rules)}")


def test_solid_ignora_stdlib_en_dominio() -> None:
    """java.util no es una utilidad del proyecto; com.acme.util si."""
    unit = solid.Unit(
        "src/domain/Task.java",
        "class Task {}",
        (("java.util.List", 2), ("com.acme.util.Dates", 3)),
    )
    found = solid.util_violations([unit], "java")
    check(len(found) == 1, f"esperaba solo el del proyecto: {[v.message for v in found]}")
    check("com.acme.util.Dates" in found[0].message, "deberia senalar el import del proyecto")


def test_nullsafety_detecta_por_lenguaje() -> None:
    """Cada lenguaje falla distinto ante un valor ausente."""
    from lintlib.solid import Unit

    go = nullsafety.analyze([Unit("internal/domain/x.go", 'func f() { panic("x") }', ())], "go")
    check([v.rule for v in go] == ["go-panic"], f"go: {[v.rule for v in go]}")

    root = nullsafety.analyze([Unit("cmd/api/main.go", 'func main() { panic("x") }', ())], "go")
    check(not root, "el composition root puede fallar ruidosamente")

    rust = nullsafety.analyze([Unit("src/lib.rs", "fn f() { v.unwrap(); }", ())], "rust")
    check([v.rule for v in rust] == ["rust-unwrap"], f"rust: {[v.rule for v in rust]}")

    ts = nullsafety.analyze([Unit("src/app.ts", "const y = x!.value;", ())], "typescript")
    check([v.rule for v in ts] == ["ts-non-null-assertion"], f"ts: {[v.rule for v in ts]}")

    py = nullsafety.analyze([Unit("app/domain/x.py", "if v == None: pass", ())], "python")
    check([v.rule for v in py] == ["python-none-comparison"], f"py: {[v.rule for v in py]}")


def test_commit_msg_valida() -> None:
    """Formato convencional, sin atribuir el cambio a un modelo."""
    import commit_msg

    check(
        commit_msg.validate("feat(api): agrega timeout al cliente") == [],
        "un mensaje valido no reporta",
    )
    check(commit_msg.validate("agrega timeout") != [], "sin tipo debe fallar")
    check(commit_msg.validate("feat: Agrega algo") != [], "el resumen va en minuscula")
    check(commit_msg.validate("feat: agrega algo con punto.") != [], "sin punto final")
    check(commit_msg.validate("wip: probando") != [], "wip no va")
    attributed = commit_msg.validate(
        "feat: agrega algo\n\nCo-authored-by: Codex <codex@openai.com>"
    )
    check(
        any("modelo o asistente" in problem for problem in attributed),
        "atribuir a un modelo debe fallar",
    )


def test_seguridad_java_y_go() -> None:
    """SQL concatenado, secreto literal, finally con throw y shell en exec."""
    from pathlib import Path as _Path

    from lintlib import java_quality
    from lintlib.solid import Unit

    java = java_quality.JavaFile(
        _Path("Repo.java"),
        "Repo.java",
        "com.acme",
        (),
        (),
        "class Repo {\n"
        '  private static final String PASSWORD = "super-secreto-123";\n'
        '  String q(String id) { return "SELECT * FROM t WHERE id = " + id; }\n'
        "  void f() { try { g(); } catch (Exception e) { h(); } "
        "finally { throw new RuntimeException(); } }\n"
        "}",
    )
    rules = {v.rule for v in java_quality.strict_violations(java)}
    for rule in ("sql-concatenacion", "secreto-hardcodeado", "throw-en-finally"):
        check(rule in rules, f"no detecto {rule}: {sorted(rules)}")

    go = nullsafety.go_security_violations(
        [
            Unit(
                "internal/payment/charge.go",
                "func Charge(amount float64) { time.Sleep(time.Second) }",
                (),
            ),
        ]
    )
    go_rules = {v.rule for v in go}
    check("go-sleep-produccion" in go_rules, f"no detecto sleep: {sorted(go_rules)}")
    check("go-float-dinero" in go_rules, f"no detecto float: {sorted(go_rules)}")


def test_clave_en_comentario() -> None:
    """La clave de seguimiento va en la rama o el PR, no en un comentario."""
    from lintlib.solid import Unit

    key = "ABC" + "-123"
    unit = Unit("app/x.py", f"# {key}: ajusta el calculo\nX = 1  # UTF-8\n", ())
    found = tickets.violations([unit], "python")
    check(len(found) == 1, f"esperaba 1, obtuve {len(found)}")
    check(found[0].rule == "clave-en-comentario", found[0].rule)

    # Una clave dentro de un string no es un comentario.
    literal = Unit("app/y.py", f'X = "{key}"\n', ())
    check(not tickets.violations([literal], "python"), "no reporta strings")

    # Las siglas tecnicas no son claves.
    technical = Unit("app/z.py", "# UTF-8 y SHA-256\n", ())
    check(not tickets.violations([technical], "python"), "no reporta siglas tecnicas")


def test_contracts_roundtrip() -> None:
    """Serializar y volver a parsear el mismo valor se reporta en los cinco lenguajes."""
    cases = {
        "java": (
            "src/A.java",
            "class A { Object x(Json j, Object c) { "
            "return j.toObject(j.toJsonString(c), Object.class); } }",
        ),
        "python": ("app/a.py", "def f(x):\n    return json.loads(json.dumps(x))\n"),
        "typescript": ("src/a.ts", "const x = JSON.parse(JSON.stringify(y));\n"),
        "go": ("main.go", "package main\nfunc f() { _ = json.Unmarshal(json.Marshal(x)) }\n"),
        "rust": (
            "src/main.rs",
            "fn f() { let _ = serde_json::from_str(&serde_json::to_string(&x)); }\n",
        ),
    }
    for language, (relative, text) in cases.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            found = contracts.analyze(root, language)
            rules = {violation.rule for violation in found}
            check("roundtrip-serializacion" in rules, f"{language}: {rules}")


def test_contracts_construccion_inconsistente() -> None:
    """El builder que omite un campo leido por el proyecto se reporta."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src/Form.java").write_text(
            'class Form { Model m() { return Model.builder().name("x").build(); } }\n',
            encoding="utf-8",
        )
        (root / "src/Message.java").write_text(
            'class Message { Model m() { return Model.builder().name("x")'
            ".candidateSites(sites).build(); } }\n",
            encoding="utf-8",
        )
        (root / "src/Reader.java").write_text(
            "class Reader { int n(Model m) { return m.getCandidateSites().size(); } }\n",
            encoding="utf-8",
        )
        found = contracts.analyze(root, "java")
        rules = [violation.rule for violation in found]
        check(rules.count("construccion-inconsistente") == 1, f"esperaba 1, obtuve {rules}")


def test_contracts_construccion_completa() -> None:
    """Dos builders con los mismos campos no generan hallazgos."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        builder = (
            'class {} {{ Model m() {{ return Model.builder().name("x").size(1).build(); }} }}\n'
        )
        (root / "src/A.java").write_text(builder.format("A"), encoding="utf-8")
        (root / "src/B.java").write_text(builder.format("B"), encoding="utf-8")
        found = contracts.analyze(root, "java")
        check(not found, f"no esperaba hallazgos: {found}")


def test_contracts_enum_sin_cobertura() -> None:
    """Un valor de enum que ningun test menciona se reporta."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src/Action.java").write_text(
            "public enum Action { CREATE, UPDATE, CLONE }\n", encoding="utf-8"
        )
        (root / "src/ActionTest.java").write_text(
            "class ActionTest { Action a = Action.CREATE; }\n", encoding="utf-8"
        )
        found = contracts.analyze(root, "java")
        missing = [
            violation.message for violation in found if violation.rule == "enum-sin-cobertura"
        ]
        check(
            len(missing) == 1 and "UPDATE, CLONE" in missing[0],
            f"esperaba UPDATE y CLONE, obtuve {missing}",
        )


def test_contracts_coleccion_mutable() -> None:
    """Un @Value con una lista sin copia se reporta; con copyOf no."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src/Ctx.java").write_text(
            "@Value\npublic class Ctx {\n  private final List<String> sites;\n}\n",
            encoding="utf-8",
        )
        found = contracts.analyze(root, "java")
        check(any(v.rule == "coleccion-mutable" for v in found), f"no detecto: {found}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src/Ctx.java").write_text(
            "@Value\npublic class Ctx {\n  private final List<String> sites;\n"
            "  public Ctx(List<String> sites) { this.sites = List.copyOf(sites); }\n}\n",
            encoding="utf-8",
        )
        found = contracts.analyze(root, "java")
        check(not found, f"no esperaba hallazgos: {found}")


def test_contracts_interfaz_funcional() -> None:
    """Una interfaz funcional con otro metodo abstracto se reporta."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src/Range.java").write_text(
            "public interface Range extends BiFunction<String, Ctx, List<String>> {\n"
            "  List<String> apply(Model model);\n}\n",
            encoding="utf-8",
        )
        found = contracts.analyze(root, "java")
        check(any(v.rule == "interfaz-funcional-rota" for v in found), f"no detecto: {found}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src/Range.java").write_text(
            "public interface Range extends BiFunction<String, Ctx, List<String>> {\n"
            "  default List<String> apply(Model model) { return List.of(); }\n}\n",
            encoding="utf-8",
        )
        found = contracts.analyze(root, "java")
        check(not found, f"no esperaba hallazgos: {found}")


def test_contracts_construccion_en_otros_lenguajes() -> None:
    """TS y Python reportan el objeto al que le falta un campo leido."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src/a.ts").write_text("const a: Ctx = { sites: [] };\n", encoding="utf-8")
        (root / "src/b.ts").write_text(
            "const b: Ctx = { sites: [], minimum: 1 };\n", encoding="utf-8"
        )
        (root / "src/c.ts").write_text("export const n = ctx.minimum;\n", encoding="utf-8")
        found = contracts.analyze(root, "typescript")
        check(any(v.rule == "construccion-inconsistente" for v in found), f"ts: {found}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "app").mkdir()
        (root / "app/a.py").write_text("a = Ctx(sites=[])\n", encoding="utf-8")
        (root / "app/b.py").write_text("b = Ctx(sites=[], minimum=1)\n", encoding="utf-8")
        (root / "app/c.py").write_text("n = ctx.minimum\n", encoding="utf-8")
        found = contracts.analyze(root, "python")
        check(any(v.rule == "construccion-inconsistente" for v in found), f"py: {found}")


def test_contracts_construccion_go_rust() -> None:
    """Go y Rust reportan el literal al que le falta un campo leido."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "a.go").write_text(
            "package main\nfunc a() { _ = Ctx{Sites: nil} }\n", encoding="utf-8"
        )
        (root / "b.go").write_text(
            "package main\nfunc b() { _ = Ctx{Sites: nil, Minimum: 1} }\n", encoding="utf-8"
        )
        (root / "c.go").write_text(
            "package main\nfunc c(ctx Ctx) int { return ctx.Minimum }\n", encoding="utf-8"
        )
        found = contracts.analyze(root, "go")
        check(any(v.rule == "construccion-inconsistente" for v in found), f"go: {found}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "a.rs").write_text("fn a() { let _ = Ctx { sites: vec![] }; }\n", encoding="utf-8")
        (root / "b.rs").write_text(
            "fn b() { let _ = Ctx { sites: vec![], minimum: 1 }; }\n", encoding="utf-8"
        )
        (root / "c.rs").write_text("fn c(ctx: Ctx) -> i32 { ctx.minimum }\n", encoding="utf-8")
        found = contracts.analyze(root, "rust")
        check(any(v.rule == "construccion-inconsistente" for v in found), f"rust: {found}")


def test_contracts_enum_typescript() -> None:
    """TypeScript reporta el valor de enum que ningun test menciona."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src/action.ts").write_text(
            'export enum Action { CREATE = "create", UPDATE = "update" }\n', encoding="utf-8"
        )
        (root / "src/action.test.ts").write_text("const a = Action.CREATE;\n", encoding="utf-8")
        found = contracts.analyze(root, "typescript")
        missing = [v for v in found if v.rule == "enum-sin-cobertura"]
        check(len(missing) == 1 and "UPDATE" in missing[0].message, f"ts: {missing}")


def _strictness(root: Path, relative: str, text: str, language: str) -> list[quality.Violation]:
    """Escribe un archivo temporal y corre las reglas de exigencia."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return strictness.analyze(root, language)


def test_strictness_java() -> None:
    """Las reglas de exigencia de Java reportan los patrones esperados."""
    text = """class A {
  static int counter;
  double price;
  void f() {
    try { g(); } catch (RuntimeException e) { }
    String x = "a".toLowerCase();
    Object m = list.stream().collect(Collectors.toMap(k, v));
    MessageDigest.getInstance("MD5");
  }
  // int commented = 1;
  // if (commented > 0) { return; }
  // System.out.println(commented);
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/main/java/app/A.java", text, "java")
    rules = {violation.rule for violation in found}
    expected = {
        "dinero-en-float",
        "case-sin-locale",
        "tomap-sin-merge",
        "estatico-mutable",
        "cripto-debil",
        "codigo-comentado",
        "catch-vacio",
    }
    check(expected <= rules, f"faltan reglas: {sorted(expected - rules)}")


def test_strictness_python() -> None:
    """Python reporta except pass, global mutable e identidad con literal."""
    text = """CACHE = []

def run():
    try:
        work()
    except Exception:
        pass

def same(a):
    return a is 5

def insecure(url, data):
    requests.get(url, verify=False)
    return pickle.loads(data)
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "app/a.py", text, "python")
    rules = {violation.rule for violation in found}
    check(
        {
            "catch-vacio",
            "estatico-mutable",
            "igualdad-identidad",
            "tls-inseguro",
            "deserializacion-insegura",
        }
        <= rules,
        f"faltan reglas: {sorted(rules)}",
    )


def test_strictness_typescript() -> None:
    """TypeScript reporta export let y catch vacio."""
    text = """export let counter = 0;
export function f(a: number, b: number) {
  if (a == b) return;
  try { g(); } catch {}
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/a.ts", text, "typescript")
    rules = {violation.rule for violation in found}
    check(
        {"estatico-mutable", "catch-vacio"} <= rules,
        f"faltan reglas: {sorted(rules)}",
    )


def test_strictness_go_rust() -> None:
    """Go y Rust reportan el error descartado y el estado mutable."""
    go_text = """package main
var cache = map[string]int{}
func f() {
  if err != nil { }
  _ = tls.Config{InsecureSkipVerify: true}
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "main.go", go_text, "go")
    rules = {violation.rule for violation in found}
    check(
        {"catch-vacio", "estatico-mutable", "tls-inseguro"} <= rules,
        f"go: {sorted(rules)}",
    )
    rust_text = """fn f(r: Result<(), ()>) {
    match r {
        Err(_) => {}
    }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/main.rs", rust_text, "rust")
    rules = {violation.rule for violation in found}
    check("catch-vacio" in rules, f"rust: {sorted(rules)}")


def test_strictness_go_atrapa_http_sin_timeout_y_defer_en_loop() -> None:
    """Go reporta cliente HTTP sin timeout, defer dentro del for y log.Fatal fuera de main."""
    text = """package service

import (
  "context"
  "log"
  "net/http"
  "os"
)

func Start() {
  client := &http.Client{}
  for i := 0; i < 3; i++ {
    defer client.CloseIdleConnections()
  }
  ctx := context.TODO()
  _ = ctx
  log.Fatal("boom")
  os.Exit(1)
  handle, err := os.Open("x")
  if err != nil {
    return
  }
  _ = handle
}

func wrap(err error) error {
  return fmt.Errorf("fallo: %v", err)
}

type holder struct {
  ctx context.Context
}

func loguea() {
  fmt.Println("x")
}

func pide() {
  resp, err := http.Get("http://x")
  if err != nil {
    return
  }
  _ = resp
}

func castea(v any) string {
  return v.(string)
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "internal/service/start.go", text, "go")
    rules = {violation.rule for violation in found}
    expected = {
        "go-http-sin-timeout",
        "go-defer-en-loop",
        "go-log-fatal",
        "go-context-todo",
        "go-os-exit",
        "go-open-sin-close",
        "go-error-wrap",
        "go-fmt-print",
        "go-context-en-struct",
        "go-type-assert",
    }
    check(expected <= rules, f"faltan reglas: {sorted(expected - rules)}")
    main_text = """package main

import "log"

func main() {
  log.Fatal("boom")
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "main.go", main_text, "go")
    rules = {violation.rule for violation in found}
    check("go-log-fatal" not in rules, f"log.Fatal en main es valido: {sorted(rules)}")


def test_strictness_python_atrapa_codigo_descuidado() -> None:
    """Python reporta default mutable, except, finally, utcnow, HTTP, open y shell."""
    text = """import subprocess

import requests
from datetime import datetime


def acumula(items=[]):
    return items


def corre():
    handle = open("x")
    requests.get("https://x", verify=False)
    subprocess.run("ls", shell=True)
    try:
        pass
    except:
        pass
    finally:
        return 1


def falla():
    try:
        corre()
    except Exception:
        return None


def avisa():
    logger.warning(f"algo paso {1}")


def verifica(items):
    assert (len(items), "vacio")
    return items.get("k", None)


def compara(flag, items):
    if flag == True:
        pass
    if len(items) > 0:
        pass
    open("x")


def ahora():
    return datetime.utcnow()
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/app.py", text, "python")
    rules = {violation.rule for violation in found}
    expected = {
        "python-default-mutable",
        "python-except-desnudo",
        "python-retorno-en-finally",
        "python-utcnow",
        "python-http-sin-timeout",
        "python-open-sin-with",
        "python-verify-false",
        "python-shell-true",
        "python-except-broad",
        "python-log-fstring",
        "python-bool-comparison",
        "python-len-vacio",
        "python-open-sin-encoding",
        "python-assert-tuple",
        "python-get-none",
    }
    check(expected <= rules, f"faltan reglas: {sorted(expected - rules)}")
    limpio = 'DOC = "usa verify=False solo en pruebas"\n'
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/doc.py", limpio, "python")
    check(
        not [violation for violation in found if violation.rule == "python-verify-false"],
        f"un string no es codigo: {found}",
    )


def test_strictness_java_atrapa_salida_y_throwable() -> None:
    """Java reporta System.out, printStackTrace, catch Throwable y SimpleDateFormat."""
    text = """@Service
class A {
  void f(String name) {
    if (name == "x") {
      try {
        System.out.println("x");
      } catch (Throwable t) {
        t.printStackTrace();
      }
    }
    new SimpleDateFormat("yyyy");
  }

  String pick(Optional<String> value) {
    return value.get();
  }

  void marca() {
    Date ahora = new Date();
  }

  protected void finalize() {
  }

  public boolean equals(Object other) {
    return true;
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/main/java/app/A.java", text, "java")
    rules = {violation.rule for violation in found}
    expected = {
        "java-system-out",
        "java-catch-throwable",
        "java-print-stack-trace",
        "java-simple-date-format",
        "java-string-igualdad",
        "java-optional-get",
        "java-new-date",
        "java-finalize",
        "java-equals-sin-hashcode",
    }
    check(expected <= rules, f"faltan reglas: {sorted(expected - rules)}")


def test_strictness_typescript_y_rust_atrapan_restos() -> None:
    """TypeScript reporta console.log y debugger; Rust dbg! y todo! de produccion."""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/a.ts", 'console.log("x");\ndebugger;\n', "typescript")
    rules = {violation.rule for violation in found}
    check({"ts-console-produccion", "ts-debugger"} <= rules, f"ts: {sorted(rules)}")
    rust = "fn f() {\n    dbg!(1);\n}\nfn g() {\n    todo!()\n}\n"
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/lib.rs", rust, "rust")
    rules = {violation.rule for violation in found}
    check({"rust-dbg", "rust-todo"} <= rules, f"rust: {sorted(rules)}")
    tests = "#[cfg(test)]\nmod tests {\n    fn a() {\n        dbg!(1);\n    }\n}\n"
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/lib.rs", tests, "rust")
    rules = {violation.rule for violation in found}
    check(not {"rust-dbg", "rust-todo"} & rules, f"los tests no cuentan: {sorted(rules)}")


def test_strictness_limpio_no_marca_las_reglas_nuevas() -> None:
    """Codigo correcto de los cinco lenguajes no dispara las reglas nuevas."""
    nuevos = {
        "python-default-mutable",
        "python-except-desnudo",
        "python-retorno-en-finally",
        "python-utcnow",
        "python-http-sin-timeout",
        "python-open-sin-with",
        "python-verify-false",
        "python-shell-true",
        "python-except-broad",
        "python-log-fstring",
        "python-bool-comparison",
        "python-len-vacio",
        "python-open-sin-encoding",
        "python-assert-tuple",
        "python-get-none",
        "go-http-sin-timeout",
        "go-defer-en-loop",
        "go-log-fatal",
        "go-context-todo",
        "go-os-exit",
        "go-open-sin-close",
        "go-error-wrap",
        "go-fmt-print",
        "go-context-en-struct",
        "go-type-assert",
        "java-system-out",
        "java-catch-throwable",
        "java-print-stack-trace",
        "java-simple-date-format",
        "java-string-igualdad",
        "java-optional-get",
        "java-new-date",
        "java-finalize",
        "java-equals-sin-hashcode",
        "ts-console-produccion",
        "ts-debugger",
        "rust-dbg",
        "rust-todo",
    }
    casos = {
        "python": (
            "src/app.py",
            """from datetime import datetime, timezone
import requests


def acumula(items=None):
    return items or []


def corre():
    try:
        requests.get("https://x", timeout=5)
    except ValueError:
        raise
    except Exception as exc:
        logger.error("fallo", exc_info=exc)


def ahora():
    return datetime.now(timezone.utc)
""",
        ),
        "go": (
            "main.go",
            """package main

import (
  "net/http"
  "time"
)

func f() error {
  client := &http.Client{Timeout: time.Second}
  _ = client
  return fmt.Errorf("fallo: %w", err)
}
""",
        ),
        "java": (
            "src/main/java/app/A.java",
            """class A {
  void f() {
    try {
      log.info("x");
    } catch (RuntimeException e) {
      log.error("x", e);
    }
    DateTimeFormatter.ofPattern("yyyy");
  }
}
""",
        ),
        "typescript": (
            "src/app.ts",
            'logger.info("x");\n',
        ),
        "rust": (
            "src/lib.rs",
            "fn f() -> Result<(), String> {\n    Ok(())\n}\n",
        ),
    }
    for language, (relative, text) in casos.items():
        with tempfile.TemporaryDirectory() as tmp:
            found = _strictness(Path(tmp), relative, text, language)
        marcadas = {violation.rule for violation in found} & nuevos
        check(not marcadas, f"{language}: {sorted(marcadas)}")


def test_strictness_secretos_y_sql_por_lenguaje() -> None:
    """Secretos y SQL concatenado se detectan en los cinco lenguajes."""
    casos = {
        "python": (
            "a.py",
            'password = "supersecret123"\n'
            'cursor.execute("SELECT * FROM t WHERE id = " + user_id)\n',
        ),
        "go": (
            "a.go",
            'package x\nfunc f() {\n  token := "abcdef123456"\n'
            '  db.Query("SELECT * FROM t WHERE id = " + id)\n}\n',
        ),
        "typescript": (
            "a.ts",
            'const apiKey = "abcdef123456";\ndb.query("SELECT * FROM t WHERE id = " + id);\n',
        ),
        "rust": (
            "a.rs",
            'const TOKEN: &str = "abcdef123456";\n'
            'fn f() { sqlx::query(&format!("SELECT * FROM t WHERE id = {}", id)); }\n',
        ),
    }
    for language, (name, text) in casos.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / name).write_text(text, encoding="utf-8")
            found = strictness.analyze(root, language)
        rules = {violation.rule for violation in found}
        check(
            {"secreto-hardcodeado", "sql-concatenacion"} <= rules,
            f"{language}: {sorted(rules)}",
        )
        check(
            all(violation.category == "seguridad" for violation in found),
            f"{language}: {[(v.rule, v.category) for v in found]}",
        )


def test_strictness_tests() -> None:
    """Los antipatrones de test se reportan en archivos de test."""
    java_text = """class ATest {
  @Disabled
  void a() {
    assertTrue(true);
    System.out.println("x");
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/test/java/app/ATest.java", java_text, "java")
    check(any(v.rule == "test-antipatron" for v in found), f"java test: {found}")
    python_text = """import time

def test_a():
    time.sleep(1)
    assert True
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "app/test_a.py", python_text, "python")
    check(any(v.rule == "test-antipatron" for v in found), f"python test: {found}")


def test_strictness_limpio() -> None:
    """Un archivo limpio no genera hallazgos."""
    text = """class B {
  void f() {
    try { g(); } catch (RuntimeException e) { log.error("boom", e); }
    String x = "a".toLowerCase(Locale.ROOT);
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        found = _strictness(Path(tmp), "src/main/java/app/B.java", text, "java")
    check(not found, f"no esperaba hallazgos: {found}")


def _git(repo: Path, *args: str) -> None:
    """Git con identidad local y sin hooks, para repos de prueba."""
    proc = run(["git", *args], cwd=repo)
    check(proc.returncode == 0, f"git {args[0]} fallo: {proc.stderr}")


def _init_repo(repo: Path) -> None:
    """Repo temporal aislado de la configuracion global de git."""
    _git(repo, "init", "-q")
    hooks = repo / ".empty-hooks"
    hooks.mkdir()
    for key, value in (
        ("user.email", "test@example.com"),
        ("user.name", "test"),
        ("core.hooksPath", str(hooks)),
    ):
        _git(repo, "config", key, value)


def _commit_all(repo: Path, message: str) -> None:
    """Agrega todo y commitea con el mensaje dado."""
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)


def _cli(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Corre tools/lint.py como caja negra y devuelve el proceso completo."""
    return subprocess.run(  # noqa: S603 - argv fijo de los tests
        [sys.executable, str(Path(__file__).parent / "lint.py"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **(env or {})},
    )


def _proyecto_python(repo: Path) -> None:
    """Proyecto Python minimo con un test, para los casos de caja negra."""
    (repo / "pyproject.toml").write_text('[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text(
        "def test_a():\n    assert True\n", encoding="utf-8"
    )


def _proyecto_limpio(repo: Path) -> None:
    """Proyecto Python sin hallazgos estaticos: solo depende de ruff."""
    (repo / "pyproject.toml").write_text('[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8")
    (repo / "app.py").write_text(
        '"""App."""\n\n\ndef value() -> int:\n    """Uno."""\n    return 1\n',
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text(
        '"""Tests."""\n\nfrom app import value\n\n\ndef test_value() -> None:\n'
        '    """Valor."""\n    assert value() == 1\n',
        encoding="utf-8",
    )


def test_cli_base_analiza_el_commit() -> None:
    """Un HEAD con exito-falso falla aunque la copia local este corregida."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        _proyecto_python(repo)
        _commit_all(repo, "base")
        (repo / "app.py").write_text(
            "def f():\n    try:\n        save()\n    except Exception:\n"
            "        log(e)\n    return True\n",
            encoding="utf-8",
        )
        _commit_all(repo, "rompe el error")
        (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

        proc = _cli("--project", str(repo), "--validate", "--base", "HEAD~1", "--json")

    payload = json.loads(proc.stdout)
    check(proc.returncode == 1, f"esperaba 1, obtuve {proc.returncode}: {proc.stdout[:300]}")
    check(payload["ok"] is False, str(payload)[:300])
    check(payload["verdict"] == "bloqueado", str(payload)[:300])
    rules = {violation["rule"] for violation in payload["violations"]}
    check("exito-falso" in rules, f"no analizo el commit: {sorted(rules)}")


def test_cli_base_borrado_del_ultimo_test() -> None:
    """Borrar el ultimo test falla aunque su nombre no mapee a un main."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_zzz.py").write_text(
            "def test_a():\n    assert True\n", encoding="utf-8"
        )
        _commit_all(repo, "base")
        _git(repo, "rm", "-q", "tests/test_zzz.py")
        _git(repo, "commit", "-qm", "sin tests")

        proc = _cli("--project", str(repo), "--validate", "--base", "HEAD~1", "--json")

    payload = json.loads(proc.stdout)
    check(proc.returncode == 1, f"esperaba 1, obtuve {proc.returncode}: {proc.stdout[:300]}")
    rules = {violation["rule"] for violation in payload["violations"]}
    check("sin-tests" in rules, f"no detecto el borrado: {sorted(rules)}")


def test_cli_base_borrado_rompe_import() -> None:
    """Un borrado que deja un import apuntando a la nada falla."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        _proyecto_python(repo)
        (repo / "pkg").mkdir()
        (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (repo / "pkg" / "util.py").write_text("VALUE = 1\n", encoding="utf-8")
        (repo / "app.py").write_text("from pkg.util import VALUE\n", encoding="utf-8")
        _commit_all(repo, "base")
        _git(repo, "rm", "-q", "pkg/util.py")
        _git(repo, "commit", "-qm", "borra util")

        proc = _cli("--project", str(repo), "--validate", "--base", "HEAD~1", "--json")

    payload = json.loads(proc.stdout)
    check(proc.returncode == 1, f"esperaba 1, obtuve {proc.returncode}: {proc.stdout[:300]}")
    rotos = [violation for violation in payload["violations"] if violation["rule"] == "import-roto"]
    check(len(rotos) == 1, f"esperaba un import roto: {payload['violations']}")
    check(rotos[0]["path"] == "app.py" and rotos[0]["line"] == 1, str(rotos[0]))


def test_cli_staged_analiza_el_indice() -> None:
    """Un exito-falso staged falla aunque el working tree ya este corregido."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        _proyecto_python(repo)
        _commit_all(repo, "base")
        (repo / "app.py").write_text(
            "def f():\n    try:\n        save()\n    except Exception:\n"
            "        log(e)\n    return True\n",
            encoding="utf-8",
        )
        _git(repo, "add", "app.py")
        (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

        proc = _cli("--project", str(repo), "--validate", "--staged", "--json")

    payload = json.loads(proc.stdout)
    check(proc.returncode == 1, f"esperaba 1, obtuve {proc.returncode}: {proc.stdout[:300]}")
    rules = {violation["rule"] for violation in payload["violations"]}
    check("exito-falso" in rules, f"no analizo el indice: {sorted(rules)}")


def test_cli_sin_manifiesto_es_incompleto() -> None:
    """Un proyecto no reconocido no puede salir con ok: true."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "notas.txt").write_text("hola\n", encoding="utf-8")
        _commit_all(repo, "sin manifiesto")

        proc = _cli("--project", str(repo), "--validate", "--json")

    payload = json.loads(proc.stdout)  # stdout tiene que ser JSON puro
    check(proc.returncode == 2, f"esperaba 2, obtuve {proc.returncode}")
    check(payload["ok"] is False, str(payload)[:300])
    check(payload["verdict"] == "incompleto", str(payload)[:300])
    check(payload["exit_code"] == 2, str(payload)[:300])
    check(payload["unverified"], "no explico que quedo sin verificar")


def test_cli_herramienta_ausente_es_incompleto() -> None:
    """Sin la herramienta el veredicto es incompleto, nunca aprobado."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        _proyecto_limpio(repo)
        _commit_all(repo, "base")

        proc = _cli(
            "--project",
            str(repo),
            "--validate",
            "--json",
            env={"PATH": "/usr/bin:/bin"},
        )

    payload = json.loads(proc.stdout)
    check(proc.returncode == 2, f"esperaba 2, obtuve {proc.returncode}: {proc.stdout[:300]}")
    check(payload["ok"] is False, str(payload)[:300])
    check(payload["verdict"] == "incompleto", str(payload)[:300])
    estados = {item["status"] for item in payload["checks"]}
    check("incompleto" in estados or payload["unverified"], str(payload["checks"]))


def test_cli_ignore_conserva_hallazgo_y_motivo() -> None:
    """--ignore registra el hallazgo original y el motivo declarado."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (repo / "app.py").write_text("import os\nVALUE = 1\n", encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            "def test_a():\n    assert True\n", encoding="utf-8"
        )
        _commit_all(repo, "base")

        proc = _cli(
            "--project",
            str(repo),
            "--validate",
            "--ignore",
            "F401:lo usa un plugin",
            "--json",
        )

    payload = json.loads(proc.stdout)
    reglas = {violation["rule"] for violation in payload["violations"]}
    check("F401" not in reglas, f"F401 sigue bloqueando: {sorted(reglas)}")
    ignored = payload.get("ignored", [])
    check(len(ignored) >= 1, str(payload)[:300])
    check(ignored[0]["rule"] == "F401", str(ignored[0]))
    check(ignored[0]["reason"] == "lo usa un plugin", str(ignored[0]))
    check("F401" in payload["ignored_rules"], str(payload["ignored_rules"]))


def test_cli_aprobado_solo_si_limpio() -> None:
    """Un proyecto sin hallazgos pendientes emite ok verdadero y exit 0."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        _proyecto_limpio(repo)
        _commit_all(repo, "base")

        proc = _cli(
            "--project",
            str(repo),
            "--validate",
            "--ignore",
            "S101:assert es el estilo de pytest",
            "--json",
        )

    payload = json.loads(proc.stdout)
    check(proc.returncode == 0, f"esperaba 0, obtuve {proc.returncode}: {proc.stdout[:300]}")
    check(payload["ok"] is True, str(payload)[:300])
    check(payload["verdict"] == "aprobado", str(payload)[:300])
    check(payload["exit_code"] == 0, str(payload)[:300])
    check(payload["violations"] == [], str(payload["violations"]))


def test_cli_base_no_depende_de_la_copia_local() -> None:
    """El mismo SHA bloquea con el archivo local igual, corregido o borrado."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    for estado in ("igual", "corregido", "borrado"):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            _proyecto_python(repo)
            _commit_all(repo, "base")
            (repo / "app.py").write_text(
                "def f():\n    try:\n        save()\n    except Exception:\n"
                "        log(e)\n    return True\n",
                encoding="utf-8",
            )
            _commit_all(repo, "rompe")
            if estado == "corregido":
                (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            elif estado == "borrado":
                (repo / "app.py").unlink()

            proc = _cli("--project", str(repo), "--validate", "--base", "HEAD~1", "--json")

        payload = json.loads(proc.stdout)
        check(
            proc.returncode == 1,
            f"{estado}: esperaba 1, obtuve {proc.returncode}: {proc.stdout[:300]}",
        )
        rules = {violation["rule"] for violation in payload["violations"]}
        check("exito-falso" in rules, f"{estado}: no analizo HEAD: {sorted(rules)}")
        check(payload["checks"], f"{estado}: checks vacio")


def _dos_modulos(repo: Path) -> None:
    """Dos proyectos Python independientes, cada uno con su test."""
    for name in ("a", "b"):
        folder = repo / name
        folder.mkdir()
        (folder / "pyproject.toml").write_text(
            f'[project]\nname="{name}"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (folder / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        (folder / "tests").mkdir()
        (folder / "tests" / f"test_{name}.py").write_text(
            "def test_a():\n    assert True\n", encoding="utf-8"
        )


def test_cli_borrado_en_otro_modulo_no_se_oculta() -> None:
    """Borrar el ultimo test de A se ve aunque el diff solo edite B."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    for modo in ("staged", "base"):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            _dos_modulos(repo)
            _commit_all(repo, "base")
            _git(repo, "rm", "-q", "a/tests/test_a.py")
            (repo / "b" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
            if modo == "staged":
                _git(repo, "add", "-A")
                args: tuple[str, ...] = ("--validate", "--staged")
            else:
                _commit_all(repo, "quita test de a y edita b")
                args = ("--validate", "--base", "HEAD~1")

            proc = _cli("--project", str(repo), *args, "--json")

        payload = json.loads(proc.stdout)
        reglas = [(violation["rule"], violation["path"]) for violation in payload["violations"]]
        check(
            any(rule == "sin-tests" and path.startswith("a") for rule, path in reglas),
            f"{modo}: {reglas}",
        )


def test_cli_verify_detecta_regresion() -> None:
    """Un test que falla bloquea en modo de verificacion."""
    if not (has_tool("ruff") and has_tool("pytest")):
        skip_test("faltan ruff o pytest: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (repo / "app.py").write_text(
            '"""App."""\n\n\ndef value() -> int:\n    """Dos."""\n    return 2\n',
            encoding="utf-8",
        )
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            '"""Tests."""\n\nfrom app import value\n\n\ndef test_value() -> None:\n'
            '    """Valor."""\n    assert value() == 1\n',
            encoding="utf-8",
        )
        _commit_all(repo, "base")

        estatico = _cli("--project", str(repo), "--validate", "--ignore", "S101", "--json")
        verificado = _cli(
            "--project", str(repo), "--validate", "--ignore", "S101", "--verify", "--json"
        )

    payload = json.loads(estatico.stdout)
    check(estatico.returncode == 0, f"estatico: {estatico.stdout[:300]}")
    check(payload["verdict"] == "aprobado", str(payload)[:300])
    check(
        any(check_item["status"] == "omitida" for check_item in payload["checks"]),
        str(payload["checks"]),
    )

    payload = json.loads(verificado.stdout)
    check(verificado.returncode == 1, f"verificado: {verificado.stdout[:300]}")
    reglas = {violation["rule"] for violation in payload["violations"]}
    check("comando-falla" in reglas, f"no bloqueo el test rojo: {sorted(reglas)}")
    check(
        any("pytest" in check_item["name"] for check_item in payload["checks"]),
        str(payload["checks"]),
    )


def test_verify_sin_comando_queda_incompleto() -> None:
    """Un proyecto sin scripts de test queda incompleto, no aprobado."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "package.json").write_text('{"name": "x", "version": "0.0.0"}', encoding="utf-8")
        project = lint.Project("node", folder, [])

        status, violations, checks, unverified = portable_quality._verify_project(project, folder)

    check(status == 2, f"esperaba 2, obtuve {status}")
    check(not violations, str(violations))
    check(any(item.status == "incompleto" for item in checks), str(checks))
    check(any("sin comando" in item for item in unverified), str(unverified))


def test_refcheck_ignora_docstrings() -> None:
    """Un import dentro de un docstring no es una dependencia."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "app.py").write_text(
            '"""Ejemplo de uso:\n\nimport util\n"""\n\nVALUE = 1\n', encoding="utf-8"
        )
        found = refcheck.broken_references(root, ["util.py"])
        check(not found, f"marco un docstring: {found}")
        (root / "app.py").write_text("import util\n\nVALUE = 1\n", encoding="utf-8")
        found = refcheck.broken_references(root, ["util.py"])

    check(len(found) == 1 and found[0].rule == "import-roto", str(found))


def test_test_quality_assert_real() -> None:
    """Una asercion comentada no cuenta; un helper real si."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "tests" / "test_app.py"
        path.parent.mkdir()
        path.write_text("def test_a():\n    run()  # assert later\n", encoding="utf-8")
        found = test_quality.analyze(root, "python")
        check(any(violation.rule == "test-sin-assert" for violation in found), str(found))
        path.write_text(
            "import unittest\n\n\nclass T(unittest.TestCase):\n"
            "    def test_a(self):\n        self.assertEqual(1, 1)\n",
            encoding="utf-8",
        )
        found = test_quality.analyze(root, "python")

    check(not any(violation.rule == "test-sin-assert" for violation in found), str(found))


def test_test_quality_rust_mide_el_bloque_de_tests() -> None:
    """En Rust se mide el bloque de tests, no el archivo con codigo inline."""
    produccion = "\n".join(f"fn f{i}() {{}}" for i in range(400))
    tests = "\n".join(f"    #[test]\n    fn t{i}() {{ assert!(true); }}" for i in range(5))
    inline = (
        f"{produccion}\n\n#[cfg(test)]\npub(crate) fn helper() {{}}\n\n"
        f"#[cfg(test)]\nmod tests {{\n{tests}\n}}\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src" / "service.rs").write_text(inline, encoding="utf-8")
        encontrados = test_quality.analyze(root, "rust")

    check(
        not [v for v in encontrados if v.rule == "test-largo"],
        f"el bloque inline es corto y no deberia marcar: {encontrados}",
    )

    largo = "\n".join(f"    #[test]\n    fn t{i}() {{ assert!(true); }}" for i in range(410))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tests").mkdir()
        (root / "tests" / "a.rs").write_text(largo, encoding="utf-8")
        encontrados = test_quality.analyze(root, "rust")

    check(
        any(v.rule == "test-largo" for v in encontrados),
        f"un archivo de tests de mas de 400 lineas tiene que marcar: {encontrados}",
    )

    contenido = f"fn f() {{}}\n\n#[cfg(test)]\nmod tests {{\n{largo}\n}}\n"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src" / "service.rs").write_text(contenido, encoding="utf-8")
        encontrados = test_quality.analyze(root, "rust")

    check(
        any(v.rule == "test-largo" for v in encontrados),
        f"un bloque inline de mas de 400 lineas tiene que marcar: {encontrados}",
    )


def test_java_comparacion_null() -> None:
    """== null y != null se reportan; strings, comentarios y lambdas no."""
    java = """package app;

import static java.util.Objects.isNull;

class A {
  void f(String x) {
    if (x == null) { return; }
    if (null != x) { return; }
    if (x != null && !x.isEmpty()) { run(); }
    String s = "x == null";
    // if (x == null) {}
    /* x != null */
    if (isNull(x)) { return; }
    list.stream().filter(item -> item != null).count();
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "src/main/java/app/A.java"
        path.parent.mkdir(parents=True)
        path.write_text(java, encoding="utf-8")
        found = [
            violation
            for file in java_quality.scan(root)
            for violation in java_quality.strict_violations(file)
        ]

    reglas = sorted(
        (violation.line, violation.rule)
        for violation in found
        if violation.rule in {"comparacion-null", "null-lambda"}
    )
    check(
        reglas
        == [
            (7, "comparacion-null"),
            (8, "comparacion-null"),
            (9, "comparacion-null"),
            (14, "null-lambda"),
        ],
        str(reglas),
    )


def test_java_rule_en_gate_del_repo() -> None:
    """La regla Java corre tambien en el gate del monorepo, no solo en --project."""
    original = lint.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "Java-teacher" / "src/main/java/app/A.java"
            path.parent.mkdir(parents=True)
            path.write_text(
                "package app;\n\nclass A {\n"
                "  void f(String value) {\n"
                "    if (value == null) { return; }\n"
                "  }\n}\n",
                encoding="utf-8",
            )
            lint.ROOT = root
            lang = next(item for item in lint.LANGS if item.name == "java")
            found = lint.engine_violations(lang)
    finally:
        lint.ROOT = original

    rules = {violation.rule for violation in found}
    check("comparacion-null" in rules, str(rules))
    check(all(violation.path.startswith("Java-teacher/") for violation in found), str(found))


def test_java_comparacion_null_completa() -> None:
    """Parentesis, tests y cada predicado cuentan; comentarios y strings no."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        main = root / "src/main/java/app/A.java"
        main.parent.mkdir(parents=True)
        main.write_text(
            "package app;\n\nclass A {\n"
            "  void f(String value) {\n"
            "    if (value == (null)) { return; }\n"
            "    if ((null) != value) { return; }\n"
            "    list.stream().filter(x -> x != null).count();\n"
            "    list.stream().filter(x -> x != null && x != null).count();\n"
            "    // x -> x != null\n"
            '    String s = "x != null";\n'
            "    list.stream().filter(Objects::nonNull).count();\n"
            "  }\n}\n",
            encoding="utf-8",
        )
        test_file = root / "src/test/java/app/ATest.java"
        test_file.parent.mkdir(parents=True)
        test_file.write_text(
            "package app;\n\nclass ATest {\n"
            "  void a(String value) {\n"
            "    if (value == null) { return; }\n"
            "  }\n}\n",
            encoding="utf-8",
        )
        found = [
            violation
            for violation in java_quality.analyze(root)
            if violation.rule in {"comparacion-null", "null-lambda"}
        ]

    comparaciones = [violation for violation in found if violation.rule == "comparacion-null"]
    lambdas = [violation for violation in found if violation.rule == "null-lambda"]
    check(len(comparaciones) == 4, str([(v.path, v.line) for v in comparaciones]))
    check(len(lambdas) == 2, str([(v.path, v.line) for v in lambdas]))
    check(
        any(violation.path == "src/test/java/app/ATest.java" for violation in comparaciones),
        "no miro src/test/java",
    )


def test_java_spring_solo_con_imports() -> None:
    """Un adaptador sin Spring no esta obligado a llevar anotaciones."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "src/main/java/app/web/TaskController.java"
        path.parent.mkdir(parents=True)
        path.write_text("package app.web;\n\npublic class TaskController {\n}\n", encoding="utf-8")
        found = java_quality.analyze(root)
    check(not any(violation.rule == "spring-controller" for violation in found), str(found))


def _proyecto_java_gradle(repo: Path, build_file: str = "build.gradle") -> None:
    """Proyecto Java Gradle minimo y limpio para validar el baseline portable."""
    (repo / build_file).write_text("plugins {\n    id 'java'\n}\n", encoding="utf-8")
    main = repo / "src" / "main" / "java" / "app"
    test = repo / "src" / "test" / "java" / "app"
    main.mkdir(parents=True)
    test.mkdir(parents=True)
    (main / "Greeting.java").write_text(
        "package app;\n\npublic final class Greeting {\n"
        "  private Greeting() {}\n\n"
        '  public static String hello() {\n    return "hola";\n  }\n}\n',
        encoding="utf-8",
    )
    (test / "GreetingTest.java").write_text(
        "package app;\n\n"
        "import static org.junit.jupiter.api.Assertions.assertEquals;\n"
        "import org.junit.jupiter.api.Test;\n\n"
        "class GreetingTest {\n"
        "  @Test\n"
        "  void hello() {\n"
        '    assertEquals("hola", Greeting.hello());\n'
        "  }\n"
        "}\n",
        encoding="utf-8",
    )


def test_java_gradle_valida_completo_sin_pom() -> None:
    """Gradle sin pom ni Spotless completa el baseline, no queda incompleto."""
    for build_file in ("build.gradle", "build.gradle.kts"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _proyecto_java_gradle(root, build_file)
            files = sorted(str(path) for path in root.rglob("*.java"))
            project = lint.Project("java", root, files)
            with mock.patch.object(portable_quality, "run_json_result", return_value=(0, [])):
                status, violations, _warnings = portable_quality.validate_project(
                    project, root, fix=False
                )
            reglas = [violation.rule for violation in violations]
        check(status == 0, f"{build_file}: status={status}, reglas={reglas}")


def test_java_maven_sin_spotless_no_es_incompleto() -> None:
    """Maven sin Spotless no queda incompleto por un formatter no declarado."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "pom.xml").write_text("<project/>\n", encoding="utf-8")
        project = lint.Project("java", root, [])
        status, found = portable_quality._format_java(project, root, fix=False)
    check(status == 0 and not found, f"status={status}, hallazgos={found}")


def test_java_sin_manifiesto_sigue_incompleto() -> None:
    """Sin pom ni Gradle no hay baseline Java que verificar."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        project = lint.Project("java", root, [])
        status, found = portable_quality._format_java(project, root, fix=False)
    check(status == 2 and not found, f"status={status}, hallazgos={found}")


def test_verify_gradle_sin_wrapper_usa_gradle_del_sistema() -> None:
    """Gradle sin wrapper declara el comando del sistema para --verify."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "build.gradle.kts").write_text("", encoding="utf-8")
        project = lint.Project("java", root, [])
        commands = portable_quality._native_commands(project)
        missing = portable_quality._missing_tests(project, commands)
        labels = [command.label for command in commands]
    check("gradle test" in labels, str(labels))
    check(missing is None, str(missing))


def test_verify_cero_tests_python() -> None:
    """Un archivo con nombre de test pero sin casos no aprueba la verificacion."""
    if not (has_tool("ruff") and has_tool("pytest")):
        skip_test("faltan ruff o pytest: corre tools/setup.ps1")
        return
    for body, motivo in (
        ('"""Tests."""\n\n\ndef helper():\n    return 1\n', "no recolecto"),
        (
            '"""Tests."""\n\nimport pytest\n\npytestmark = pytest.mark.skip("x")\n\n\n'
            'def test_a() -> None:\n    """A."""\n    assert True\n',
            "se omitieron",
        ),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "pyproject.toml").write_text(
                '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
            )
            (repo / "app.py").write_text(
                '"""App."""\n\n\ndef value() -> int:\n    """Uno."""\n    return 1\n',
                encoding="utf-8",
            )
            (repo / "tests").mkdir()
            (repo / "tests" / "test_app.py").write_text(body, encoding="utf-8")
            _commit_all(repo, "base")

            proc = _cli(
                "--project",
                str(repo),
                "--validate",
                "--ignore",
                "S101",
                "--verify",
                "--json",
            )

        payload = json.loads(proc.stdout)
        context = payload.get("checks", [])
        encontrado = any(
            violation["rule"] == "sin-tests-ejecutados" for violation in payload["violations"]
        )
        check(encontrado, f"{motivo}: {context}")


def test_verify_cero_tests_go() -> None:
    """Go sin tests ejecutados bloquea igual."""
    if not has_tool("go"):
        skip_test("go no esta instalado")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "go.mod").write_text("module example.com/x\n\ngo 1.22\n", encoding="utf-8")
        (repo / "app.go").write_text("package x\n\nfunc Value() int { return 1 }\n")
        (repo / "app_test.go").write_text("package x\n\nfunc helper() int { return 1 }\n")
        _commit_all(repo, "base")

        proc = _cli("--project", str(repo), "--validate", "--verify", "--json")

    payload = json.loads(proc.stdout)
    check(
        any(violation["rule"] == "sin-tests-ejecutados" for violation in payload["violations"]),
        str(payload["violations"]),
    )


def test_verify_comandos_por_lenguaje() -> None:
    """Go usa -race y build; Java reconoce Gradle; Python corre mypy si lo declara."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "go.mod").write_text("module example.com/x\n", encoding="utf-8")
        go = portable_quality._native_commands(lint.Project("go", folder, []))
        check(any("-race" in command.argv for command in go), str(go))
        check(any(command.label == "go build" for command in go), str(go))

        (folder / "gradlew").write_text("#!/bin/sh\n", encoding="utf-8")
        java = portable_quality._native_commands(lint.Project("java", folder, []))
        check(any(command.argv[0] == "./gradlew" for command in java), str(java))

        (folder / "pyproject.toml").write_text("[tool.mypy]\nstrict = true\n", encoding="utf-8")
        python = portable_quality._native_commands(lint.Project("python", folder, []))
        check(any(command.label == "mypy" for command in python), str(python))


def test_architecture_typescript_alias() -> None:
    """El alias del tsconfig se resuelve igual que la ruta relativa."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tsconfig.json").write_text(
            '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}',
            encoding="utf-8",
        )
        for name in ("domain", "web", "infrastructure"):
            (root / "src" / name).mkdir(parents=True)
        (root / "src/domain/model.ts").write_text(
            'import { render } from "../web/render";\nexport const model = 1;\n',
            encoding="utf-8",
        )
        (root / "src/domain/alias.ts").write_text(
            'import { render } from "@/web/render";\nexport const alias = 1;\n',
            encoding="utf-8",
        )
        (root / "src/domain/Button.tsx").write_text(
            'import { api } from "@/infrastructure/api";\nexport const Button = () => null;\n',
            encoding="utf-8",
        )
        (root / "src/web/render.ts").write_text("export const render = 1;\n", encoding="utf-8")
        (root / "src/infrastructure/api.ts").write_text("export const api = 1;\n", encoding="utf-8")
        found = architecture.analyze(root, "typescript")

    dependencias = {(violation.path, violation.rule) for violation in found}
    check(("src/domain/model.ts", "capa-dependencia") in dependencias, str(dependencias))
    check(("src/domain/alias.ts", "capa-dependencia") in dependencias, str(dependencias))
    check(("src/domain/Button.tsx", "capa-dependencia") in dependencias, str(dependencias))


def test_assertions_por_caso() -> None:
    """Comentarios y strings no son evidencia; cada caso cuenta por separado."""
    casos = [
        ("python", "tests/test_a.py", "def test_a():\n    pass\n", 1),
        (
            "python",
            "tests/test_a.py",
            "def helper():\n    assert True\n\n\ndef test_a():\n    pass\n",
            1,
        ),
        ("python", "tests/test_a.py", "def test_a():\n    assert value() == 1\n", 0),
        ("go", "app_test.go", 'package x\n\nfunc TestA(t *testing.T) {\n\t// t.Error("x")\n}\n', 1),
        ("go", "app_test.go", 'package x\n\nfunc TestA(t *testing.T) {\n\tt.Error("x")\n}\n', 0),
        ("rust", "src/lib.rs", "#[test]\nfn a() {\n    // assert_eq!(1, 1);\n}\n", 1),
        ("rust", "src/lib.rs", "#[test]\nfn a() {\n    assert_eq!(1, 1);\n}\n", 0),
        (
            "typescript",
            "a.test.ts",
            'it("a", () => {\n  // expect(1).toBe(1);\n});\n',
            1,
        ),
        ("typescript", "a.test.ts", 'it("a", () => {\n  expect(1).toBe(1);\n});\n', 0),
    ]
    for language, relative, text, esperados in casos:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            found = test_quality.analyze(root, language)
        sin_assert = [violation for violation in found if violation.rule == "test-sin-assert"]
        check(len(sin_assert) == esperados, f"{language} {relative}: {found}")


def test_repo_no_reporta_herramienta_ausente() -> None:
    """Una herramienta que falta no se convierte en hallazgo."""
    found = lint.repo_violations(["[X] falta 'ls-lint' (ver README)"])

    check(not found, str(found))


def test_rust_unwrap_solo_en_produccion() -> None:
    """Unwrap dentro de #[cfg(test)] no es deuda de produccion."""
    unit = solid.Unit(
        "src/service.rs",
        "fn f() {\n    x.unwrap();\n}\n\n#[cfg(test)]\nmod tests {\n"
        "    fn a() {\n        y.unwrap();\n    }\n}\n",
        (),
    )

    found = nullsafety.unwrap_violations([unit])

    check(len(found) == 1, str([(v.line, v.rule) for v in found]))


def test_overlay_engine_lee_el_indice() -> None:
    """El gate interno analiza lo staged aunque el archivo falte en el worktree."""
    original = lint.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            path = repo / "Java-teacher/src/main/java/app/A.java"
            path.parent.mkdir(parents=True)
            path.write_text(
                "package app;\n\nclass A {\n  void f(String value) {\n"
                "    if (value == null) { return; }\n  }\n}\n",
                encoding="utf-8",
            )
            _init_repo(repo)
            _git(repo, "add", "-A")
            path.unlink()
            lint.ROOT = repo
            overlay = portable_quality.materialize_index(repo)
            check(overlay is not None, "no materializo el indice")
            overlay = cast(Path, overlay)
            try:
                found = lint.overlay_engine(overlay, {"Java-teacher/src/main/java/app/A.java"})
            finally:
                shutil.rmtree(overlay, ignore_errors=True)
    finally:
        lint.ROOT = original

    check(any(violation.rule == "comparacion-null" for violation in found), str(found))


def test_overlay_engine_lee_el_commit() -> None:
    """--base evalua el commit aunque la copia local este corregida."""
    original = lint.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            path = repo / "Java-teacher/src/main/java/app/A.java"
            path.parent.mkdir(parents=True)
            path.write_text(
                "package app;\n\nclass A {\n  void f(String value) {\n"
                "    if (value == null) { return; }\n  }\n}\n",
                encoding="utf-8",
            )
            _init_repo(repo)
            _commit_all(repo, "base")
            path.write_text("package app;\n\nclass A {\n}\n", encoding="utf-8")
            lint.ROOT = repo
            overlay = portable_quality.materialize_head(repo)
            check(overlay is not None, "no materializo HEAD")
            overlay = cast(Path, overlay)
            try:
                found = lint.overlay_engine(overlay, {"Java-teacher/src/main/java/app/A.java"})
            finally:
                shutil.rmtree(overlay, ignore_errors=True)
    finally:
        lint.ROOT = original

    check(any(violation.rule == "comparacion-null" for violation in found), str(found))


def test_overlay_no_enlaza_artefactos() -> None:
    """La copia temporal no enlaza build/target/dist de la copia local."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        (repo / "build").mkdir()
        (repo / "build" / "out.txt").write_text("local\n", encoding="utf-8")
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "-A")
        overlay = portable_quality.materialize_index(repo)
        check(overlay is not None, "no materializo el indice")
        overlay = cast(Path, overlay)
        try:
            check(not (overlay / "build").exists(), "enlazo un artefacto generado")
            check((overlay / "app.py").is_file(), "no materializo el indice")
        finally:
            shutil.rmtree(overlay, ignore_errors=True)


def _proyecto_con_test_rojo(repo: Path) -> None:
    """Proyecto limpio con un test que falla por comportamiento."""
    (repo / "pyproject.toml").write_text('[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8")
    (repo / "app.py").write_text(
        '"""App."""\n\n\ndef value() -> int:\n    """Dos."""\n    return 2\n',
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text(
        '"""Tests."""\n\nfrom app import value\n\n\ndef test_value() -> None:\n'
        '    """Valor."""\n    assert value() == 1\n',
        encoding="utf-8",
    )


def test_cli_verify_sin_validate_bloquea() -> None:
    """--project --verify sin --validate tampoco aprueba un test rojo."""
    if not (has_tool("ruff") and has_tool("pytest")):
        skip_test("faltan ruff o pytest: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        _proyecto_con_test_rojo(repo)
        _commit_all(repo, "base")

        proc = _cli("--project", str(repo), "--ignore", "S101", "--verify", "--json")

    payload = json.loads(proc.stdout)
    check(proc.returncode == 1, f"esperaba 1: {proc.stdout[:300]}")
    check(
        any(violation["rule"] == "comando-falla" for violation in payload["violations"]),
        str(payload["violations"]),
    )


def test_ignore_comando_falla_no_destraba() -> None:
    """Un test rojo no se puede ignorar con --ignore comando-falla."""
    if not (has_tool("ruff") and has_tool("pytest")):
        skip_test("faltan ruff o pytest: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        _proyecto_con_test_rojo(repo)
        _commit_all(repo, "base")

        proc = _cli(
            "--project",
            str(repo),
            "--validate",
            "--ignore",
            "comando-falla",
            "--verify",
            "--json",
        )

    payload = json.loads(proc.stdout)
    check(proc.returncode == 1, f"esperaba 1: {proc.stdout[:300]}")
    check(
        any(violation["rule"] == "comando-falla" for violation in payload["violations"]),
        str(payload["violations"]),
    )
    check(
        any(
            item["name"] == "excepciones" and item["status"] == "rechazado"
            for item in payload["checks"]
        ),
        str(payload["checks"]),
    )


def test_verify_node_sin_tests_es_incompleto() -> None:
    """Un build solo de sintaxis no reemplaza a los tests obligatorios."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "package.json").write_text(
            '{"name": "x", "scripts": {"build": "true"}}', encoding="utf-8"
        )
        project = lint.Project("node", folder, [])

        status, violations, checks, unverified = portable_quality._verify_project(project, folder)

    check(status == 2, f"esperaba 2, obtuve {status}")
    check(not violations, str(violations))
    check(any(item.status == "incompleto" for item in checks), str(checks))
    check(any("sin comando de tests" in item for item in unverified), str(unverified))


def test_zero_tests_otros_runners() -> None:
    """Cargo, npm y Maven tambien detectan cero casos ejecutados."""
    check(
        bool(
            portable_quality._zero_tests(
                "cargo test", "test result: ok. 0 passed; 0 failed; 3 ignored", 0
            )
        ),
        "cargo",
    )
    check(bool(portable_quality._zero_tests("npm test", "No tests found", 0)), "npm")
    check(bool(portable_quality._zero_tests("mvn test", "Tests run: 0, Failures: 0", 0)), "mvn")
    check(
        not portable_quality._zero_tests(
            "cargo test", "test result: ok. 3 passed; 0 failed; 0 ignored", 0
        ),
        "cargo con tests",
    )


def test_assertions_typescript_rust_y_python_anidado() -> None:
    """Un caso vacio al lado de uno bueno sigue bloqueando, en cada parser."""
    casos = [
        (
            "typescript",
            "a.test.ts",
            'it("a", () => { expect(1).toBe(1); });\nit("b", () => { run(); });\n',
            1,
        ),
        (
            "rust",
            "src/lib.rs",
            "#[test]\nfn a() { assert_eq!(1, 1); }\n\n#[test]\nfn b() { run(); }\n",
            1,
        ),
        (
            "python",
            "tests/test_a.py",
            "def test_a():\n    def helper():\n        assert True\n    pass\n",
            1,
        ),
    ]
    for language, relative, text, esperados in casos:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            found = test_quality.analyze(root, language)
        sin_assert = [violation for violation in found if violation.rule == "test-sin-assert"]
        check(len(sin_assert) == esperados, f"{language}: {found}")


def test_coverage_inventario_detecta_ausente() -> None:
    """Un archivo de produccion fuera del reporte impide aprobar cobertura."""
    original = coverage_gate.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "python-teacher" / "src").mkdir(parents=True)
            (root / "python-teacher" / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
            (root / "python-teacher" / "src" / "b.py").write_text("x = 1\n", encoding="utf-8")
            coverage_gate.ROOT = root
            missing = coverage_gate.missing_files("python", {"src/a.py": 100.0})
    finally:
        coverage_gate.ROOT = original

    check(missing == ["python-teacher/src/b.py"], str(missing))


def test_at_root_aisla_los_comandos() -> None:
    """El contexto de ejecucion mueve ROOT al arbol materializado y lo restaura."""
    original = common.ROOT
    with tempfile.TemporaryDirectory() as tmp, lint.at_root(Path(tmp)):
        target = Path(tmp)
        check(target == common.ROOT, str(common.ROOT))
    check(original == common.ROOT, str(common.ROOT))


def test_formato_python_portable() -> None:
    """Ruff Format bloquea el archivo mal formateado y --fix lo corrige."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado: corre tools/setup.ps1")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (repo / "app.py").write_text(
            '"""App."""\n\n\ndef value() -> int:\n    """Uno."""\n    return 1\n',
            encoding="utf-8",
        )
        (repo / "bad.py").write_text('"""B."""\n\nVALUE=1\n', encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            '"""T."""\n\nfrom app import value\n\n\ndef test_v() -> None:\n'
            '    """V."""\n    assert value() == 1\n',
            encoding="utf-8",
        )
        _commit_all(repo, "base")

        antes = _cli("--project", str(repo), "--validate", "--ignore", "S101", "--json")
        _cli("--project", str(repo), "--validate", "--ignore", "S101", "--fix", "--json")
        despues = _cli("--project", str(repo), "--validate", "--ignore", "S101", "--json")

    payload_antes = json.loads(antes.stdout)
    reglas_antes = {violation["rule"] for violation in payload_antes["violations"]}
    reglas_despues = {violation["rule"] for violation in json.loads(despues.stdout)["violations"]}
    check("formato" in reglas_antes, str(reglas_antes))
    check(
        any(
            violation["rule"] == "formato" and violation["path"] == "bad.py"
            for violation in payload_antes["violations"]
        ),
        str(payload_antes["violations"]),
    )
    check("formato" not in reglas_despues, str(reglas_despues))


def test_rutinas_python() -> None:
    """Rutina larga y rutina compleja bloquean; la corta y cohesiva pasa."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        body = "\n".join(f"    x{i} = {i}" for i in range(50))
        (root / "long.py").write_text(f"def larga():\n{body}\n", encoding="utf-8")
        branches = "\n".join(f"    if x == {i}:\n        y = {i}" for i in range(12))
        (root / "complex.py").write_text(f"def compleja(x):\n{branches}\n", encoding="utf-8")
        (root / "ok.py").write_text("def corta():\n    return 1\n", encoding="utf-8")
        project = lint.Project(
            "python",
            root,
            [str(root / "long.py"), str(root / "complex.py"), str(root / "ok.py")],
        )
        found = portable_quality.routine_violations(project, root, "python")

    reglas = {violation.rule for violation in found}
    check("rutina-larga" in reglas, str(reglas))
    check("rutina-compleja" in reglas, str(reglas))
    check(
        not any(violation.path == "ok.py" for violation in found),
        str([(violation.path, violation.rule) for violation in found]),
    )


def test_java_construccion_por_contexto() -> None:
    """Serializador y cliente: tipo resuelto, @Bean permitido, bucle prohibido."""
    java = """package app;

class A {
  // new ObjectMapper()
  @Bean
  ObjectMapper mapper() {
    return new ObjectMapper();
  }

  void corto() {
    new ObjectMapper();
  }

  void calificado() {
    new com.fasterxml.jackson.databind.ObjectMapper();
  }

  void loop(List<String> xs) {
    for (String x : xs) {
      new OkHttpClient();
    }
  }

  Money money() {
    return new Money(1);
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "src/main/java/app/A.java"
        path.parent.mkdir(parents=True)
        path.write_text(java, encoding="utf-8")
        found = [
            violation
            for file in java_quality.scan(root)
            for violation in java_quality.strict_violations(file)
        ]

    serializadores = [v for v in found if v.rule == "serializador-manual"]
    clientes = [v for v in found if v.rule == "cliente-en-loop"]
    check(len(serializadores) == 2, str([(v.line, v.rule) for v in serializadores]))
    check(len(clientes) == 1, str([(v.line, v.rule) for v in clientes]))
    check(not any(v.line == 14 for v in serializadores), "marco el @Bean")


def test_zero_npm_sin_reporte() -> None:
    """Un script que no es un runner de tests no cuenta como evidencia."""
    check(
        bool(portable_quality._zero_tests("npm test", "v22.1.0", 0)),
        "node --version paso como test",
    )
    check(
        bool(portable_quality._zero_tests("npm test", "test readiness ok", 0)),
        "un texto sin conteo paso como test",
    )
    check(
        bool(portable_quality._zero_tests("npm test", "# tests 1", 0)),
        "un texto con # tests paso como test",
    )
    check(
        not portable_quality._zero_tests("npm test", "ℹ pass 1\nℹ tests 1", 0),
        "el reporter nativo de Node fue rechazado",
    )
    check(
        bool(portable_quality._zero_tests("npm test", "ℹ pass 0\nℹ skipped 1\nℹ tests 1", 0)),
        "una suite toda omitida paso como test",
    )
    check(
        bool(portable_quality._zero_tests("npm test", "Tests: 1 passed", 0)),
        "un texto con Tests: paso como test",
    )
    check(
        bool(portable_quality._zero_tests("npm test", "Tests: 1 passed\nTime: 1s", 0)),
        "Tests: con Time paso como test",
    )
    check(
        not portable_quality._zero_tests(
            "npm test",
            "Test Suites: 1 passed, 1 total\nTests: 3 passed, 3 total\nTime: 1s",
            0,
        ),
        "un runner real no deberia bloquear",
    )
    check(
        not portable_quality._zero_tests(
            "npm test",
            "TAP version 13\n1..1\nok 1 - suma\n# tests 1\n# pass 1",
            0,
        ),
        "TAP real rechazado",
    )


def test_coverage_canonico_por_ruta() -> None:
    """Dos archivos con el mismo nombre en carpetas distintas no se confunden."""
    original = coverage_gate.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for carpeta in ("a", "b"):
                (root / "typescript-teacher" / "src" / carpeta).mkdir(parents=True)
                (root / "typescript-teacher" / "src" / carpeta / "order.ts").write_text(
                    "export const x = 1;\n", encoding="utf-8"
                )
            coverage_gate.ROOT = root
            missing = coverage_gate.missing_files("typescript", {"src/a/order.ts": 100.0})
    finally:
        coverage_gate.ROOT = original

    check(missing == ["typescript-teacher/src/b/order.ts"], str(missing))


def test_cli_go_formato() -> None:
    """Go portable bloquea un archivo que gofmt cambiaria."""
    if not has_tool("gofmt"):
        skip_test("gofmt no esta instalado")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "go.mod").write_text("module example.com/x\n\ngo 1.22\n", encoding="utf-8")
        (repo / "app.go").write_text(
            "package x\n\nfunc Value( ) int { return 1 }\n", encoding="utf-8"
        )
        (repo / "app_test.go").write_text(
            'package x\n\nimport "testing"\n\nfunc TestValue(t *testing.T) {\n'
            '\tif Value() != 1 {\n\t\tt.Error("x")\n\t}\n}\n',
            encoding="utf-8",
        )
        _commit_all(repo, "base")

        proc = _cli("--project", str(repo), "--validate", "--json")

    payload = json.loads(proc.stdout)
    check(
        any(violation["rule"] == "formato" for violation in payload["violations"]),
        str(payload["violations"]),
    )


def test_cli_rutina_python() -> None:
    """Una funcion lineal de 100 lineas bloquea por rutina-larga."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        body = "\n".join(f"    x{i} = {i}" for i in range(100))
        (repo / "long.py").write_text(f'"""L."""\n\n\ndef larga():\n    """Cien."""\n{body}\n')
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            '"""T."""\n\n\ndef test_v() -> None:\n    """V."""\n    assert True\n',
            encoding="utf-8",
        )
        _commit_all(repo, "base")

        proc = _cli("--project", str(repo), "--validate", "--ignore", "S101", "--json")

    payload = json.loads(proc.stdout)
    check(
        any(violation["rule"] == "rutina-larga" for violation in payload["violations"]),
        str(payload["violations"][:5]),
    )


def test_java_rutinas() -> None:
    """Constructor largo y metodo complejo bloquean; el metodo corto pasa."""
    body = "\n".join(f"    int x{i} = {i};" for i in range(50))
    java = f"""package app;

class A {{
  A() {{
{body}
  }}

  void corto() {{
    run();
  }}

  void compleja(int x) {{
    if (x == 1) {{ run(); }}
    if (x == 2) {{ run(); }}
    if (x == 3) {{ run(); }}
    if (x == 4) {{ run(); }}
    if (x == 5) {{ run(); }}
    if (x == 6) {{ run(); }}
    if (x == 7) {{ run(); }}
    if (x == 8) {{ run(); }}
    if (x == 9) {{ run(); }}
  }}
}}
"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "src/main/java/app/A.java"
        path.parent.mkdir(parents=True)
        path.write_text(java, encoding="utf-8")
        found = [
            violation
            for file in java_quality.scan(root)
            for violation in java_quality.strict_violations(file)
        ]

    reglas = [
        (violation.line, violation.rule)
        for violation in found
        if violation.rule.startswith("rutina")
    ]
    check((4, "rutina-larga") in reglas, str(reglas))
    check(any(rule == "rutina-compleja" for _, rule in reglas), str(reglas))
    check(not any(line == 55 for line, _ in reglas), str(reglas))


def test_ts_rutinas() -> None:
    """Un componente largo bloquea; el corto pasa."""
    body = "\n".join(f"  const v{i} = {i};" for i in range(50))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "App.tsx").write_text(
            f"export function App() {{\n{body}\n  return null;\n}}\n", encoding="utf-8"
        )
        (root / "Ok.tsx").write_text(
            "export function Ok() {\n  return null;\n}\n", encoding="utf-8"
        )
        (root / "Arrow.tsx").write_text(
            f"const Arrow = (): null => {{\n{body}\n  return null;\n}};\n", encoding="utf-8"
        )
        (root / "Method.tsx").write_text(
            f"class View {{\n  render(): null {{\n{body}\n    return null;\n  }}\n}}\n",
            encoding="utf-8",
        )
        (root / "Callback.tsx").write_text(
            f"items.map((x) => {{\n{body}\n  return x;\n}});\n", encoding="utf-8"
        )
        (root / "OneLine.tsx").write_text(
            "const one = (x) => x;\nif (x) { run(); }\n", encoding="utf-8"
        )
        (root / "Generic.tsx").write_text(
            f"class Generic {{\n  render<T>(x: T): T {{\n{body}\n    return x;\n  }}\n}}\n",
            encoding="utf-8",
        )
        (root / "ObjectReturn.tsx").write_text(
            f"function make(): {{ a: number }} {{\n{body}\n  return {{ a: 1 }};\n}}\n",
            encoding="utf-8",
        )
        (root / "IfOnly.tsx").write_text(
            "export function wrapper() {\n  if (x) {\n    run();\n  }\n}\n",
            encoding="utf-8",
        )
        (root / "GenericFunction.tsx").write_text(
            f"export function generic<T>(x: T): T {{\n{body}\n  return x;\n}}\n",
            encoding="utf-8",
        )
        (root / "GenericArrow.tsx").write_text(
            f"const genericArrow = <T,>(x: T): T => {{\n{body}\n  return x;\n}};\n",
            encoding="utf-8",
        )
        (root / "NestedGeneric.tsx").write_text(
            f"export function nested<T extends Record<string, number>>(x: T): T {{\n"
            f"{body}\n  return x;\n}}\n",
            encoding="utf-8",
        )
        (root / "Overload.tsx").write_text(
            f"export function over(x: string): void;\nexport function over(x: any) {{\n"
            f"{body}\n}}\n",
            encoding="utf-8",
        )
        (root / "Multiline.tsx").write_text(
            f"export function multi(\n  x: number,\n): number {{\n{body}\n  return x;\n}}\n",
            encoding="utf-8",
        )
        (root / "FnTypeGeneric.tsx").write_text(
            f"export function fnType<T extends () => number>(x: T): T {{\n"
            f"{body}\n  return x;\n}}\n",
            encoding="utf-8",
        )
        (root / "Generator.tsx").write_text(
            f"export function* gen<T>(x: T): Generator<T> {{\n{body}\n  yield x;\n}}\n",
            encoding="utf-8",
        )
        project = lint.Project(
            "node",
            root,
            [
                str(root / "App.tsx"),
                str(root / "Ok.tsx"),
                str(root / "Arrow.tsx"),
                str(root / "Method.tsx"),
                str(root / "Callback.tsx"),
                str(root / "OneLine.tsx"),
                str(root / "Generic.tsx"),
                str(root / "ObjectReturn.tsx"),
                str(root / "IfOnly.tsx"),
                str(root / "GenericFunction.tsx"),
                str(root / "GenericArrow.tsx"),
                str(root / "NestedGeneric.tsx"),
                str(root / "Overload.tsx"),
                str(root / "Multiline.tsx"),
                str(root / "FnTypeGeneric.tsx"),
                str(root / "Generator.tsx"),
            ],
        )
        found = portable_quality.routine_violations(project, root, "typescript")

    check(
        any(
            violation.rule == "rutina-larga" and violation.path == "App.tsx" for violation in found
        ),
        str([(violation.path, violation.rule) for violation in found]),
    )
    check(
        not any(violation.path == "Ok.tsx" for violation in found),
        str([(violation.path, violation.rule) for violation in found]),
    )
    for name in (
        "Arrow.tsx",
        "Method.tsx",
        "Callback.tsx",
        "Generic.tsx",
        "ObjectReturn.tsx",
        "GenericFunction.tsx",
        "GenericArrow.tsx",
        "NestedGeneric.tsx",
        "Overload.tsx",
        "Multiline.tsx",
        "FnTypeGeneric.tsx",
        "Generator.tsx",
    ):
        check(
            any(violation.rule == "rutina-larga" and violation.path == name for violation in found),
            f"{name}: {[(violation.path, violation.rule) for violation in found]}",
        )
    check(
        not any(violation.path == "OneLine.tsx" for violation in found),
        str([(violation.path, violation.rule) for violation in found]),
    )
    check(
        not any(
            violation.path == "IfOnly.tsx" and violation.message.startswith("if:")
            for violation in found
        ),
        str([(violation.path, violation.rule, violation.message) for violation in found]),
    )


def test_cli_base_formato_no_depende_de_la_copia() -> None:
    """--base reporta el formato del commit aunque la copia local este arreglada."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (repo / "app.py").write_text('"""App."""\n\nVALUE = 1\n', encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            '"""T."""\n\n\ndef test_v() -> None:\n    """V."""\n    assert True\n',
            encoding="utf-8",
        )
        _commit_all(repo, "base")
        (repo / "app.py").write_text('"""App."""\n\nVALUE=1\n', encoding="utf-8")
        _commit_all(repo, "rompe formato")
        (repo / "app.py").write_text('"""App."""\n\nVALUE = 1\n', encoding="utf-8")

        proc = _cli(
            "--project", str(repo), "--validate", "--base", "HEAD~1", "--ignore", "S101", "--json"
        )

    payload = json.loads(proc.stdout)
    formatos = [violation for violation in payload["violations"] if violation["rule"] == "formato"]
    check(len(formatos) == 1, str(payload["violations"][:5]))
    check(formatos[0]["path"] == "app.py", str(formatos[0]))


def test_cli_staged_formato_lee_el_indice() -> None:
    """--staged reporta el formato del indice aunque la copia local este arreglada."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (repo / "app.py").write_text('"""App."""\n\nVALUE=1\n', encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            '"""T."""\n\n\ndef test_v() -> None:\n    """V."""\n    assert True\n',
            encoding="utf-8",
        )
        _commit_all(repo, "base")
        (repo / "app.py").write_text('"""App."""\n\nVALUE=2\n', encoding="utf-8")
        _git(repo, "add", "app.py")
        (repo / "app.py").write_text('"""App."""\n\nVALUE = 2\n', encoding="utf-8")

        proc = _cli("--project", str(repo), "--validate", "--staged", "--ignore", "S101", "--json")

    payload = json.loads(proc.stdout)
    formatos = [violation for violation in payload["violations"] if violation["rule"] == "formato"]
    check(len(formatos) == 1, str(payload["violations"][:5]))
    check(formatos[0]["path"] == "app.py", str(formatos[0]))


def test_formato_dos_archivos_mismo_nombre() -> None:
    """Dos converter.py en carpetas distintas se reportan por separado."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        for folder in ("first", "second"):
            (repo / folder).mkdir()
            (repo / folder / "converter.py").write_text('"""C."""\n\nVALUE=1\n', encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            '"""T."""\n\n\ndef test_v() -> None:\n    """V."""\n    assert True\n',
            encoding="utf-8",
        )
        _commit_all(repo, "base")

        proc = _cli("--project", str(repo), "--validate", "--ignore", "S101", "--json")

    payload = json.loads(proc.stdout)
    paths = sorted(
        violation["path"] for violation in payload["violations"] if violation["rule"] == "formato"
    )
    check(paths == ["first/converter.py", "second/converter.py"], str(paths))


def test_head_overlay_ignora_export_ignore() -> None:
    """El arbol de HEAD incluye archivos con export-ignore."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "quote.py").write_text('"""Q."""\n\nVALUE=1\n', encoding="utf-8")
        (repo / ".gitattributes").write_text("quote.py export-ignore\n", encoding="utf-8")
        _commit_all(repo, "base")
        overlay = portable_quality.materialize_head(repo)
        try:
            check(overlay is not None, "no materializo HEAD")
            overlay = cast(Path, overlay)
            check((overlay / "quote.py").is_file(), "export-ignore omitio quote.py")
        finally:
            if overlay is not None:
                shutil.rmtree(overlay, ignore_errors=True)


def test_cli_base_detecta_export_ignore() -> None:
    """--base detecta el formato de un archivo con export-ignore."""
    if not has_tool("ruff"):
        skip_test("ruff no esta instalado")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (repo / "app.py").write_text('"""App."""\n\nVALUE = 1\n', encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            '"""T."""\n\n\ndef test_v() -> None:\n    """V."""\n    assert True\n',
            encoding="utf-8",
        )
        _commit_all(repo, "base")
        (repo / "quote.py").write_text('"""Q."""\n\nVALUE=1\n', encoding="utf-8")
        (repo / ".gitattributes").write_text("quote.py export-ignore\n", encoding="utf-8")
        _commit_all(repo, "rompe formato")
        (repo / "quote.py").write_text('"""Q."""\n\nVALUE = 1\n', encoding="utf-8")

        proc = _cli(
            "--project", str(repo), "--validate", "--base", "HEAD~1", "--ignore", "S101", "--json"
        )

    payload = json.loads(proc.stdout)
    formatos = [violation for violation in payload["violations"] if violation["rule"] == "formato"]
    check(
        any(violation["path"] == "quote.py" for violation in formatos),
        str(payload["violations"][:5]),
    )


def test_pytest_xfail_solo_bloquea() -> None:
    """Una suite con solo xfail no es evidencia de entrega."""
    check(
        bool(portable_quality._zero_tests("pytest", "1 xfailed in 0.01s", 0)),
        "xfail solo paso como test",
    )
    check(
        not portable_quality._zero_tests("pytest", "1 passed, 1 xfailed in 0.01s", 0),
        "un pase real con un xfail fue rechazado",
    )


def test_java_null_parentesis_y_cast() -> None:
    """Parentesis anidados y casts no esquivan la regla de null."""
    java = """package app;

class A {
  void f(Object item) {
    if (item == ((null))) { return; }
    if (item == (Object) null) { return; }
    if (item != ((Object) null)) { return; }
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "src/main/java/app/A.java"
        path.parent.mkdir(parents=True)
        path.write_text(java, encoding="utf-8")
        found = [
            violation
            for file in java_quality.scan(root)
            for violation in java_quality.strict_violations(file)
        ]

    check(
        len([v for v in found if v.rule == "comparacion-null"]) == 3,
        str([(v.line, v.rule) for v in found]),
    )


def test_java_record_copia_defensiva() -> None:
    """El record comparte la lista salvo copia en su propio constructor."""
    casos = {
        "directo": (
            "record Cart(List<String> items) {\n  Cart { this.items = items; }\n}\n",
            1,
        ),
        "vista": (
            "import java.util.*;\nrecord Cart(List<String> items) {\n"
            "  Cart { this.items = Collections.unmodifiableList(items); }\n}\n",
            1,
        ),
        "copia": (
            "import java.util.*;\nrecord Cart(List<String> items) {\n"
            "  Cart { this.items = List.copyOf(items); }\n}\n",
            0,
        ),
        "otro metodo": (
            "import java.util.*;\nrecord Cart(List<String> items) {\n"
            "  Cart { this.items = items; }\n"
            "  List<String> safe() { return List.copyOf(items); }\n}\n",
            1,
        ),
        "arraylist": (
            "import java.util.*;\nrecord Cart(List<String> items) {\n"
            "  Cart { this.items = new ArrayList<>(items); }\n}\n",
            1,
        ),
        "compacto": (
            "import java.util.*;\nrecord Cart(List<String> items) {\n"
            "  Cart { items = List.copyOf(items); }\n}\n",
            0,
        ),
        "canonico": (
            "import java.util.*;\nrecord Cart(List<String> items) {\n"
            "  Cart(List<String> items) { this.items = List.copyOf(items); }\n}\n",
            0,
        ),
        "condicional": (
            "import java.util.*;\nrecord Cart(List<String> items) {\n"
            "  Cart { if (items == null) { this.items = List.of(); } "
            "else { this.items = items; } }\n}\n",
            1,
        ),
        "calificado": (
            "import java.util.*;\nrecord Cart(java.util.List<String> items) {\n}\n",
            1,
        ),
        "condicional seguro": (
            "import java.util.*;\nrecord Cart(List<String> items) {\n"
            "  Cart { this.items = items == null ? List.of() : List.copyOf(items); }\n}\n",
            0,
        ),
        "if comparte": (
            "import java.util.*;\nrecord Cart(List<String> items) {\n"
            "  Cart { if (items.isEmpty()) { this.items = items; } "
            "else { this.items = List.copyOf(items); } }\n}\n",
            1,
        ),
        "if seguro": (
            "import java.util.*;\nrecord Cart(List<String> items) {\n"
            "  Cart { if (items == null) { this.items = List.of(); } "
            "else { this.items = List.copyOf(items); } }\n}\n",
            0,
        ),
    }
    for label, (text, esperados) in casos.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Cart.java").write_text(text, encoding="utf-8")
            found = contracts.analyze(root, "java")
        copias = [v for v in found if v.rule == "coleccion-mutable"]
        check(len(copias) == esperados, f"{label}: {copias}")


def test_enum_no_cuenta_comentarios() -> None:
    """Un valor de enum mencionado en un comentario sigue sin cobertura."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "status.ts").write_text(
            "enum Status { Ready, Cancelled, Closed }\n", encoding="utf-8"
        )
        (root / "status.test.ts").write_text(
            "// Status.Cancelled y Status.Closed\n"
            "describe('x', () => { expect(Status.Ready).toBe(Status.Ready); });\n",
            encoding="utf-8",
        )
        found = contracts.analyze(root, "typescript")

    enum = [v for v in found if v.rule == "enum-sin-cobertura"]
    check(len(enum) == 1, str(found))
    check("Cancelled" in enum[0].message and "Closed" in enum[0].message, enum[0].message)


def test_cli_verify_xfail_bloquea() -> None:
    """Una suite con solo xfail no aprueba la entrega."""
    if not (has_tool("ruff") and has_tool("pytest")):
        skip_test("faltan ruff o pytest")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (repo / "app.py").write_text(
            '"""App."""\n\n\ndef value() -> int:\n    """Dos."""\n    return 2\n',
            encoding="utf-8",
        )
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            '"""T."""\n\nimport pytest\n\nfrom app import value\n\n\n'
            '@pytest.mark.xfail(reason="1 passed")\n'
            'def test_value() -> None:\n    """V."""\n    assert value() == 1\n',
            encoding="utf-8",
        )
        _commit_all(repo, "base")

        proc = _cli(
            "--project",
            str(repo),
            "--validate",
            "--ignore",
            "S101",
            "--verify",
            "--json",
        )

    payload = json.loads(proc.stdout)
    check(
        any(violation["rule"] == "sin-tests-ejecutados" for violation in payload["violations"]),
        str(payload["violations"]),
    )


def test_head_overlay_sin_dependencias_locales() -> None:
    """La verificacion no lee node_modules/vendor de la copia local."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        (repo / ".gitignore").write_text("vendor/\n", encoding="utf-8")
        (repo / "vendor").mkdir()
        (repo / "vendor" / "dep.py").write_text("y = 1\n", encoding="utf-8")
        _commit_all(repo, "base")
        for deps, esperado in ((True, True), (False, False)):
            overlay = portable_quality.materialize_head(repo, deps=deps)
            if overlay is None:
                check(False, "no materializo HEAD")
                continue
            try:
                check((overlay / "vendor").exists() is esperado, f"deps={deps}")
            finally:
                shutil.rmtree(overlay, ignore_errors=True)


def test_cli_verify_test_sin_cambio() -> None:
    """Un cambio de produccion que ningun test referencia bloquea."""
    if not (has_tool("ruff") and has_tool("pytest")):
        skip_test("faltan ruff o pytest")
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (repo / "app.py").write_text(
            '"""App."""\n\n\ndef total(x: int) -> int:\n    """Total."""\n    return x\n',
            encoding="utf-8",
        )
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            '"""T."""\n\nfrom app import total\n\n\ndef test_t() -> None:\n'
            '    """T."""\n    assert total(1) == 1\n',
            encoding="utf-8",
        )
        _commit_all(repo, "base")
        (repo / "app.py").write_text(
            '"""App."""\n\n\ndef total(x: int) -> int:\n    """Total."""\n'
            '    if x < 0:\n        raise ValueError("negativo")\n    return x\n',
            encoding="utf-8",
        )
        (repo / "tests" / "test_app.py").write_text(
            '"""T."""\n\n\ndef test_t() -> None:\n    """T."""\n    assert int("42") == 42\n',
            encoding="utf-8",
        )
        _commit_all(repo, "cambio")

        proc = _cli(
            "--project",
            str(repo),
            "--validate",
            "--base",
            "HEAD~1",
            "--verify",
            "--ignore",
            "S101",
            "--json",
        )

    payload = json.loads(proc.stdout)
    check(
        any(violation["rule"] == "test-sin-cambio" for violation in payload["violations"]),
        str(payload["violations"]),
    )


def test_node_script_falso_no_es_runner() -> None:
    """Un script suelto no se acepta como runner de tests."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "package.json").write_text(
            json.dumps({"name": "x", "scripts": {"test": 'node -e "console.log(1)"'}}),
            encoding="utf-8",
        )
        project = lint.Project("node", folder, [])
        check(portable_quality._node_runner_missing(project), "acepto node -e")
        (folder / "package.json").write_text(
            json.dumps({"name": "x", "scripts": {"test": "node -e \"console.log('jest')\""}}),
            encoding="utf-8",
        )
        check(portable_quality._node_runner_missing(project), "acepto jest en un texto")
        (folder / "package.json").write_text(
            json.dumps({"name": "x", "scripts": {"test": "npm run unit", "unit": "jest"}}),
            encoding="utf-8",
        )
        check(not portable_quality._node_runner_missing(project), "rechazo alias npm run unit")
        (folder / "package.json").write_text(
            '{"name": "x", "scripts": {"test": "jest"}}', encoding="utf-8"
        )
        check(not portable_quality._node_runner_missing(project), "rechazo jest")


def test_ignore_no_oculta_incompleto() -> None:
    """Ignorar el unico hallazgo no convierte en aprobado un control pendiente."""
    original = portable_quality._run_analysis
    violation = quality.Violation("app.py", 1, 1, "formato", "formato", "x", "formatter", True)

    def fake(root: Path, options: portable_quality.ValidateOptions) -> portable_quality.Analysis:
        del root, options
        return portable_quality.Analysis(1, [violation], [], [], ["mypy ausente"])

    portable_quality._run_analysis = fake
    buffer = io.StringIO()
    try:
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(buffer):
            status = portable_quality.portable_validate(
                Path(tmp),
                portable_quality.ValidateOptions(ignore=("formato",)),
                True,
            )
    finally:
        portable_quality._run_analysis = original

    payload = json.loads(buffer.getvalue())
    check(status == 2, f"esperaba 2, obtuve {status}")
    check(payload["ok"] is False and payload["verdict"] == "incompleto", str(payload))


def test_tests_touch_changes_suite_completa() -> None:
    """La suite completa cuenta aunque el test no este en el diff."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "pricing.py").write_text(
            '"""P."""\n\n\ndef price(x: int) -> int:\n    """P."""\n    return x\n',
            encoding="utf-8",
        )
        (root / "tests").mkdir()
        (root / "tests" / "test_pricing.py").write_text(
            '"""T."""\n\nfrom pricing import price\n\n\ndef test_p() -> None:\n'
            '    """P."""\n    assert price(1) == 1\n',
            encoding="utf-8",
        )
        project = lint.Project("python", root, [str(root / "pricing.py")])
        found = portable_quality._tests_touch_changes(project, root, {"pricing.py"})
        check(not found, str(found))

        (root / "tests" / "test_pricing.py").write_text(
            '"""T."""\n\n\ndef test_p() -> None:\n    """P."""\n'
            '    pricing = 1\n    assert int("42") == 42\n',
            encoding="utf-8",
        )
        found = portable_quality._tests_touch_changes(project, root, {"pricing.py"})
        check(len(found) == 1 and found[0].rule == "test-sin-cambio", str(found))


def test_java_convencion_null_en_produccion() -> None:
    """La convencion isNull/nonNull se exige en src/main, no solo en tests."""
    defectuoso = """package app;

import static java.util.Objects.isNull;
import static java.util.Objects.nonNull;
import java.util.Map;
import java.util.Objects;

class A {
  void f(Map<String, String> canonical, String attribute) {
    canonical.forEach((key, range) -> {
      final var previous = canonical.putIfAbsent(key, range);
      if (previous != null && !previous.equals(range)) {
        return;
      }
    });
    String value = attribute == null ? "" : attribute;
    if (Objects.nonNull(attribute)) {
      return;
    }
  }
}
"""
    correcto = """package app;

import static java.util.Objects.isNull;
import static java.util.Objects.nonNull;

class A {
  void f(String attribute, String previous) {
    if (nonNull(previous) && !previous.equals(attribute)) {
      return;
    }
    String value = isNull(attribute) ? "" : attribute;
  }
}
"""
    for text, esperado in ((defectuoso, 3), (correcto, 0)):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "src" / "main" / "java" / "app" / "A.java"
            path.parent.mkdir(parents=True)
            path.write_text(text, encoding="utf-8")
            found = java_quality.analyze(root)
        reglas = [
            violation
            for violation in found
            if violation.rule in {"comparacion-null", "null-lambda", "null-estatico"}
        ]
        check(len(reglas) == esperado, f"{esperado}: {[(v.rule, v.line) for v in reglas]}")
        if esperado:
            check(
                all(quality.action_of(violation) == "bloqueante" for violation in reglas),
                str([(v.rule, v.blocking) for v in reglas]),
            )


def test_review_exito_falso_despues_de_catch() -> None:
    """El exito fuera del catch tambien es un exito falso; el arreglo queda limpio."""
    defectuosos = {
        "python": (
            "f.py",
            "def f():\n    try:\n        repo.save(x)\n"
            "    except Exception as e:\n        log(e)\n    return True\n",
        ),
        "java": (
            "A.java",
            "class A {\n  boolean f() {\n    try { repo.save(x); } "
            "catch (Exception e) { log(e); }\n    return true;\n  }\n}\n",
        ),
        "typescript": (
            "a.ts",
            "function f() {\n  try { repo.save(x); } catch (e) { log(e); }\n  return true;\n}\n",
        ),
        "go": (
            "a.go",
            "func f() error {\n    if err := repo.Save(x); err != nil {\n"
            "        log(err)\n    }\n    return nil\n}\n",
        ),
        "rust": ("a.rs", "match r { Err(e) => { log(e); Ok(()) }, Ok(v) => Ok(v) }"),
    }
    correctos = {
        "python": (
            "f.py",
            "def f():\n    try:\n        repo.save(x)\n"
            "    except Exception as e:\n        log(e)\n        raise\n",
        ),
        "java": (
            "A.java",
            "class A {\n  boolean f() {\n    try { repo.save(x); } "
            "catch (Exception e) { log(e); return false; }\n    return true;\n  }\n}\n",
        ),
        "typescript": (
            "a.ts",
            "function f() {\n  try { repo.save(x); } catch (e) { log(e); return false; }\n"
            "  return true;\n}\n",
        ),
        "go": (
            "a.go",
            "func f() error {\n    if err := repo.Save(x); err != nil {\n"
            '        return fmt.Errorf("guardar: %w", err)\n    }\n    return nil\n}\n',
        ),
        "rust": ("a.rs", "match r { Err(e) => Err(e), Ok(v) => Ok(v) }"),
    }
    for language, (name, text) in defectuosos.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / name).write_text(text, encoding="utf-8")
            found = review_quality.analyze(root, language)
        check(any(v.rule == "exito-falso" for v in found), f"{language}: {found}")
    for language, (name, text) in correctos.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / name).write_text(text, encoding="utf-8")
            found = review_quality.analyze(root, language)
        check(not any(v.rule == "exito-falso" for v in found), f"{language}: {found}")


def test_review_outbox_ligado_al_evento() -> None:
    """Un outbox con el evento cubre; una variable homonima o un comentario no."""
    casos = {
        "variable suelta": (
            "f.py",
            "def f():\n    outbox = object()\n    repo.save(x)\n    publisher.publish(event)\n",
            1,
        ),
        "evento distinto": (
            "f.py",
            "def f():\n    repo.save(x)\n    outbox.save(other)\n    publisher.publish(event)\n",
            1,
        ),
        "outbox correcto": (
            "f.py",
            "def f():\n    repo.save(x)\n    outbox.save(event)\n    publisher.publish(event)\n",
            0,
        ),
        "metodos separados": (
            "A.java",
            "class A {\n  void guardar() { repo.save(x); }\n"
            "  void publicar() { publisher.publish(e); }\n}\n",
            0,
        ),
        "comentario": (
            "A.java",
            "class A {\n  void f() { repo.save(x); /* outbox */ publisher.publish(e); }\n}\n",
            1,
        ),
    }
    for name, (file_name, text, esperado) in casos.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / file_name).write_text(text, encoding="utf-8")
            found = review_quality.analyze(root, "python" if file_name.endswith(".py") else "java")
        reglas = [v for v in found if v.rule == "escritura-sin-outbox"]
        check(len(reglas) == esperado, f"{name}: {[(v.rule, v.line) for v in found]}")


def test_review_findfirst_por_test() -> None:
    """La cardinalidad de otro test no cubre el findFirst de este test."""
    defectuoso = """class ATest {
  @Test void nuevo() { Item i = items.findFirst(); }
  @Test void otro() { assertEquals(1, other.size()); }
}
"""
    correcto = """class ATest {
  @Test void nuevo() { Item i = items.findFirst(); assertEquals(1, items.size()); }
}
"""
    for text, esperado in ((defectuoso, 1), (correcto, 0)):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ATest.java").write_text(text, encoding="utf-8")
            found = review_quality.analyze(root, "java")
        reglas = [v for v in found if v.rule == "assert-findfirst"]
        check(len(reglas) == esperado, f"{esperado}: {[(v.rule, v.line) for v in found]}")


def test_review_serializacion_por_variable() -> None:
    """Serializar a variable y parsearla se reporta como sugerencia."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "f.py").write_text(
            "def f(x):\n    data = json.dumps(x)\n    return json.loads(data)\n",
            encoding="utf-8",
        )
        found = review_quality.analyze(root, "python")
    check(any(v.rule == "serializacion-variable" for v in found), str(found))
    check(all(not v.blocking for v in found if v.rule == "serializacion-variable"), str(found))


def test_review_asserts_debiles() -> None:
    """Subcadenas numericas y findFirst sin cardinalidad se reportan."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tests").mkdir()
        (root / "tests" / "test_a.py").write_text(
            'def test_a():\n    assert "25" in mensaje\n    assert "140" in mensaje\n',
            encoding="utf-8",
        )
        (root / "a.test.ts").write_text(
            'it("a", () => { const x = items.findFirst(); });\n', encoding="utf-8"
        )
        (root / "a_test.go").write_text(
            'package x\nfunc TestA(t *testing.T) { assert.Contains(t, msg, "25") }\n',
            encoding="utf-8",
        )
        (root / "a.rs").write_text(
            '#[test]\nfn a() { assert!(msg.contains("25")); }\n', encoding="utf-8"
        )
        found = (
            review_quality.analyze(root, "python")
            + review_quality.analyze(root, "typescript")
            + review_quality.analyze(root, "go")
            + review_quality.analyze(root, "rust")
        )
    reglas = {v.rule for v in found}
    check("assert-subcadena" in reglas, str(reglas))
    check("assert-findfirst" in reglas, str(reglas))


def test_review_evidencia_en_hallazgos() -> None:
    """Cada hallazgo bloqueante lleva entrada, condicion, resultado y prueba."""
    text = """def f():
    try:
        repo.save(x)
    except Exception as e:
        log(e)
    return True
"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "f.py").write_text(text, encoding="utf-8")
        found = review_quality.analyze(root, "python")
    hallazgo = next(v for v in found if v.rule == "exito-falso")
    etiquetas = {label for label, _ in hallazgo.evidence}
    check(hallazgo.blocking, "el exito falso debe bloquear")
    check(
        {"entrada", "condicion", "actual", "esperado", "impacto", "prueba"} <= etiquetas,
        str(etiquetas),
    )


def test_review_profundo_es_on_demand() -> None:
    """La fuente ambigua solo aparece con --review y es una sugerencia."""
    text = """class A {
  void f(Request request, Persisted persisted) {
    request.getSiteId();
    persisted.getSiteId();
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "A.java").write_text(text, encoding="utf-8")
        normal = review_quality.analyze(root, "java")
        profundo = review_quality.analyze(root, "java", deep=True)
    check(not any(v.rule == "fuente-ambigua" for v in normal), str(normal))
    sugerencia = next(v for v in profundo if v.rule == "fuente-ambigua")
    check(not sugerencia.blocking, "una senal sola no debe bloquear")


def test_hook_es_consultivo_y_conserva_el_hallazgo() -> None:
    """El hook permite el commit pero muestra el veredicto y el hallazgo."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "proj"
        (repo / "src" / "main" / "java" / "app").mkdir(parents=True)
        (repo / "pom.xml").write_text(
            "<project><modelVersion>4.0.0</modelVersion>"
            "<groupId>x</groupId><artifactId>x</artifactId><version>1</version></project>",
            encoding="utf-8",
        )
        (repo / "src" / "main" / "java" / "app" / "A.java").write_text(
            "package app;\n"
            "import static java.util.Objects.isNull;\n"
            "import static java.util.Objects.nonNull;\n"
            "class A {\n  boolean f() {\n"
            "    try { repo.save(x); } catch (Exception e) { log(e); }\n"
            "    return true;\n  }\n"
            "  boolean g(String previous) { return previous != null; }\n}\n",
            encoding="utf-8",
        )
        check(run(["git", "init", "-q"], cwd=repo).returncode == 0, "git init fallo")
        check(run(["git", "config", "user.email", "t@t.t"], cwd=repo).returncode == 0)
        check(run(["git", "config", "user.name", "t"], cwd=repo).returncode == 0)
        check(run(["git", "add", "-A"], cwd=repo).returncode == 0, "git add fallo")
        cmd = [sys.executable, str(lint.ROOT / "tools" / "lint.py")]
        manual = subprocess.run(  # noqa: S603 - argv fijo de los tests
            [*cmd, "--project", str(repo), "--validate", "--staged", "--json"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        hook = subprocess.run(  # noqa: S603 - argv fijo de los tests
            [*cmd, "--project", str(repo), "--hook", "--staged", "--json"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
    check(manual.returncode == 1, f"manual: {manual.returncode} {manual.stdout[-300:]}")
    check(hook.returncode == 0, f"hook: {hook.returncode} {hook.stdout[-300:]}")
    payload = json.loads(hook.stdout)
    check(payload["technical_verdict"] == "bloqueado", str(payload["technical_verdict"]))
    check(payload["hook_decision"] == "permitir", str(payload["hook_decision"]))
    check(
        any(item["rule"] == "exito-falso" for item in payload["violations"]),
        str([item["rule"] for item in payload["violations"]]),
    )
    null_item = next(
        (item for item in payload["violations"] if item["rule"] == "comparacion-null"),
        None,
    )
    if null_item is None:
        raise AssertionError(str([item["rule"] for item in payload["violations"]]))
    check(null_item["action"] == "bloqueante", str(null_item))


def test_skip_solo_se_consume_en_el_hook() -> None:
    """Una validacion manual no gasta el permiso; el hook si lo consume."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = _git_repo(Path(tmp))
        (repo / "pyproject.toml").write_text(
            '[project]\nname = "x"\nversion = "0.1.0"\n', encoding="utf-8"
        )
        (repo / "f.py").write_text(
            "def f():\n    try:\n        repo.save(x)\n"
            "    except Exception as e:\n        log(e)\n    return True\n",
            encoding="utf-8",
        )
        check(run(["git", "add", "-A"], cwd=repo).returncode == 0)
        with contextlib.redirect_stdout(io.StringIO()):
            lint.write_skip("motivo del hook", repo)
        git_dir = lint._effective_git_dir(repo)
        check(git_dir is not None, "no encontre el directorio git")
        skip_file = cast(Path, git_dir) / "lint-skip"
        check(skip_file.exists(), "no se creo el permiso")

        manual = _cli("--project", str(repo), "--validate", "--staged", "--json")
        check(manual.returncode == 1, f"manual: {manual.returncode} {manual.stdout[-200:]}")
        check(skip_file.exists(), "la validacion manual consumio el permiso")

        hook = _cli("--project", str(repo), "--hook", "--staged", "--json")
        check(hook.returncode == 0, f"hook: {hook.returncode} {hook.stdout[-200:]}")
        check(not skip_file.exists(), "el hook no consumio el permiso")
        payload = json.loads(hook.stdout)
        check(payload.get("skip", {}).get("reason") == "motivo del hook", str(payload.get("skip")))

        second = _cli("--project", str(repo), "--hook", "--staged", "--json")
        check(second.returncode == 0, f"segundo hook: {second.returncode}")
        check("skip" not in json.loads(second.stdout), "el permiso se uso dos veces")


def test_skip_en_repo_activa_fast() -> None:
    """En el repo propio, el skip apaga build/tests y no la revision estatica."""
    original = lint.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _git_repo(Path(tmp))
            with contextlib.redirect_stdout(io.StringIO()):
                lint.write_skip("motivo", repo)
            lint.ROOT = repo
            args = argparse.Namespace(
                staged=True,
                hook=True,
                project=None,
                verify=True,
                fast=False,
                skip_reason=None,
            )
            with contextlib.redirect_stdout(io.StringIO()):
                reason = lint._consume_hook_skip(args)
    finally:
        lint.ROOT = original
    check(reason == "motivo", str(reason))
    check(getattr(args, "skip_native", False), "el skip no apago build/tests")
    check(not args.fast, "el skip no debe apagar el analisis estatico")
    check(not args.verify, "el skip no apago la verificacion")


def test_staged_guard_no_bloquea_parcial() -> None:
    """El staging parcial se avisa; el analisis lee el indice."""
    original = (lint.__dict__["staged_lines"], lint.__dict__["git_files"])
    try:
        lint.__dict__["staged_lines"] = lambda: 10
        lint.__dict__["git_files"] = lambda *_: ["a.py"]
        with contextlib.redirect_stdout(io.StringIO()):
            result = lint.staged_guard(["a.py"])
    finally:
        lint.__dict__["staged_lines"] = original[0]
        lint.__dict__["git_files"] = original[1]
    check(result is None, "el staging parcial no debe bloquear")


def test_review_python_exito_falso_por_rama() -> None:
    """Un raise condicional no corta todas las salidas del except."""
    casos = {
        "if strict raise": (
            "def f(strict):\n    try:\n        repo.save(x)\n"
            "    except Exception as e:\n        log(e)\n        if strict:\n"
            "            raise\n    return True\n",
            1,
        ),
        "try else": (
            "def f():\n    try:\n        repo.save(x)\n"
            "    except Exception as e:\n        log(e)\n    else:\n        return True\n",
            0,
        ),
        "raise siempre": (
            "def f():\n    try:\n        repo.save(x)\n"
            "    except Exception as e:\n        log(e)\n        raise\n",
            0,
        ),
        "return condicional": (
            "def f(cond):\n    try:\n        repo.save(x)\n"
            "    except Exception as e:\n        log(e)\n        if cond:\n"
            "            return False\n    return True\n",
            1,
        ),
        "ambas ramas terminan": (
            "def f(cond):\n    try:\n        repo.save(x)\n"
            "    except Exception as e:\n        log(e)\n        if cond:\n"
            "            raise\n        return False\n    return True\n",
            0,
        ),
    }
    for name, (text, esperado) in casos.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "f.py").write_text(text, encoding="utf-8")
            found = review_quality.analyze(root, "python")
        reglas = [v for v in found if v.rule == "exito-falso"]
        check(len(reglas) == esperado, f"{name}: {[(v.line) for v in reglas]}")


def test_review_outbox_por_camino() -> None:
    """El outbox cubre solo si esta en todos los caminos que publican."""
    casos = {
        "condicional": (
            "python",
            "f.py",
            "def f(flag):\n    repo.save(x)\n    if flag:\n        outbox.save(event)\n"
            "    publisher.publish(event)\n",
            1,
            True,
        ),
        "incondicional": (
            "python",
            "f.py",
            "def f():\n    repo.save(x)\n    outbox.save(event)\n    publisher.publish(event)\n",
            0,
            True,
        ),
        "ramas excluyentes": (
            "python",
            "f.py",
            "def f(flag):\n    if flag:\n        repo.save(x)\n    else:\n"
            "        publisher.publish(event)\n",
            0,
            True,
        ),
        "ambas ramas": (
            "python",
            "f.py",
            "def f(flag):\n    repo.save(x)\n    if flag:\n        outbox.save(event)\n"
            "    else:\n        outbox.save(event)\n    publisher.publish(event)\n",
            0,
            True,
        ),
        "loop": (
            "python",
            "f.py",
            "def f(items):\n    for item in items:\n        repo.save(item)\n"
            "    publisher.publish(event)\n",
            1,
            True,
        ),
        "try": (
            "python",
            "f.py",
            "def f():\n    try:\n        repo.save(x)\n    except Exception:\n"
            "        log(e)\n    publisher.publish(event)\n",
            1,
            True,
        ),
        "finally cubre": (
            "python",
            "f.py",
            "def f():\n    repo.save(x)\n    try:\n        risky()\n"
            "    finally:\n        outbox.save(event)\n"
            "    publisher.publish(event)\n",
            0,
            True,
        ),
        "ambas ramas try": (
            "python",
            "f.py",
            "def f():\n    repo.save(x)\n    try:\n        risky()\n"
            "        outbox.save(event)\n    except Exception:\n"
            "        outbox.save(event)\n    publisher.publish(event)\n",
            0,
            True,
        ),
        "java condicional": (
            "java",
            "A.java",
            "class A {\n  void f(boolean flag) { repo.save(x); if (flag) { "
            "outbox.save(event); } publisher.publish(event); }\n}\n",
            1,
            False,
        ),
        "typescript condicional": (
            "typescript",
            "a.ts",
            "function f(flag: boolean) {\n  repo.save(x);\n"
            "  if (flag) { outbox.save(event); }\n  publisher.publish(event);\n}\n",
            1,
            False,
        ),
        "go condicional": (
            "go",
            "a.go",
            "package x\nfunc f(flag bool) {\n  repo.Save(x)\n"
            "  if flag { outbox.Save(event) }\n  publisher.Publish(event)\n}\n",
            1,
            False,
        ),
        "rust condicional": (
            "rust",
            "a.rs",
            "fn f(flag: bool) {\n  repo.save(x);\n"
            "  if flag { outbox.save(event); }\n  publisher.publish(event);\n}\n",
            1,
            False,
        ),
    }
    for name, (language, file_name, text, esperado, blocking) in casos.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / file_name).write_text(text, encoding="utf-8")
            found = [
                v
                for v in review_quality.analyze(root, language)
                if v.rule == "escritura-sin-outbox"
            ]
        ok = len(found) == esperado and (not found or found[0].blocking == blocking)
        check(ok, f"{name}: {[(v.line, v.blocking) for v in found]}")


def test_review_findfirst_asserts() -> None:
    """Leer el tamano no es afirmarlo; la lista exacta si cubre."""
    casos = {
        "size descartado": (
            "class ATest {\n  @Test void t() { int count = items.size(); "
            "Item i = items.findFirst(); }\n}\n",
            1,
            True,
        ),
        "lista exacta": (
            "class ATest {\n  @Test void t() { Item i = items.findFirst(); "
            "assertEquals(List.of(expected), items); }\n}\n",
            0,
            True,
        ),
        "identificador exacto": (
            "class ATest {\n  @Test void t() { Item i = items.findFirst(); "
            "assertEquals(expected, items); }\n}\n",
            0,
            True,
        ),
        "size exacto": (
            "class ATest {\n  @Test void t() { Item i = items.findFirst(); "
            "assertEquals(1, items.size()); }\n}\n",
            0,
            True,
        ),
        "no vacio": (
            "class ATest {\n  @Test void t() { Item i = items.findFirst(); "
            "assertFalse(items.isEmpty()); }\n}\n",
            1,
            False,
        ),
    }
    for name, (text, esperado, blocking) in casos.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ATest.java").write_text(text, encoding="utf-8")
            found = [
                v for v in review_quality.analyze(root, "java") if v.rule == "assert-findfirst"
            ]
        ok = len(found) == esperado and (not found or found[0].blocking == blocking)
        check(ok, f"{name}: {[(v.line, v.blocking) for v in found]}")


def test_repo_index_lee_defecto_staged() -> None:
    """El repo propio analiza el indice aunque la copia local este corregida."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        path = repo / "python-teacher/app/f.py"
        path.parent.mkdir(parents=True)
        path.write_text(
            "def f():\n    try:\n        repo.save(x)\n"
            "    except Exception as e:\n        log(e)\n    return True\n",
            encoding="utf-8",
        )
        _init_repo(repo)
        _commit_all(repo, "base")
        path.write_text("def f():\n    return True\n", encoding="utf-8")
        overlay = portable_quality.materialize_index(repo)
        check(overlay is not None, "no materializo el indice")
        overlay = cast(Path, overlay)
        try:
            found = lint.overlay_engine(overlay, {"python-teacher/app/f.py"})
        finally:
            shutil.rmtree(overlay, ignore_errors=True)
    check(
        any(v.rule == "exito-falso" for v in found),
        str([(v.rule, v.path) for v in found]),
    )


def test_review_idempotencia_sugerencia() -> None:
    """Un handler de escritura sin clave idempotente es sugerencia."""
    casos = {
        "java": (
            "A.java",
            'class A {\n  @PostMapping("/x")\n'
            "  ResponseEntity<?> create() { repo.save(x); return ResponseEntity.ok(x); }\n}\n",
            1,
        ),
        "java con clave": (
            "A.java",
            'class A {\n  @PostMapping("/x")\n'
            '  ResponseEntity<?> create(@RequestHeader("Idempotency-Key") String key) '
            "{ repo.save(x); return ResponseEntity.ok(x); }\n}\n",
            0,
        ),
        "typescript": (
            "a.ts",
            'router.post("/x", async (req, res) => { repo.save(x); res.status(201).json(x); });\n',
            1,
        ),
        "typescript con clave": (
            "a.ts",
            'router.post("/x", async (req, res) => { const key = req.header("Idempotency-Key"); '
            "repo.save(x); res.status(201).json(x); });\n",
            0,
        ),
        "python": (
            "a.py",
            '@app.post("/x")\ndef create():\n    repo.save(x)\n    return 201\n',
            1,
        ),
        "python con clave": (
            "a.py",
            '@app.post("/x")\ndef create():\n    key = request.headers["Idempotency-Key"]\n'
            "    repo.save(x)\n    return 201\n",
            0,
        ),
        "go": (
            "a.go",
            "package x\nfunc f(w http.ResponseWriter, r *http.Request) {\n"
            "  if r.Method == http.MethodPost { repo.Save(x); "
            "w.WriteHeader(http.StatusCreated) }\n}\n",
            1,
        ),
        "go con clave": (
            "a.go",
            "package x\nfunc f(w http.ResponseWriter, r *http.Request) {\n"
            '  key := r.Header.Get("Idempotency-Key")\n'
            "  if r.Method == http.MethodPost { repo.Save(x); "
            "w.WriteHeader(http.StatusCreated) }\n}\n",
            0,
        ),
    }
    for name, (file_name, text, esperado) in casos.items():
        language = "typescript" if name.startswith("typescript") else name.split()[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / file_name).write_text(text, encoding="utf-8")
            found = [
                v
                for v in review_quality.analyze(root, language, deep=True)
                if v.rule == "idempotencia-sin-clave"
            ]
        check(len(found) == esperado, f"{name}: {[(v.line, v.blocking) for v in found]}")
        if found:
            check(not found[0].blocking, f"{name}: debe ser sugerencia")


def test_review_profundo_en_ambas_rutas() -> None:
    """--review produce el mismo hallazgo en worktree y en overlay."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        path = repo / "Java-teacher/src/main/java/app/A.java"
        path.parent.mkdir(parents=True)
        path.write_text(
            "package app;\nclass A { void f(Request request, Persisted persisted) {\n"
            "  request.getSiteId();\n  persisted.getSiteId();\n} }\n",
            encoding="utf-8",
        )
        _init_repo(repo)
        _commit_all(repo, "base")
        overlay = portable_quality.materialize_head(repo)
        check(overlay is not None, "no materializo HEAD")
        overlay = cast(Path, overlay)
        try:
            with lint.at_root(repo):
                worktree = lint.worktree_engine(
                    {"java": ["Java-teacher/src/main/java/app/A.java"]}, deep=True
                )
            overlay_found = lint.overlay_engine(
                overlay, {"Java-teacher/src/main/java/app/A.java"}, deep=True
            )
        finally:
            shutil.rmtree(overlay, ignore_errors=True)
    for label, found in (("worktree", worktree), ("overlay", overlay_found)):
        check(
            any(v.rule == "fuente-ambigua" for v in found),
            f"{label}: {[(v.rule, v.path) for v in found]}",
        )


def test_java_convencion_null_por_config() -> None:
    """La config del proyecto aplica la convencion desde la primera clase."""
    text = "package app;\nclass A { void f(String x) { if (x == null) { return; } } }\n"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "src/main/java/app/A.java"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
        (root / ".teacher.json").write_text('{"java": {"nullConvention": true}}', encoding="utf-8")
        found = [v for v in java_quality.analyze(root) if v.rule == "comparacion-null"]
    check(
        bool(found) and all(v.blocking for v in found),
        str([(v.line, v.blocking) for v in found]),
    )


def test_java_convencion_detectada_por_proyecto() -> None:
    """Dos archivos con isNull/nonNull vuelven estricto al proyecto entero."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = root / "src" / "main" / "java" / "app"
        folder.mkdir(parents=True)
        for name in ("A", "C"):
            (folder / f"{name}.java").write_text(
                f"package app;\nimport static java.util.Objects.isNull;\n"
                f"class {name} {{ void f(String x) {{ if (isNull(x)) {{ return; }} }} }}\n",
                encoding="utf-8",
            )
        (folder / "B.java").write_text(
            "package app;\nclass B { void f(String x) { if (x == null) { return; } } }\n",
            encoding="utf-8",
        )
        found = [v for v in java_quality.analyze(root) if v.rule == "comparacion-null"]
    target = [v for v in found if v.path.endswith("B.java")]
    check(
        bool(target) and all(v.blocking for v in target),
        str([(v.path, v.blocking) for v in found]),
    )


def test_godot_arranque_no_es_test() -> None:
    """El arranque headless no reemplaza al runner de tests del proyecto."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "project.godot").write_text("", encoding="utf-8")
        (root / "tests").mkdir()
        (root / "tests" / "run_tests.gd").write_text("", encoding="utf-8")
        labels = [command.label for command in portable_quality._godot_commands(root)]
    check(labels == ["godot arranque", "godot tests"], str(labels))
    check(portable_quality.REQUIRED_TESTS["godot"] == ("godot tests",), "falta exigir tests")


def test_preexisting_line_no_bloquea() -> None:
    """Una linea que el cambio no toco se muestra como sugerencia."""
    violation = quality.Violation("a.py", 10, 1, "calidad", "exito-falso", "fallo", "review", False)
    changed = quality.Violation("a.py", 20, 1, "calidad", "exito-falso", "fallo", "review", False)
    file_level = quality.Violation("a.py", 1, 1, "tests", "sin-tests", "sin tests", "review", False)
    found = portable_quality._downgrade_preexisting(
        [violation, changed, file_level], {"a.py": {20}}
    )
    check(not found[0].blocking, "la linea vieja no debe bloquear")
    check(found[0].evidence[-1][0] == "alcance", str(found[0].evidence))
    check(found[1].blocking, "la linea nueva debe bloquear")
    check(found[2].blocking, "la regla de archivo debe bloquear")


def test_solo_accion_bloqueante_frena_el_gate() -> None:
    """Una deuda o un patron no bloquean; un error de negocio si."""
    debt = quality.Violation(
        "a.py", 1, 1, "deuda", "max-file-lines", "archivo largo", "size", False
    )
    pattern = quality.Violation("a.py", 2, 1, "calidad", "lll", "linea larga", "lint", False)
    bug = quality.Violation("a.py", 3, 1, "calidad", "exito-falso", "fallo", "review", False)
    check(quality.action_of(debt) == "deuda", quality.action_of(debt))
    check(not portable_quality._has_blocking([debt, pattern]), "deuda no bloquea")
    check(portable_quality._has_blocking([bug]), "el error de negocio debe bloquear")


def test_secreto_viejo_sigue_bloqueando() -> None:
    """Un secreto real no se degrada por estar en una linea vieja."""
    secret = quality.Violation(
        "a.py", 10, 1, "seguridad", "secreto-hardcodeado", "secreto", "java", False
    )
    found = portable_quality._downgrade_preexisting([secret], {"a.py": {20}})
    check(found[0].blocking, "un secreto hardcodeado debe seguir bloqueando")


def test_finish_validate_solo_bloqueante() -> None:
    """En el repo propio, una deuda no cambia el codigo de salida."""
    debt = quality.Violation(
        "a.py", 1, 1, "deuda", "max-file-lines", "archivo largo", "size", False
    )
    bug = quality.Violation("a.py", 3, 1, "calidad", "exito-falso", "fallo", "review", False)
    args = argparse.Namespace(
        ignore=[], json=False, hook=False, base=None, changed=None, staged=False
    )
    with contextlib.redirect_stdout(io.StringIO()):
        debt_code = lint.finish_validate(args, 0, [debt])
        bug_code = lint.finish_validate(args, 0, [bug])
    check(debt_code == 0, f"la deuda no debe bloquear: {debt_code}")
    check(bug_code == 1, f"el error de negocio debe bloquear: {bug_code}")


def test_herramienta_fallida_es_incompleta() -> None:
    """Si cargo no corrio, el veredicto no puede ser aprobado."""
    cargo = quality.Violation(
        "Rust-teacher", 1, 1, "calidad", "cargo", "fallo sin salida", "cargo", False
    )
    check(portable_quality._tool_failed([cargo]), "no detecto la herramienta caida")
    args = argparse.Namespace(
        ignore=[], json=False, hook=False, base=None, changed=None, staged=False
    )
    with contextlib.redirect_stdout(io.StringIO()):
        code = lint.finish_validate(args, 0, [cargo])
    check(code == 2, f"una herramienta caida debe ser incompleta: {code}")


def test_base_sin_test_cambio_estatico() -> None:
    """Sin --verify, una fuente cambiada sin test se detecta igual."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        (repo / "pyproject.toml").write_text(
            '[project]\nname="x"\nversion="0.0.0"\n', encoding="utf-8"
        )
        (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_other.py").write_text(
            "def test_other() -> None:\n    assert 1 == 1\n", encoding="utf-8"
        )
        _init_repo(repo)
        _commit_all(repo, "chore(test): base del proyecto")
        (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        _commit_all(repo, "fix(test): cambia el valor")
        proc = _cli("--project", str(repo), "--validate", "--base", "HEAD~1", "--json")
    payload = json.loads(proc.stdout)
    check(proc.returncode == 1, f"esperaba 1, obtuve {proc.returncode}: {proc.stdout[:300]}")
    check(
        any(v["rule"] == "test-sin-cambio" for v in payload["violations"]),
        str([v["rule"] for v in payload["violations"]]),
    )


def test_diff_lines_solo_lo_cambiado() -> None:
    """El diff devuelve las lineas nuevas, no el archivo completo."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        path = repo / "a.py"
        path.write_text("uno\ndos\ntres\n", encoding="utf-8")
        _init_repo(repo)
        _commit_all(repo, "base")
        resolved = run(["git", "rev-parse", "HEAD"], cwd=repo)
        check(resolved.returncode == 0, "git rev-parse fallo")
        base = resolved.stdout.strip()
        path.write_text("uno\ndos cambiado\ntres\n", encoding="utf-8")
        _commit_all(repo, "cambio")
        lines = portable_quality._diff_lines(repo, base=base)
    check(lines.get("a.py") == {2}, str(lines))


def test_go_exito_falso_solo_error_unico() -> None:
    """El retorno nil solo bloquea cuando el error es el unico retorno."""
    casos = {
        "single error": (
            "func f() error {\n    if err := repo.Save(x); err != nil {\n"
            "        log(err)\n    }\n    return nil\n}\n",
            1,
        ),
        "named single error": (
            "func f() (err error) {\n    if err := repo.Save(x); err != nil {\n"
            "        log(err)\n    }\n    return nil\n}\n",
            1,
        ),
        "multi not found": (
            "func f() (string, bool, error) {\n    item, err := repo.Get(x)\n"
            "    if err != nil {\n        if errors.Is(err, notFound) {\n"
            '            return "", false, nil\n        }\n'
            '        return "", false, err\n    }\n'
            "    return item, true, nil\n}\n",
            0,
        ),
        "bool fallback": (
            "func include(value string) bool {\n"
            "    parsed, err := strconv.ParseBool(value)\n"
            "    if err != nil {\n        return true\n    }\n"
            "    return parsed\n}\n",
            0,
        ),
    }
    for name, (text, esperado) in casos.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.go").write_text(text, encoding="utf-8")
            found = [v for v in review_quality.analyze(root, "go") if v.rule == "exito-falso"]
        check(len(found) == esperado, f"{name}: {[(v.line) for v in found]}")


def test_cli_base_rev_analiza_commit() -> None:
    """--rev analiza el commit empujado, no HEAD."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _init_repo(repo)
        _proyecto_python(repo)
        _commit_all(repo, "chore(test): base del proyecto")
        (repo / "app.py").write_text(
            "def f():\n    try:\n        save()\n    except Exception:\n"
            "        log(e)\n    return True\n",
            encoding="utf-8",
        )
        _commit_all(repo, "feat(test): rompe el manejo del error")
        bad = run(["git", "rev-parse", "HEAD"], cwd=repo)
        check(bad.returncode == 0, "git rev-parse fallo")
        (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        _commit_all(repo, "fix(test): corrige el manejo del error")
        proc = _cli(
            "--project",
            str(repo),
            "--validate",
            "--base",
            "HEAD~2",
            "--rev",
            bad.stdout.strip(),
            "--json",
        )
    payload = json.loads(proc.stdout)
    check(proc.returncode == 1, f"esperaba 1, obtuve {proc.returncode}: {proc.stdout[:300]}")
    check(payload["verdict"] == "bloqueado", str(payload)[:300])
    check(
        any(v["rule"] == "exito-falso" for v in payload["violations"]),
        str([v["rule"] for v in payload["violations"]]),
    )


def test_repo_validate_ignora_linea_vieja() -> None:
    """El --validate del repo degrada lo que el cambio no toco."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        path = repo / "a.py"
        path.write_text("uno\ndos\ntres\n", encoding="utf-8")
        _init_repo(repo)
        _commit_all(repo, "chore(test): base del proyecto")
        path.write_text("uno\ndos cambiado\ntres\n", encoding="utf-8")
        _commit_all(repo, "fix(test): cambio de linea")
        old = quality.Violation("a.py", 10, 1, "calidad", "exito-falso", "fallo", "review", False)
        new = quality.Violation("a.py", 2, 1, "calidad", "exito-falso", "fallo", "review", False)
        args = argparse.Namespace(
            base="HEAD~1",
            changed=None,
            staged=False,
            ignore=[],
            json=True,
            hook=False,
        )
        with lint.at_root(repo), contextlib.redirect_stdout(io.StringIO()):
            old_code = lint.finish_validate(args, 0, [old])
            new_code = lint.finish_validate(args, 0, [new])
    check(old_code == 0, f"la linea vieja no debe bloquear: {old_code}")
    check(new_code == 1, f"la linea nueva debe bloquear: {new_code}")


def test_diff_lines_con_espacios() -> None:
    """Un archivo con espacio tambien entra en el alcance por linea."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        path = repo / "a b.py"
        path.write_text("uno\ndos\ntres\n", encoding="utf-8")
        _init_repo(repo)
        _commit_all(repo, "chore(test): base del proyecto")
        base = run(["git", "rev-parse", "HEAD"], cwd=repo)
        check(base.returncode == 0, "git rev-parse fallo")
        path.write_text("uno\ndos cambiado\ntres\n", encoding="utf-8")
        _commit_all(repo, "fix(test): cambio de linea")
        lines = portable_quality._diff_lines(repo, base=base.stdout.strip())
    check(lines.get("a b.py") == {2}, str(lines))


def test_review_roundtrip_cinco_lenguajes() -> None:
    """La serializacion por variable se detecta en los cinco lenguajes."""
    casos = {
        "python": (
            "f.py",
            "def f(x):\n    data = json.dumps(x)\n    return json.loads(data)\n",
        ),
        "java": (
            "A.java",
            "class A { Object f(Object x) throws Exception { "
            "String data = mapper.writeValueAsString(x); "
            "return mapper.readValue(data, Object.class); } }",
        ),
        "typescript": (
            "a.ts",
            "function f(x: unknown) { const data = JSON.stringify(x); return JSON.parse(data); }",
        ),
        "go": (
            "a.go",
            "func f(x any) any { data, _ := json.Marshal(x); "
            "var out any; json.Unmarshal(data, &out); return out }",
        ),
        "rust": (
            "a.rs",
            "fn f(x: &str) -> String { let data = serde_json::to_string(x).unwrap(); "
            "serde_json::from_str(&data).unwrap() }",
        ),
    }
    for language, (name, text) in casos.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / name).write_text(text, encoding="utf-8")
            found = review_quality.analyze(root, language)
        check(
            any(v.rule == "serializacion-variable" for v in found),
            f"{language}: {[(v.rule, v.line) for v in found]}",
        )


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_") and callable(test):
            test()
    print("ok")
